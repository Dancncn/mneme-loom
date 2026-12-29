PYTHON ?= python3
RISCV_PREFIX ?= riscv64-unknown-elf-
XC7_CELLS ?= /usr/share/yosys/xilinx/cells_sim.v
OPENROAD ?= openroad
LAYOUT_PYTHON ?= $(PYTHON)
SELECT_RTL = rtl/dot64.sv rtl/dot64_mem.sv rtl/dot64_select.sv
SOC_RTL = $(SELECT_RTL) rtl/loom_mmio.sv rtl/loom_soc.sv rtl/read_latency.sv vendor/picorv32/picorv32.v

.PHONY: test model-test sim vectors measure bench plans policy holdout select firmware soc-build system crosscheck dynamic monitor area area-soc channels channels-sim

test: model-test scan-rtl-test sim bench policy verify select system dynamic channels-sim

model-test:
	$(PYTHON) -m unittest discover -s tests -v

vectors:
	$(PYTHON) model/dot64.py build/vectors.txt

sim: vectors
	iverilog -g2012 -Wall -s tb_dot64 -o build/tb_dot64.vvp rtl/dot64.sv tb/tb_dot64.sv
	vvp build/tb_dot64.vvp

measure:
	$(PYTHON) -m model.memory build/memory.txt
	iverilog -g2012 -Wall -s tb_dot64_mem -o build/tb_dot64_mem.vvp rtl/dot64.sv rtl/dot64_mem.sv tb/tb_dot64_mem.sv
	vvp build/tb_dot64_mem.vvp

bench: measure
	$(PYTHON) bench/report.py build/measurements.csv

# E0: sweep the N-channel model before any RTL exists (docs/channels-v2.md).
channels:
	$(PYTHON) -m bench.channels build/channels.csv

# E1: N channels behind one broadcast command, with the merge tree.
channels-sim:
	mkdir -p build
	iverilog -g2012 -s tb_scan_channels -o build/tb_scan_channels.vvp \
		rtl/scan_channel.sv rtl/scan_channels.sv tb/tb_scan_channels.sv
	vvp build/tb_scan_channels.vvp

.PHONY: verify verify-check
verify: measure
	$(PYTHON) -m bench.verify

verify-check: measure
	$(PYTHON) -m bench.verify --check

plans: verify
	$(PYTHON) -m model.plans build/measurements.csv build/plans.svh

policy: measure
	$(PYTHON) -m bench.policy build/measurements.csv build/policy.json

holdout:
	$(PYTHON) -m model.holdout build/holdout.txt

select: plans holdout
	iverilog -g2012 -Wall -Ibuild -s tb_dot64_select -o build/tb_dot64_select.vvp $(SELECT_RTL) tb/tb_dot64_select.sv
	vvp build/tb_dot64_select.vvp
	$(PYTHON) -m bench.selection build/measurements.csv build/selection.csv

firmware:
	mkdir -p build
	$(RISCV_PREFIX)as -march=rv32i -mabi=ilp32 -o build/main.o firmware/main.S
	$(RISCV_PREFIX)ld -m elf32lriscv -Ttext=0 -e _start -o build/firmware.elf build/main.o
	$(RISCV_PREFIX)objcopy -j .text -O binary build/firmware.elf build/firmware.bin
	$(PYTHON) firmware/image.py build/firmware.bin build/firmware.hex

soc-build: plans firmware
	iverilog -g2012 -Wall -Ibuild -s tb_loom_soc -o build/tb_loom_soc.vvp $(SOC_RTL) tb/tb_loom_soc.sv

system: soc-build holdout
	vvp build/tb_loom_soc.vvp
	$(PYTHON) -m bench.system build/measurements.csv build/system.csv

monitor:
	mkdir -p build
	iverilog -g2012 -Wall -s tb_read_latency -o build/tb_read_latency.vvp rtl/read_latency.sv tb/tb_read_latency.sv
	vvp build/tb_read_latency.vvp

dynamic: soc-build monitor
	$(PYTHON) -m model.dynamic
	vvp build/tb_loom_soc.vvp +dynamic
	$(PYTHON) -m bench.dynamic

.PHONY: synth synth-test
synth: plans firmware
	$(PYTHON) synth/run.py $(SOC_RTL) synth/plan_cost.sv

synth-test: synth vectors
	yosys -ql build/synth/equiv.log synth/latency_equiv.ys
	iverilog -g2012 -Ibuild -s tb_plan_cost -o build/synth/cost.vvp $(SELECT_RTL) rtl/read_latency.sv synth/plan_cost.sv tb/tb_plan_cost.sv
	vvp build/synth/cost.vvp
	iverilog -g2012 -Ibuild -s tb_gate_soc -o build/synth/rtl.vvp $(SOC_RTL) tb/tb_gate_soc.sv
	vvp build/synth/rtl.vvp > build/synth/rtl.trace
	$(PYTHON) synth/verify.py "$(XC7_CELLS)"

