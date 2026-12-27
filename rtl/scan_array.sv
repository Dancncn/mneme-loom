`timescale 1ns/1ps

// 64 signed INT8 multipliers in four groups of 16. A beat takes one, two or four
// steps depending on how many groups a step enables. Operands arrive from the
// RAMs one cycle after `step`. Scores leave four cycles after the last step.
module scan_array (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               step,
    input  logic         [3:0] step_groups,
    input  logic               step_last,    // Last step of this beat.
    input  logic               step_end,     // This beat completes its vector.
    input  logic         [1:0] mode,         // Vectors per beat: 0 one, 1 two, 2 four.
    input  logic         [3:0] step_mask,    // Vectors present in this beat.
    input  logic        [19:0] step_id,      // Id of the first of them.
    input  logic       [511:0] data,
    input  logic       [511:0] query,
    output logic         [3:0] score_valid,
    output logic   [3:0][31:0] score,
    output logic   [3:0][19:0] score_id,
    output logic               busy
);
    logic [3:0] v1, v2, v3;                    // Group enables per stage.
    logic last1, last2, last3, last4, end1, end2, end3, end4;
    logic [3:0] mask1, mask2, mask3, mask4;
    logic [19:0] id1, id2, id3, id4;
    logic [511:0] a, b;
    logic signed [15:0] product [0:63];
    logic signed [19:0] partial [0:3];
    logic signed [31:0] acc, total;

    assign busy = |v1 || |v2 || |v3 || last4 || |score_valid;

    always_comb begin
        total = acc;
        for (int g = 0; g < 4; g++)
            total = total + 32'(partial[g]);
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            v1 <= '0; v2 <= '0; v3 <= '0;
            last1 <= 1'b0; last2 <= 1'b0; last3 <= 1'b0; last4 <= 1'b0;
            acc <= '0;
            score_valid <= '0;
        end else begin
            v1 <= step ? step_groups : 4'd0;
            v2 <= v1;
            v3 <= v2;
            last1 <= step && step_last;
            last2 <= last1;
            last3 <= last2;
            last4 <= last3;
            // Stage 4: partial sums of every group in the beat are stable here.
            score_valid <= '0;
            if (last4) begin
                if (mode != 2'd0) begin
                    score_valid <= mask4;
                end else begin
                    score_valid <= {3'd0, end4};
                    acc <= end4 ? '0 : total;
                end
            end
        end
    end

    // Data path registers need no reset. Idle groups hold their operands.
    always_ff @(posedge clk) begin
        if (step) begin
            end1 <= step_end; mask1 <= step_mask; id1 <= step_id;
        end
        end2 <= end1; mask2 <= mask1; id2 <= id1;
        end3 <= end2; mask3 <= mask2; id3 <= id2;
        end4 <= end3; mask4 <= mask3; id4 <= id3;
        for (int g = 0; g < 4; g++) begin
            if (v1[g]) begin
                a[g*128 +: 128] <= query[g*128 +: 128];
                b[g*128 +: 128] <= data[g*128 +: 128];
            end
            if (v2[g])
                for (int i = 0; i < 16; i++)
                    product[g*16 + i] <= $signed(a[(g*16 + i)*8 +: 8]) * $signed(b[(g*16 + i)*8 +: 8]);
        end
        if (last4) begin
            for (int i = 0; i < 4; i++)
                score_id[i] <= id4 + 20'(i);
            case (mode)
                2'd0: score[0] <= total;
                2'd1: begin
                    score[0] <= 32'(partial[0]) + 32'(partial[1]);
                    score[1] <= 32'(partial[2]) + 32'(partial[3]);
                end
                default:
                    for (int i = 0; i < 4; i++)
                        score[i] <= 32'(partial[i]);
            endcase
        end
    end

    genvar g;
    generate
        for (g = 0; g < 4; g = g + 1) begin : group
            logic signed [19:0] sum;
            always_comb begin
                sum = '0;
                for (int i = 0; i < 16; i++)
                    sum = sum + 20'(product[g*16 + i]);
            end
            always_ff @(posedge clk)
                if (v3[g]) partial[g] <= sum;
        end
    endgenerate
endmodule
