PYTHON ?= python3

.PHONY: test model-test sim vectors bench

test: model-test sim bench

model-test:
	$(PYTHON) -m unittest discover -s tests -v

vectors:
	$(PYTHON) model/dot64.py build/vectors.txt

sim: vectors
	iverilog -g2012 -Wall -s tb_dot64 -o build/tb_dot64.vvp rtl/dot64.sv tb/tb_dot64.sv
	vvp build/tb_dot64.vvp

bench:
	$(PYTHON) -m model.memory build/memory.txt
	iverilog -g2012 -Wall -s tb_dot64_mem -o build/tb_dot64_mem.vvp rtl/dot64.sv rtl/dot64_mem.sv tb/tb_dot64_mem.sv
	vvp build/tb_dot64_mem.vvp
	$(PYTHON) bench/report.py build/measurements.csv
