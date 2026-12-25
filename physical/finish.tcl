# Keep physical-only tap and filler cells out of the logic simulation.
check_antennas -report_file antenna.rpt
write_verilog -sort -remove_cells {sky130_fd_sc_hd__tapvpwrvgnd_1
    sky130_fd_sc_hd__fill_1 sky130_fd_sc_hd__fill_2 sky130_fd_sc_hd__fill_4 sky130_fd_sc_hd__fill_8} routed.v
global_connect
check_placement -verbose
write_def loom_soc.def
write_db loom_soc.odb
check_power_grid -net VDD -error_file VDD.rpt
check_power_grid -net VSS -error_file VSS.rpt
source ../../physical/extract.tcl
