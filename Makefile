PYTHON ?= python3
RISCV_PREFIX ?= riscv64-unknown-elf-
SELECT_RTL = rtl/dot64.sv rtl/dot64_mem.sv rtl/dot64_select.sv
SOC_RTL = $(SELECT_RTL) rtl/loom_mmio.sv rtl/loom_soc.sv vendor/picorv32/picorv32.v

.PHONY: test model-test sim vectors measure bench plans holdout select firmware system crosscheck area area-soc

test: model-test sim bench select system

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
	$(RISCV_PREFIX)objcopy -j .text -O verilog --verilog-data-width=4 build/firmware.elf build/firmware.hex

system: plans holdout firmware
	iverilog -g2012 -Wall -Ibuild -s tb_loom_soc -o build/tb_loom_soc.vvp $(SOC_RTL) tb/tb_loom_soc.sv
	vvp build/tb_loom_soc.vvp
	$(PYTHON) -m bench.system build/measurements.csv build/system.csv

# Keep the two simulators' output files separate for byte-for-byte comparison.
crosscheck: system
	mkdir -p build/verilator/build
	cp build/firmware.hex build/holdout.txt build/verilator/build/
	# Verilator's generated makefiles require a path without spaces.
	set -e; obj=$$(mktemp -d /tmp/mneme-loom.XXXXXXXX); \
		trap 'rm -rf -- "$$obj"' EXIT; \
		verilator --binary --timing -Ibuild --top-module tb_loom_soc --Mdir "$$obj" $(SOC_RTL) tb/tb_loom_soc.sv; \
		cd build/verilator && "$$obj/Vtb_loom_soc"
	cmp build/system.csv build/verilator/build/system.csv

# Generic gate counts. Yosys maps to technology-independent cells, so the totals
# say nothing about a specific library, but they bound the design's magnitude.
area: plans
	yosys -p "read_verilog -sv -Ibuild $(SELECT_RTL); synth -top dot64_select -flatten; stat" \
		| awk '/=== dot64_select ===/{n++} /^End of script/{exit} n==2'

area-soc: plans
	yosys -p "read_verilog -sv -Ibuild $(SOC_RTL); synth -top loom_soc -flatten; stat" \
		| awk '/=== loom_soc ===/{n++} /^End of script/{exit} n==2'
