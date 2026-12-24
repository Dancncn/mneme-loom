# Run in build/physical. Use a single TT implementation for all STA corners.
read_lef platform/lef/sky130_fd_sc_hd.tlef
read_lef platform/lef/sky130_fd_sc_hd_merged.lef
read_liberty ../asic/sky130_fd_sc_hd__tt_025C_1v80.lib
read_verilog linked.v
link_design loom_soc
set period 50.0
source ../../synth/asic.sdc
set_dont_use {sky130_fd_sc_hd__lpflow_* sky130_fd_sc_hd__probe*}
initialize_floorplan -utilization 40 -aspect_ratio 1 -core_space 12 -site unithd
source platform/make_tracks.tcl
source platform/setRC.tcl
set_routing_layers -signal met1-met5 -clock met3-met5
set_global_routing_layer_adjustment met1-met5 0.2
source platform/global_connect.tcl
set ::env(TAP_CELL_NAME) sky130_fd_sc_hd__tapvpwrvgnd_1
source platform/tapcell.tcl
global_connect
source platform/pdn.tcl
pdngen

global_placement -skip_io -density 0.54 -initial_place_max_iter 6
place_pins -hor_layers met3 -ver_layers met2
global_placement -density 0.54 -routability_driven -initial_place_max_iter 6
estimate_parasitics -placement
repair_design
detailed_placement
check_placement -verbose
write_db placed.odb

set clkbuf sky130_fd_sc_hd__clkbuf_8
clock_tree_synthesis -root_buf $clkbuf -buf_list [list $clkbuf] -sink_clustering_enable
set_propagated_clock [all_clocks]
detailed_placement
estimate_parasitics -placement
repair_timing -hold -hold_margin 0.15
detailed_placement
check_placement -verbose
report_cts
global_connect
write_db cts.odb

global_route -guide_file route.guide -congestion_iterations 50 -verbose
estimate_parasitics -global_routing
write_db global.odb
detailed_route -output_drc drc.rpt -output_guide_coverage coverage.csv -verbose 1
write_db routed.odb
# First pass reports and SPEF guide the subsequent antenna and hold repairs.
check_antennas -report_file initial_antenna.rpt
filler_placement {sky130_fd_sc_hd__fill_*}
global_connect
source ../../physical/extract.tcl
