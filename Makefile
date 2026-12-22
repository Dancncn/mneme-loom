PYTHON ?= python3

.PHONY: test model-test sim vectors measure bench plans select

test: model-test sim bench select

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

select: plans
	$(PYTHON) -m model.holdout build/holdout.txt
	iverilog -g2012 -Wall -Ibuild -s tb_dot64_select -o build/tb_dot64_select.vvp \
		rtl/dot64.sv rtl/dot64_mem.sv rtl/dot64_select.sv tb/tb_dot64_select.sv
	vvp build/tb_dot64_select.vvp
	$(PYTHON) -m bench.selection build/measurements.csv build/selection.csv