.PHONY: asic asic-test
asic: plans firmware
	$(PYTHON) synth/asic.py $(SOC_RTL) synth/plan_cost.sv

asic-test: asic vectors
	iverilog -g2012 -Ibuild -s tb_gate_soc -o build/asic/rtl.vvp $(SOC_RTL) tb/tb_gate_soc.sv
	vvp build/asic/rtl.vvp > build/asic/rtl.trace
	$(PYTHON) synth/asic_verify.py

.PHONY: physical physical-check physical-export physical-drc
physical: asic-test
	$(PYTHON) physical/fetch.py
	yosys -ql build/physical/ties.log physical/ties.ys
	cd build/physical && OPENROAD="$(OPENROAD)" sh ../../physical/flow.sh
	$(MAKE) physical-export
	$(MAKE) physical-check

# Replay checks and GDSII export on the routed database without routing again.
physical-check:
	OPENROAD="$(OPENROAD)" $(PYTHON) physical/check.py

physical-export:
	$(LAYOUT_PYTHON) physical/gds.py
	$(LAYOUT_PYTHON) physical/render.py

physical-drc:
	$(LAYOUT_PYTHON) physical/drc.py

# Keep the two simulators' output files separate for byte-for-byte comparison.
crosscheck: system dynamic
	mkdir -p build/verilator/build
	cp build/firmware.hex build/holdout.txt build/dynamic.txt build/service.hex build/verilator/build/
	# Verilator's generated makefiles require a path without spaces.
	set -e; obj=$$(mktemp -d /tmp/mneme-loom.XXXXXXXX); \
		trap 'rm -rf -- "$$obj"' EXIT; \
		verilator --binary --timing -Ibuild --top-module tb_loom_soc --Mdir "$$obj" $(SOC_RTL) tb/tb_loom_soc.sv; \
		cd build/verilator && "$$obj/Vtb_loom_soc" && "$$obj/Vtb_loom_soc" +dynamic
	cmp build/system.csv build/verilator/build/system.csv
	cmp build/dynamic.csv build/verilator/build/dynamic.csv
	cmp build/trace.csv build/verilator/build/trace.csv

# ---- Retrieval engine ------------------------------------------------------
SCAN_RTL = rtl/scan_ram.sv rtl/scan_array.sv rtl/scan_topk.sv rtl/scan_residency.sv rtl/scan_engine.sv
SCAN_SOC = $(SCAN_RTL) rtl/scan_soc.sv vendor/picorv32/picorv32.v
SCAN_ENV = SCAN_SIM="$(SCAN_SIM)" BASELINE_SIM="$(BASELINE_SIM)"
SCAN_SIM ?= build/scan/Vtb_scan_soc
BASELINE_SIM ?= build/scan/Vtb_scan_baseline
SCAN_CASES ?= 200
VERILATE = verilator --binary --timing -O3 -Wno-fatal -Wno-lint -Wno-style --x-assign 0

.PHONY: scan-dram dram dram-test dram-real dram-contract dram-lead scan-firmware scan-icarus scan-verilator scan-lint scan-test scan-crosscheck retrieval activity scan-asic scan-rtl-test scan-safety scan-variants

# Direct scan_engine safety and EXEC_ONLY/EXEC_PROF equivalence tests. These need
# only Icarus Verilog (no RISC-V assembler, Verilator or firmware hex build).
scan-rtl-test: scan-safety scan-variants

scan-safety:
	mkdir -p build/scan_rtl
	iverilog -g2012 -Wall -s tb_scan_safety -o build/scan_rtl/safety.vvp $(SCAN_RTL) tb/tb_scan_safety.sv
	vvp build/scan_rtl/safety.vvp

scan-variants:
	mkdir -p build/scan_rtl
	iverilog -g2012 -Wall -s tb_scan_variants -o build/scan_rtl/variants.vvp $(SCAN_RTL) rtl/scan_probe_wrap.sv tb/tb_scan_variants.sv
	vvp build/scan_rtl/variants.vvp

scan-firmware:
	mkdir -p build/scan
	set -e; for job in "scan firmware rv32i" "baseline baseline rv32im"; do set -- $$job; \
		$(RISCV_PREFIX)as -march=$$3 -mabi=ilp32 -o build/scan/$$1.o firmware/$$1.S; \
		$(RISCV_PREFIX)ld -m elf32lriscv -Ttext=0 -e _start -o build/scan/$$1.elf build/scan/$$1.o; \
		$(RISCV_PREFIX)objcopy -j .text -O binary build/scan/$$1.elf build/scan/$$1.bin; \
		$(PYTHON) firmware/image.py build/scan/$$1.bin build/scan/$$2.hex; done

