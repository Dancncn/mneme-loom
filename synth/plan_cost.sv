`timescale 1ns/1ps

// Matched synthesis tops. MODE=0 fixes the policy to the count rule, MODE=1
// exposes all policies, MODE=2 optionally sources the hint from the last job,
// MODE=3 keeps the same function but implements the EWMA with a shift and add.
module plan_cost #(parameter integer MODE = 0) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               cfg_valid,
    input  logic               cfg_overlap,
    input  logic               cmd_valid,
    output logic               cmd_ready,
    input  logic         [1:0] cmd_policy,
    input  logic               cmd_first,
    input  logic         [7:0] cmd_latency,
    input  logic               use_history,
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
    output logic               prepared_hit,
    output logic               selected_resident
);
    logic [7:0] effective_history;
    if (MODE == 2 || MODE == 3) begin : g_history
        logic [7:0] estimate, history;
        logic complete;
        // Dispatch precedes the first request. Start a fresh EWMA every job.
        read_latency #(.SHIFT_ADD(MODE == 3)) monitor (
            .rst_n(rst_n && !dispatch), .estimate(estimate), .*
        );
        // Only the final result coincides with ready. Forward the estimate
        // if the next CONFIG or START arrives on that very edge.
        assign complete = out_valid && cmd_ready;
        always_ff @(posedge clk) begin
            if (!rst_n)
                history <= '0;
            else if (complete)
                history <= estimate;
        end
        assign effective_history = complete ? estimate : history;
    end else begin : g_external
        assign effective_history = cmd_latency;
    end

    dot64_select selector (
        .cmd_policy(MODE == 0 ? 2'd2 : cmd_policy),
        .cmd_latency(use_history ? effective_history : cmd_latency), .*
    );
endmodule
