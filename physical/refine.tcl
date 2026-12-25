# Each pass starts with a fresh timing graph and the appropriate Liberty corner.
# Do not reuse the initial SPEF for final timing.
set stage $::env(STAGE)
set corner [expr {$stage eq "hold" ? "ss_n40C_1v40" : "tt_025C_1v80"}]
read_liberty ../asic/sky130_fd_sc_hd__${corner}.lib
set input [dict get {antenna routed hold repaired close hold protect closed metal protected diode prior eco refilled finish eco} $stage]
read_db $input.odb
set period 50.0
source ../../synth/asic.sdc
set_propagated_clock [all_clocks]
source platform/setRC.tcl
set_routing_layers -signal met1-met5 -clock met3-met5

switch $stage {
    antenna {
        repair_antennas sky130_fd_sc_hd__diode_2 -iterations 1
        global_connect
        check_placement -verbose
        write_db repaired.odb
    }
    hold {
        set_dont_use {sky130_fd_sc_hd__lpflow_* sky130_fd_sc_hd__probe*}
        read_spef loom_soc.spef
        report_check_types -min_delay -violators
        global_route -start_incremental
        repair_timing -hold -hold_margin 0.30 -max_buffer_percent 8
        detailed_placement
        check_placement -verbose
        global_route -end_incremental
        global_connect
        write_db hold.odb
    }
    close {
        detailed_route -output_drc closed_drc.rpt -output_guide_coverage closed_coverage.csv -verbose 1
        write_db closed.odb
    }
    protect {
        # Route changes move some nets towards the antenna ratio limit.
        repair_antennas sky130_fd_sc_hd__diode_2 -iterations 1 -ratio_margin 15
        global_connect
        check_placement -verbose
        write_db protected.odb
    }
    diode {
        remove_fillers
        repair_antennas sky130_fd_sc_hd__diode_2 -iterations 1
        global_connect
        check_placement -verbose
        write_db refilled.odb
    }
    metal - eco {
        # SKY130 HD fillers have li1 obstructions. They must be present when
        # detailed routing checks access and spacing in the final layout.
        filler_placement {sky130_fd_sc_hd__fill_*}
        global_connect
        check_placement -verbose
        detailed_route -output_drc ${stage}_drc.rpt -output_guide_coverage ${stage}_coverage.csv -verbose 1
        write_db $stage.odb
        check_antennas -report_file ${stage}_antenna.rpt
    }
    finish {
        source ../../physical/finish.tcl
    }
}