scan-icarus: scan-firmware
	iverilog -g2012 -s tb_scan_soc -o build/scan/tb.vvp $(SCAN_SOC) tb/tb_scan_soc.sv

# Verilator's generated makefiles require a path without spaces.
scan-verilator: scan-firmware
	set -e; obj=$$(mktemp -d /tmp/mneme-scan.XXXXXXXX); trap 'rm -rf -- "$$obj"' EXIT; \
		$(VERILATE) --top-module tb_scan_soc --Mdir "$$obj/soc" $(SCAN_SOC) tb/tb_scan_soc.sv; \
		$(VERILATE) --top-module tb_scan_baseline --Mdir "$$obj/base" vendor/picorv32/picorv32.v tb/tb_scan_baseline.sv; \
		cp "$$obj/soc/Vtb_scan_soc" "$$obj/base/Vtb_scan_baseline" build/scan/

# Same testbench with Ramulator 2.1 as external memory. RAMULATOR points to a
# directory prepared by tb/build_ramulator.sh.
RAMULATOR ?= $(HOME)/.cache/mneme-loom-ramulator
DRAM_SIM ?= build/scan/Vtb_scan_dram
scan-dram: scan-firmware
	PYTHONPATH="$(RAMULATOR)/source/python" $(PYTHON) -m ramulator export tb/dram_lpddr5.py -o build/scan/lpddr5.yaml
	set -e; obj=$$(mktemp -d /tmp/mneme-dram.XXXXXXXX); trap 'rm -rf -- "$$obj"' EXIT; \
		cp tb/dram_bridge.cpp "$$obj/"; \
		$(VERILATE) -DDRAM_MODEL -GMEMORY_BEATS=1048576 --top-module tb_scan_soc --Mdir "$$obj/soc" -o Vtb_scan_dram \
		-CFLAGS "-std=c++20 -O2 -I$(RAMULATOR)/source/src -I$(RAMULATOR)/yaml-cpp/include -I$(RAMULATOR)/fmt/include" \
		-LDFLAGS "$(RAMULATOR)/libramulator.so -Wl,-rpath,$(RAMULATOR)" \
		$(SCAN_SOC) tb/tb_scan_soc.sv "$$obj/dram_bridge.cpp"; \
		cp "$$obj/soc/Vtb_scan_dram" build/scan/

# WORKLOADS is written by data/longmemeval.py.
WORKLOADS ?= $(HOME)/.cache/mneme-loom/workloads
dram-test: scan-dram
	$(PYTHON) -m bench.dram test 40

dram: scan-dram
	$(PYTHON) -m bench.dram synthetic

dram-contract: scan-dram
	$(PYTHON) -m bench.dram contract

dram-lead: scan-dram
	$(PYTHON) -m bench.dram lead "$(WORKLOADS)"

dram-real: scan-dram
	$(PYTHON) -m bench.dram real "$(WORKLOADS)"

scan-lint:
	verilator --lint-only -Wall --timing -Wno-DECLFILENAME -Wno-UNUSEDSIGNAL --top-module scan_engine $(SCAN_RTL)

# Random collections and plans: every result and every timestamp.
scan-test: scan-verilator
	$(SCAN_ENV) $(PYTHON) -m bench.fuzz $(SCAN_CASES)

# The same random cases on both simulators must leave identical event logs.
scan-crosscheck: scan-icarus scan-verilator
	$(PYTHON) -m bench.fuzz 12 "vvp build/scan/tb.vvp" "$(SCAN_SIM)"

retrieval: scan-verilator
	$(SCAN_ENV) $(PYTHON) -m bench.retrieval

activity: scan-icarus
	SCAN_SIM="vvp build/scan/tb.vvp" $(PYTHON) -m bench.activity

scan-asic:
	$(PYTHON) synth/scan.py $(SCAN_RTL)

# Generic gate counts. Yosys maps to technology-independent cells, so the totals
# say nothing about a specific library, but they bound the design's magnitude.
area: plans
	yosys -p "read_verilog -sv -Ibuild $(SELECT_RTL); synth -top dot64_select -flatten; stat" \
		| awk '/=== dot64_select ===/{n++} /^End of script/{exit} n==2'

area-soc: plans
	yosys -p "read_verilog -sv -Ibuild $(SOC_RTL); synth -top loom_soc -flatten; stat" \
		| awk '/=== loom_soc ===/{n++} /^End of script/{exit} n==2'
