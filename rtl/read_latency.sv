`timescale 1ns/1ps

// Passive monitor for a single outstanding burst. Include request stalls
// in the time to the first word, then ignore all remaining response beats.
module read_latency #(
    parameter bit SHIFT_ADD = 1'b0
) (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       mem_req_valid,
    input  logic       mem_req_ready,
    input  logic       mem_rsp_valid,
    output logic [7:0] estimate
);
    logic waiting;
    logic [7:0] elapsed;
    logic [9:0] avg_q;  // Two fractional bits. Zero means no sample yet.

    // EWMA with weight 1/4 for the latest sample, rounded to quarters.
    // Maximum intermediate value is 3*1020 + 4*255 + 2 = 4082.
    // Both forms fit in 12 bits. SHIFT_ADD leaves the DSP available for a MAC.
    logic [11:0] triple;
    logic [9:0] next_q;
    assign triple = SHIFT_ADD ? {1'b0, avg_q, 1'b0} + {2'b0, avg_q}
                              : 12'd3 * avg_q;
    assign next_q = 10'((triple + {2'b0, elapsed, 2'b0} + 12'd2) >> 2);
    assign estimate = avg_q[9:2] + {7'b0, avg_q[1]};

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            waiting <= 1'b0;
            elapsed <= '0;
            avg_q   <= '0;
        end else if (waiting && mem_rsp_valid) begin
            waiting <= 1'b0;
            elapsed <= '0;
            avg_q   <= avg_q == 0 ? {elapsed, 2'b0} : next_q;
        end else begin
            if (mem_req_valid && mem_req_ready)
                waiting <= 1'b1;
            if ((mem_req_valid || waiting) && elapsed != 8'hff)
                elapsed <= elapsed + 8'd1;
        end
    end
endmodule
