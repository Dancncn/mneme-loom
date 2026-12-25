# Units from SKY130 HD Liberty: ns, pF. One ideal clock, synchronous reset.
create_clock -name core -period $period [get_ports clk]
set_clock_uncertainty -setup 0.20 [get_clocks core]
set_clock_uncertainty -hold 0.05 [get_clocks core]
set_clock_transition 0.10 [get_clocks core]

set data_inputs {}
foreach port [all_inputs] {
    if {[get_full_name $port] ne "clk"} { lappend data_inputs $port }
}
set_input_transition 0.10 $data_inputs
set_input_delay -clock core -max 2.00 $data_inputs
set_input_delay -clock core -min 0.30 $data_inputs
set_output_delay -clock core -max 2.00 [all_outputs]
set_output_delay -clock core -min -0.10 [all_outputs]
set_load 0.005 [all_outputs]
