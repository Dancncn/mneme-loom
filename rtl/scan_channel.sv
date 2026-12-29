// One channel of the v2 scan engine: a private vector store, LANES INT8
// multipliers, and a running maximum. One vector per cycle, so a channel
// takes VECS cycles to scan its share of the corpus, plus one command cycle.
module scan_channel #(
    parameter int VECS  = 8,
    parameter int LANES = 64
) (
    input  logic                clk,
    input  logic                rst,
    input  logic                we,
    input  logic [15:0]         waddr,
    input  logic [LANES*8-1:0]  wdata,
    input  logic                start,
    input  logic [LANES*8-1:0]  q,
    output logic                done,
    output logic signed [31:0]  score,
    output logic [15:0]         index
);

    logic signed [7:0] mem [0:VECS-1][0:LANES-1];

    logic [15:0]        idx;
    logic               busy;
    logic signed [31:0] dot;

    always @(posedge clk) begin
        if (we) begin
            for (int j = 0; j < LANES; j++)
                mem[waddr[15:0] < VECS ? waddr[15:0] : 0][j] <= $signed(wdata[j*8 +: 8]);
        end
    end

    always @* begin
        dot = 0;
        for (int j = 0; j < LANES; j++)
            dot = dot + ($signed(mem[idx[15:0] < VECS ? idx[15:0] : 0][j]) *
                         $signed(q[j*8 +: 8]));
    end

    always @(posedge clk) begin
        if (rst) begin
            busy  <= 1'b0;
            done  <= 1'b0;
            idx   <= 16'd0;
            score <= -32'sd1000000;
            index <= 16'd0;
        end else begin
            done <= 1'b0;
            if (!busy && start) begin
                busy  <= 1'b1;
                idx   <= 16'd0;
                score <= -32'sd1000000;
                index <= 16'd0;
            end else if (busy) begin
                if (dot > score) begin        // strict: earliest index wins a tie
                    score <= dot;
                    index <= idx;
                end
                if (idx == VECS - 1) begin
                    busy <= 1'b0;
                    done <= 1'b1;
                end else begin
                    idx <= idx + 16'd1;
                end
            end
        end
    end

endmodule
