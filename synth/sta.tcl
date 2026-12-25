# Run from the mapped design directory. Each invocation reads exactly one PVT.
set corner $::env(CORNER)
set period $::env(PERIOD_NS)
read_liberty ../sky130_fd_sc_hd__${corner}.lib
read_verilog mapped.v
link_design $::env(TOP)
set_operating_conditions $corner
set_wire_load_model -name Small
source ../../../synth/asic.sdc
check_setup -verbose
puts "registers [llength [all_registers -cells]]"
foreach type {max min} {
    report_checks -path_delay $type -fields {slew capacitance net} -digits 5 -no_line_splits
}
puts "transition checks"
report_check_types -max_transition -all_violators -no_line_splits -digits 5
exit
