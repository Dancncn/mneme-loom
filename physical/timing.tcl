# Re-open the routed database with one Liberty table per process. The same
# extracted interconnect is used for all three cell corners.
set corner $::env(CORNER)
read_liberty ../asic/sky130_fd_sc_hd__${corner}.lib
read_db loom_soc.odb
set period 50.0
source ../../synth/asic.sdc
set_propagated_clock [all_clocks]
read_spef loom_soc.spef
check_setup -verbose
report_parasitic_annotation -report_unannotated
report_clock_skew -setup -digits 5
report_clock_skew -hold -digits 5
foreach type {max min} {
    report_checks -path_delay $type -format full_clock_expanded -fields {net slew capacitance} \
        -digits 5 -no_line_splits
}
report_check_types -max_slew -max_capacitance -violators -digits 5
