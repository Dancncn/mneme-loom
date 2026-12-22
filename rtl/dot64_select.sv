`timescale 1ns/1ps

module dot64_select (
    input  logic               clk,
    input  logic               rst_n,

    input  logic               cmd_valid,
    output logic               cmd_ready,
    input  logic         [1:0] cmd_policy,
    input  logic               cmd_first,
    input  logic         [7:0] cmd_latency,
    input  logic         [7:0] cmd_count,
    input  logic        [15:0] cmd_a_base,
    input  logic        [15:0] cmd_b_base,

    output logic               mem_req_valid,
    input  logic               mem_req_ready,
    output logic        [15:0] mem_req_addr,
    input  logic               mem_rsp_valid,
    input  logic        [31:0] mem_rsp_data,

    output logic               out_valid,
    output logic signed [31:0] out_sum,
    output logic               mac_fire,
    output logic               preloading,
    output logic               dispatch,
    output logic               selected_resident
);
    `include "plans.svh"

    logic [7:0] threshold;
    logic [1:0] latency_class;
    logic [3:0] slot;
    logic rule_resident, lookup;

    // Policies 0/1 force blocked/resident. Policy 2 and policy 3 with an
    // unknown latency use the count rule. A zero threshold means never.
    assign threshold     = cmd_first ? RULE_FIRST : RULE_BATCH;
    assign rule_resident = threshold != 0 && cmd_count >= threshold;
    assign lookup        = cmd_policy == 2'd3 && cmd_latency != 0;
    assign latency_class = cmd_latency <= 8'd6 ? 2'd0 :
                           cmd_latency <= 8'd10 ? 2'd1 : 2'd2;
    assign slot          = cmd_count >= 8'd16 ? 4'd15 : cmd_count[3:0] - 4'd1;

    logic engine_ready, engine_valid, request, pending;
    logic saved_resident;
    logic [7:0] saved_count;
    logic [15:0] saved_a_base, saved_b_base;

    assign request      = cmd_valid && cmd_count != 0;
    assign cmd_ready    = engine_ready && !pending;
    assign engine_valid = pending || (request && !lookup);
    assign dispatch     = engine_valid && engine_ready;
    assign selected_resident = pending ? saved_resident :
                               (cmd_policy[1] ? rule_resident : cmd_policy[0]);

    // The registered table read holds the complete command for one cycle.
    // Only its valid bit needs a reset. The engine cancels in-flight work.
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            pending <= 1'b0;
        end else if (cmd_ready && request && lookup) begin
            pending        <= 1'b1;
            saved_resident <= PLAN_BITS[{cmd_first, latency_class, slot}];
            saved_count    <= cmd_count;
            saved_a_base   <= cmd_a_base;
            saved_b_base   <= cmd_b_base;
        end else if (dispatch) begin
            pending <= 1'b0;
        end
    end

    dot64_mem engine (
        .clk(clk), .rst_n(rst_n),
        .cmd_valid(engine_valid), .cmd_ready(engine_ready),
        .cmd_resident(selected_resident),
        .cmd_count(pending ? saved_count : cmd_count),
        .cmd_a_base(pending ? saved_a_base : cmd_a_base),
        .cmd_b_base(pending ? saved_b_base : cmd_b_base),
        .mem_req_valid(mem_req_valid), .mem_req_ready(mem_req_ready),
        .mem_req_addr(mem_req_addr),
        .mem_rsp_valid(mem_rsp_valid), .mem_rsp_data(mem_rsp_data),
        .out_valid(out_valid), .out_sum(out_sum),
        .mac_fire(mac_fire), .preloading(preloading)
    );
endmodule
