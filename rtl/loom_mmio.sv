`timescale 1ns/1ps

module loom_mmio (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               bus_valid,
    input  logic               bus_write,
    input  logic         [3:0] bus_offset,
    input  logic        [31:0] bus_wdata,
    output logic               bus_ready,
    output logic        [31:0] bus_rdata,
    output logic               overrun,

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
    output logic               result_read
);
    logic write_cfg, write_start, read_result, cmd_ready, result_full;
    assign write_cfg   =  bus_write && bus_offset == 4'h0;
    assign write_start =  bus_write && bus_offset == 4'h4;
    assign read_result = !bus_write && bus_offset == 4'h8;
    assign bus_ready   = rst_n && (((write_cfg || write_start) && cmd_ready)
                                    || (read_result && result_full));
    assign cfg_fire    = bus_valid && bus_ready && write_cfg;
    assign start_fire  = bus_valid && bus_ready && write_start;
    assign result_read = bus_valid && bus_ready && read_result;

    // Forward CONFIG on its write edge for early lookup. START supplies
    // the two base addresses and uses the latched policy, hint and count.
    logic [18:0] cfg, fields;
    always_ff @(posedge clk) begin
        if (!rst_n)
            cfg <= '0;
        else if (cfg_fire)
            cfg <= bus_wdata[18:0];
    end
    assign fields = cfg_fire ? bus_wdata[18:0] : cfg;

    logic unused_mac_fire, unused_preloading;
    dot64_select selector (
        .clk(clk), .rst_n(rst_n),
        .cfg_valid(cfg_fire), .cfg_overlap(bus_wdata[19]),
        .cmd_valid(bus_valid && write_start), .cmd_ready(cmd_ready),
        .cmd_first(fields[18]), .cmd_policy(fields[17:16]),
        .cmd_latency(fields[15:8]), .cmd_count(fields[7:0]),
        .cmd_a_base(bus_wdata[15:0]), .cmd_b_base(bus_wdata[31:16]),
        .mem_req_valid(mem_req_valid), .mem_req_ready(mem_req_ready),
        .mem_req_addr(mem_req_addr),
        .mem_rsp_valid(mem_rsp_valid), .mem_rsp_data(mem_rsp_data),
        .out_valid(out_valid), .out_sum(out_sum),
        .mac_fire(unused_mac_fire), .preloading(unused_preloading),
        .dispatch(dispatch), .selected_resident(selected_resident),
        .prepared_hit(prepared_hit)
    );

    // Firmware must drain results in order. Never block START on an unread
    // result: a stalled CPU cannot issue the read. Keep the old result on
    // overflow, but allow a read and a new result to share the same edge.
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            result_full <= 1'b0;
            bus_rdata   <= '0;
            overrun     <= 1'b0;
        end else if (out_valid) begin
            if (result_full && !result_read)
                overrun <= 1'b1;
            else begin
                bus_rdata   <= out_sum;
                result_full <= 1'b1;
            end
        end else if (result_read) begin
            result_full <= 1'b0;
        end
    end
endmodule
