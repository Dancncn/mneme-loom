"""LPDDR5-6400, one x16 channel of 16 Gb. Peak 12.8 GB/s at an 800 MHz clock.

Export with `python3 -m ramulator export` (see the scan-dram target in Makefile).
"""

import ramulator

dram = ramulator.dram.LPDDR5(org_preset="LPDDR5_16Gb_x16", timing_preset="LPDDR5_6400")
controller = ramulator.controller.LPDDR5(
    dram=dram,
    scheduler=ramulator.scheduler.FRFCFS(),
    refresh_manager=ramulator.refresh_manager.AllBank(),
    row_policy=ramulator.row_policy.Open(),
    addr_mapper=ramulator.addr_mapper.MOP4CLXOR(),
)
memory = ramulator.memory_system.GenericDRAM(
    clock_ratio=1, controllers=[controller],
    channel_mapper=ramulator.channel_mapper.CacheLineInterleave())
ramulator.Simulation(ramulator.frontend.External(clock_ratio=1), memory)
