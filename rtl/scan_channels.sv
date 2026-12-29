// N channels behind one broadcast command, plus a merge tree.
//
// The query is fanned out unchanged to every channel; each channel scans its
// own share of the corpus and reports a local maximum; the merge tree reduces
// N candidates in ceil(log2 N) cycles. Only the query goes in and only the
// winner comes out, which is the point of v2: the corpus never crosses pins.
//
// Latency from start to done is VECS + 1 + ceil(log2 N) cycles, matching the
// closed form in docs/channels-v2.md section 4. Ties go to the lower channel,
// so the winner has the smallest global index.
module scan_channels #(
    parameter int N     = 8,
    parameter int VECS  = 8,
    parameter int LANES = 64
) (
    input  logic                clk,
    input  logic                rst,
    input  logic                we,
    input  logic [15:0]         wch,
    input  logic [15:0]         waddr,
    input  logic [LANES*8-1:0]  wdata,
    input  logic                start,
    input  logic [LANES*8-1:0]  q,
    output logic                done,
    output logic signed [31:0]  score,
    output logic [15:0]         index,
    output logic [15:0]         channel
);

    logic               ch_done  [0:N-1];
    logic signed [31:0] ch_score [0:N-1];
    logic [15:0]        ch_index [0:N-1];

    genvar g;
    generate
        for (g = 0; g < N; g++) begin : slice
            scan_channel #(.VECS(VECS), .LANES(LANES)) u_ch (
                .clk   (clk),
                .rst   (rst),
                .we    (we && (wch == g)),
                .waddr (waddr),
                .wdata (wdata),
                .start (start),
                .q     (q),
                .done  (ch_done[g]),
                .score (ch_score[g]),
                .index (ch_index[g])
            );
        end
    endgenerate

    logic all_done;
    always @* begin
        all_done = 1'b1;
        for (int i = 0; i < N; i++)
            all_done = all_done && ch_done[i];
    end

    // Surviving candidates in (score, global index) form. The first stage runs
    // in the cycle the channels report, so the total merge cost is log2 N.
    logic signed [31:0] ms [0:N-1];
    logic [15:0]        mi [0:N-1];
    logic [15:0]        width;
    logic               merging;

    always @(posedge clk) begin
        if (rst) begin
            merging <= 1'b0;
            done    <= 1'b0;
            width   <= N;
            score   <= -32'sd1000000;
            index   <= 16'd0;
            channel <= 16'd0;
        end else begin
            done <= 1'b0;

            if (!merging) begin
                if (all_done) begin
                    if (N == 1) begin
                        done    <= 1'b1;
                        score   <= ch_score[0];
                        index   <= ch_index[0];
                        channel <= 16'd0;
                    end else begin
                        for (int i = 0; i < N/2; i++) begin
                            if (ch_score[2*i] >= ch_score[2*i+1]) begin
                                ms[i] <= ch_score[2*i];
                                mi[i] <= 2*i*VECS + ch_index[2*i];
                            end else begin
                                ms[i] <= ch_score[2*i+1];
                                mi[i] <= (2*i+1)*VECS + ch_index[2*i+1];
                            end
                        end
                        if (N == 2) begin
                            done <= 1'b1;
                            if (ch_score[0] >= ch_score[1]) begin
                                score <= ch_score[0];
                                index <= ch_index[0];
                                channel <= 16'd0;
                            end else begin
                                score <= ch_score[1];
                                index <= VECS + ch_index[1];
                                channel <= 16'd1;
                            end
                        end else begin
                            merging <= 1'b1;
                            width   <= N/2;
                        end
                    end
                end
            end else begin
                for (int i = 0; i < N/2; i++) begin
                    if (i < width/2) begin
                        if (ms[2*i] >= ms[2*i+1]) begin
                            ms[i] <= ms[2*i];
                            mi[i] <= mi[2*i];
                        end else begin
                            ms[i] <= ms[2*i+1];
                            mi[i] <= mi[2*i+1];
                        end
                    end
                end
                if (width == 2) begin
                    merging <= 1'b0;
                    done    <= 1'b1;
                    if (ms[0] >= ms[1]) begin
                        score   <= ms[0];
                        index   <= mi[0];
                        channel <= mi[0] / VECS;
                    end else begin
                        score   <= ms[1];
                        index   <= mi[1];
                        channel <= mi[1] / VECS;
                    end
                end else begin
                    width <= width / 2;
                end
            end
        end
    end

endmodule
