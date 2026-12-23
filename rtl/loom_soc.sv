`timescale 1ns/1ps

module loom_soc (
    input  logic               clk,
    input  logic               rst_n,
    input  logic        [31:0] job_config,
    input  logic        [31:0] job_bases,

    output logic               mem_req_valid,
    input  logic               mem_req_ready,
    output logic        [15:0] mem_req_addr,
    input  logic               mem_rsp_valid,
    input  logic        [31:0] mem_rsp_data,

    output logic               out_valid,
    output logic signed [31:0] out_sum,
    output logic               cfg_fire,
    output logic               start_fire,
    output logic               dispatch,
    output logic               selected_resident,
    output logic               prepared_hit,
    output logic               result_read,
    output logic               trap,
    output logic               fault,
    output logic               publish,
    output logic signed [31:0] publish_data,
    output logic               done
);
    logic cpu_valid, cpu_instr, cpu_ready;
    logic [31:0] cpu_addr, cpu_wdata, cpu_rdata;
    logic [3:0] cpu_wstrb;

    // The native memory interface suffices. Leave look-ahead, PCPI, IRQ
    // and tracing outputs unconnected.
    /* verilator lint_off PINCONNECTEMPTY */
    picorv32 #(.PROGADDR_RESET(32'h0)) cpu (
        .clk(clk), .resetn(rst_n), .trap(trap),
        .mem_valid(cpu_valid), .mem_instr(cpu_instr), .mem_ready(cpu_ready),
        .mem_addr(cpu_addr), .mem_wdata(cpu_wdata), .mem_wstrb(cpu_wstrb),
        .mem_rdata(cpu_rdata),
        .mem_la_read(), .mem_la_write(), .mem_la_addr(),
        .mem_la_wdata(), .mem_la_wstrb(),
        .pcpi_valid(), .pcpi_insn(), .pcpi_rs1(), .pcpi_rs2(),
        .pcpi_wr(1'b0), .pcpi_rd(32'b0), .pcpi_wait(1'b0), .pcpi_ready(1'b0),
        .irq(32'b0), .eoi(), .trace_valid(), .trace_data()
    );
    /* verilator lint_on PINCONNECTEMPTY */

    logic [31:0] rom [0:63];
    initial $readmemh("build/firmware.hex", rom);

    // Only ROM can serve instruction fetches. The accelerator has its own
    // external data port, independent of this local CPU address space.
    logic request, load, store, rom_read, config_read, bases_read;
    logic bus_valid, bus_ready, invalid_access, overrun;
    logic [31:0] bus_rdata;

    assign request     = rst_n && cpu_valid;
    assign load        = request && !cpu_instr && cpu_wstrb == 4'h0;
    assign store       = request && !cpu_instr && cpu_wstrb == 4'hf;
    assign rom_read    = request && cpu_wstrb == 4'h0 && cpu_addr < 32'h100;
    assign config_read = load && cpu_addr == 32'h1000;
    assign bases_read  = load && cpu_addr == 32'h1004;
    assign bus_valid   = (store && (cpu_addr == 32'h2000 || cpu_addr == 32'h2004))
                      || (load && cpu_addr == 32'h2008);
    assign publish     = store && cpu_addr == 32'h200c;
    assign publish_data = cpu_wdata;
    assign done        = store && cpu_addr == 32'h2010;

    assign cpu_ready = rom_read || config_read || bases_read || publish || done
                    || (bus_valid && bus_ready);
    assign cpu_rdata = rom_read    ? rom[cpu_addr[7:2]] :
                       config_read ? job_config :
                       bases_read  ? job_bases : bus_rdata;

    // Unmapped accesses stall until reset. Waiting on a legal RESULT load
    // is normal. PicoRV32 reports its own exceptions separately on trap.
    always_ff @(posedge clk) begin
        if (!rst_n)
            invalid_access <= 1'b0;
        else if (request && !bus_valid && !cpu_ready)
            invalid_access <= 1'b1;
    end
    assign fault = invalid_access || overrun;

    loom_mmio accel (
        .clk(clk), .rst_n(rst_n),
        .bus_valid(bus_valid), .bus_write(store), .bus_offset(cpu_addr[3:0]),
        .bus_wdata(cpu_wdata), .bus_ready(bus_ready), .bus_rdata(bus_rdata),
        .overrun(overrun),
        .mem_req_valid(mem_req_valid), .mem_req_ready(mem_req_ready),
        .mem_req_addr(mem_req_addr),
        .mem_rsp_valid(mem_rsp_valid), .mem_rsp_data(mem_rsp_data),
        .out_valid(out_valid), .out_sum(out_sum),
        .cfg_fire(cfg_fire), .start_fire(start_fire), .dispatch(dispatch),
        .selected_resident(selected_resident), .prepared_hit(prepared_hit),
        .result_read(result_read)
    );
endmodule
