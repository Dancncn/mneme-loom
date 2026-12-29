`timescale 1ns/1ps

// Non-intrusive feedback wrapper around scan_engine.
// ENABLE_PROF = 0 (default, EXEC_ONLY): no counters, no trace RAM, prof_rdata is
//               constant zero; every engine signal is a pure wire and synthesis
//               removes the probe completely.
// ENABLE_PROF = 1 (EXEC_PROF): observes engine ports only. The feedback port is
//               independent of cfg_we/cfg_addr and never feeds back into control.
module scan_probe_wrap #(
    parameter ENABLE_PROF = 0,
    parameter TRACE_DEPTH = 32,   // Power-of-two trace slots.
    parameter SAMPLE_SHIFT = 2    // Sample 1 of every 2^SAMPLE_SHIFT requests.
) (
    input  logic          clk,
    input  logic          rst_n,

    input  logic          cfg_we,
    input  logic   [14:0] cfg_addr,
    input  logic   [31:0] cfg_wdata,
    output logic          cfg_ready,
    output logic          status_valid,
    output logic   [31:0] status,
    input  logic          status_read,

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

    output logic          session_fire,
    output logic          start_fire,
    output logic          idle,

    // Dedicated read-only feedback port.
    input  logic    [7:0] prof_addr,
    output logic   [31:0] prof_rdata
);
    scan_engine engine (
        .clk(clk), .rst_n(rst_n),
        .cfg_we(cfg_we), .cfg_addr(cfg_addr), .cfg_wdata(cfg_wdata), .cfg_ready(cfg_ready),
        .status_valid(status_valid), .status(status), .status_read(status_read),
        .mem_req_valid(mem_req_valid), .mem_req_ready(mem_req_ready),
        .mem_req_addr(mem_req_addr), .mem_req_len(mem_req_len),
        .mem_rsp_valid(mem_rsp_valid), .mem_rsp_data(mem_rsp_data),
        .result_valid(result_valid), .result_ready(result_ready),
        .result_last(result_last), .result_id(result_id), .result_score(result_score),
        .session_fire(session_fire), .start_fire(start_fire), .idle(idle)
    );

    generate
        if (ENABLE_PROF != 0) begin : g_prof
            localparam logic [15:0] SAMPLE_MASK = (16'd1 << SAMPLE_SHIFT) - 16'd1;
            logic [31:0] start_cnt, req_cnt, beat_cnt, res_cnt;
            logic [15:0] lat_bucket [0:3];     // <32, <64, <96, >=96 from status[19:12]
            logic [7:0]  max_lat;
            logic [7:0]  max_gap;
            logic [15:0] trace_page [0:TRACE_DEPTH-1]; // page = beat_addr >> 4 (1 KiB page)
            logic [7:0]  trace_wr;
            logic [15:0] sample_div;
            logic        prev_status_valid;
            logic        req_fire;

            assign req_fire = mem_req_valid && mem_req_ready;

            always_ff @(posedge clk) begin
                if (!rst_n) begin
                    start_cnt <= '0; req_cnt <= '0; beat_cnt <= '0; res_cnt <= '0;
                    for (int i = 0; i < 4; i++) lat_bucket[i] <= '0;
                    max_lat <= '0; max_gap <= '0;
                    for (int i = 0; i < TRACE_DEPTH; i++) trace_page[i] <= '0;
                    trace_wr <= '0; sample_div <= '0;
                    prev_status_valid <= 1'b0;
                end else begin
                    prev_status_valid <= status_valid;
                    if (start_fire) start_cnt <= start_cnt + 32'd1;
                    if (req_fire) begin
                        req_cnt <= req_cnt + 32'd1;
                        sample_div <= sample_div + 16'd1;
                        if ((sample_div & SAMPLE_MASK) == 16'd0) begin
                            trace_page[trace_wr % TRACE_DEPTH] <= mem_req_addr[19:4];
                            trace_wr <= trace_wr + 8'd1;
                        end
                    end
                    if (mem_rsp_valid) beat_cnt <= beat_cnt + 32'd1;
                    if (result_valid && result_ready) res_cnt <= res_cnt + 32'd1;
                    // Count each completed query once, on status_valid rising.
                    if (status_valid && !prev_status_valid) begin
                        if (status[19:12] < 8'd32)      lat_bucket[0] <= lat_bucket[0] + 16'd1;
                        else if (status[19:12] < 8'd64) lat_bucket[1] <= lat_bucket[1] + 16'd1;
                        else if (status[19:12] < 8'd96) lat_bucket[2] <= lat_bucket[2] + 16'd1;
                        else                           lat_bucket[3] <= lat_bucket[3] + 16'd1;
                        if (status[19:12] > max_lat) max_lat <= status[19:12];
                        if (status[23:20] > max_gap) max_gap <= status[23:20];
                    end
                end
            end

            always_comb begin
                if (prof_addr < 8'd32) begin
                    prof_rdata = {16'd0, trace_page[prof_addr[4:0]]};
                end else begin
                    case (prof_addr)
                        8'd32:   prof_rdata = 32'h5052_4f46; // "PROF" magic id
                        8'd33:   prof_rdata = start_cnt;
                        8'd34:   prof_rdata = req_cnt;
                        8'd35:   prof_rdata = beat_cnt;
                        8'd36:   prof_rdata = res_cnt;
                        8'd37:   prof_rdata = {16'd0, max_gap, max_lat};
                        8'd38:   prof_rdata = {16'd0, lat_bucket[0]};
                        8'd39:   prof_rdata = {16'd0, lat_bucket[1]};
                        8'd40:   prof_rdata = {16'd0, lat_bucket[2]};
                        8'd41:   prof_rdata = {16'd0, lat_bucket[3]};
                        default: prof_rdata = 32'd0;
                    endcase
                end
            end
        end else begin : g_clean
            assign prof_rdata = 32'd0;
        end
    endgenerate
endmodule
