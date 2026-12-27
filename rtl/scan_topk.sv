`timescale 1ns/1ps

// Four insertion sorters accept up to four scores per cycle. Draining merges
// their heads and yields one result per cycle. Neither rate depends on data.
// Higher scores win, equal scores go to the smaller id.
module scan_topk #(
    parameter DEPTH = 16
) (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               clear,
    input  logic         [3:0] in_valid,
    input  logic   [3:0][31:0] in_score,
    input  logic   [3:0][19:0] in_id,
    input  logic               pop,
    output logic               head_valid,
    output logic        [31:0] head_score,
    output logic        [19:0] head_id
);
    // {valid, score with inverted sign bit, inverted id} orders as unsigned.
    logic [3:0][52:0] head;
    logic [52:0] left, right, best;
    logic pick_left_1, pick_right_1, pick_right;
    logic [3:0] pops;

    assign pick_left_1  = head[1] > head[0];
    assign pick_right_1 = head[3] > head[2];
    assign left       = pick_left_1  ? head[1] : head[0];
    assign right      = pick_right_1 ? head[3] : head[2];
    assign pick_right = right > left;
    assign best       = pick_right ? right : left;
    assign head_valid = best[52];
    assign head_score = {~best[51], best[50:20]};
    assign head_id    = ~best[19:0];
    assign pops = {pick_right && pick_right_1, pick_right && !pick_right_1,
                   !pick_right && pick_left_1, !pick_right && !pick_left_1} & {4{pop}};

    genvar s;
    generate
        for (s = 0; s < 4; s = s + 1) begin : sorter
            logic [DEPTH*53-1:0] entry;      // Entry 0, the best, in the low bits.
            logic [52:0] key;
            logic [DEPTH-1:0] wins;
            assign key = {1'b1, ~in_score[s][31], in_score[s][30:0], ~in_id[s]};
            assign head[s] = entry[52:0];
            always_comb
                for (int i = 0; i < DEPTH; i++)
                    wins[i] = key > entry[i*53 +: 53];
            always_ff @(posedge clk) begin
                if (!rst_n || clear)
                    entry <= '0;
                else if (pops[s])
                    entry <= {53'd0, entry[DEPTH*53-1:53]};
                else if (in_valid[s]) begin
                    if (wins[0]) entry[52:0] <= key;
                    for (int i = 1; i < DEPTH; i++)
                        if (wins[i]) entry[i*53 +: 53] <= wins[i-1] ? entry[(i-1)*53 +: 53] : key;
                end
            end
        end
    endgenerate
endmodule
