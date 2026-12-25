PYTHON ?= python3
RISCV_PREFIX ?= riscv64-unknown-elf-
XC7_CELLS ?= /usr/share/yosys/xilinx/cells_sim.v
OPENROAD ?= openroad
LAYOUT_PYTHON ?= $(PYTHON)
SELECT_RTL = rtl/dot64.sv rtl/dot64_mem.sv rtl/dot64_select.sv
SOC_RTL = $(SELECT_RTL) rtl/loom_mmio.sv rtl/loom_soc.sv rtl/read_latency.sv vendor/picorv32/picorv32.v

.PHONY: test model-test sim vectors measure bench plans policy holdout select firmware soc-build system crosscheck dynamic monitor area area-soc

test: model-test sim bench select system dynamic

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

plans: measure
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

# Generic gate counts. Yosys maps to technology-independent cells, so the totals
# say nothing about a specific library, but they bound the design's magnitude.
area: plans
	yosys -p "read_verilog -sv -Ibuild $(SELECT_RTL); synth -top dot64_select -flatten; stat" \
		| awk '/=== dot64_select ===/{n++} /^End of script/{exit} n==2'

area-soc: plans
	yosys -p "read_verilog -sv -Ibuild $(SOC_RTL); synth -top loom_soc -flatten; stat" \
		| awk '/=== loom_soc ===/{n++} /^End of script/{exit} n==2'
