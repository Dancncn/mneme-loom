`timescale 1ns/1ps

// PicoRV32 runs the control firmware. The host sends 32-bit words through one
// stream and receives results straight from the engine.
module scan_soc (
    input  logic          clk,
    input  logic          rst_n,
    input  logic          host_valid,
    output logic          host_ready,
    input  logic   [31:0] host_data,

    output logic          mem_req_valid,
    input  logic          mem_req_ready,
    output logic   [19:0] mem_req_addr,
    output logic    [4:0] mem_req_len,
    input  logic          mem_rsp_valid,
    input  logic  [511:0] mem_rsp_data,

    output logic          result_valid,
    input  logic          result_ready,
    output logic          result_last,
    output logic   [19:0] result_id,
    output logic   [31:0] result_score,

    output logic          done,              // Status published by the firmware.
    output logic   [31:0] done_status,
    output logic          session_fire,
    output logic          start_fire,
    output logic          engine_idle,
    output logic          trap,
    output logic          fault
);
    logic cpu_valid, cpu_instr, cpu_ready;
    logic [31:0] cpu_addr, cpu_wdata, cpu_rdata;
    logic [3:0] cpu_wstrb;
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
    initial $readmemh("build/scan/firmware.hex", rom);

    logic request, load, store, rom_read, host_read, status_read, engine_write, publish;
    logic cfg_ready, status_valid;
    logic [31:0] status;
    assign request      = rst_n && cpu_valid;
    assign load         = request && !cpu_instr && cpu_wstrb == 4'h0;
    assign store        = request && !cpu_instr && cpu_wstrb == 4'hf;
    assign rom_read     = request && cpu_wstrb == 4'h0 && cpu_addr < 32'h100;
    assign host_read    = load && cpu_addr == 32'h1000;
    assign status_read  = load && cpu_addr == 32'h2014;
    assign engine_write = store && cpu_addr[31:15] == 0 && cpu_addr[14:12] >= 3'd2
                          && cpu_addr[14:12] <= 3'd6;
    assign publish      = store && cpu_addr == 32'h7000;
    assign host_ready   = host_read;
    assign done         = publish;
    assign done_status  = cpu_wdata;
    assign cpu_ready    = rom_read || publish || (host_read && host_valid)
                          || (status_read && status_valid) || (engine_write && cfg_ready);
    assign cpu_rdata    = rom_read ? rom[cpu_addr[7:2]] : host_read ? host_data : status;
    always_ff @(posedge clk) begin
        if (!rst_n)
            fault <= 1'b0;
        else if (request && !(rom_read || host_read || status_read || engine_write || publish))
            fault <= 1'b1;
    end

    scan_engine engine (
        .clk(clk), .rst_n(rst_n),
        .cfg_we(engine_write), .cfg_addr(cpu_addr[14:0]), .cfg_wdata(cpu_wdata),
        .cfg_ready(cfg_ready), .status_valid(status_valid), .status(status),
        .status_read(status_read && status_valid),
        .mem_req_valid(mem_req_valid), .mem_req_ready(mem_req_ready),
        .mem_req_addr(mem_req_addr), .mem_req_len(mem_req_len),
        .mem_rsp_valid(mem_rsp_valid), .mem_rsp_data(mem_rsp_data),
        .result_valid(result_valid), .result_ready(result_ready),
        .result_last(result_last), .result_id(result_id), .result_score(result_score),
        .session_fire(session_fire), .start_fire(start_fire), .idle(engine_idle)
    );
endmodule
