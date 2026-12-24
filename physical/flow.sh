#!/bin/sh
# Run from build/physical. Keep a log and a database at each repair boundary.
set -eu
export OMP_NUM_THREADS=8
run_stage() {
    stage=$1
    threads=$2
    log=$stage${3:-}.log
    script=refine
    if [ "$stage" = route ]; then script=route; fi
    echo "OpenROAD $stage -> build/physical/$log"
    STAGE=$stage "$OPENROAD" -no_init -threads "$threads" -exit "../../physical/$script.tcl" >"$log" 2>&1 || {
        tail -30 "$log"
        exit 1
    }
}

for stage in route antenna hold close protect; do
    run_stage "$stage" 8
done
run_stage metal 10

# A diode fixes a gate but the replacement wires may expose another gate.
# Bound retries. The final antenna report is required to pass check.py.
cp metal.odb eco.odb
cp metal_drc.rpt eco_drc.rpt
cp metal_antenna.rpt eco_antenna.rpt
for pass in 1 2 3 4; do
    if [ ! -s eco_antenna.rpt ]; then break; fi
    cp eco.odb prior.odb
    run_stage diode 10 "$pass"
    run_stage eco 10 "$pass"
done
run_stage finish 8
