// Self-checking test for the v2 channel engine. Every case fills the channels
// with pseudo-random vectors, issues one broadcast query, computes the expected
// winner by brute force, and checks score, index, channel and latency against
// the closed form VECS + 1 + ceil(log2 N).
`timescale 1ns/1ps

module check_scan #(parameter int N = 8) (input logic clk);
    localparam int VECS  = 8;
    localparam int LANES = 64;
    localparam int LOGN  = (N > 1) ? $clog2(N) : 0;

    logic               rst = 1'b1;
    logic               we = 1'b0;
    logic [15:0]        wch = 16'd0;
    logic [15:0]        waddr = 16'd0;
    logic [LANES*8-1:0] wdata = '0;
    logic               start = 1'b0;
    logic [LANES*8-1:0] q = '0;
    logic               done;
    logic signed [31:0] score;
    logic [15:0]        index;
    logic [15:0]        channel;

    scan_channels #(.N(N), .VECS(VECS), .LANES(LANES)) dut (
        .clk(clk), .rst(rst), .we(we), .wch(wch), .waddr(waddr), .wdata(wdata),
        .start(start), .q(q), .done(done), .score(score), .index(index),
        .channel(channel)
    );

    logic signed [7:0] model [0:N*VECS-1][0:LANES-1];
    logic signed [7:0] query [0:LANES-1];

    integer cyc = 0;
    always @(posedge clk) cyc = cyc + 1;

    integer seed;
    integer t0, t1, lat, errors;
    integer best_score, bi, dot;

    initial begin
        seed = 32'h1234 + N;
        errors = 0;

        repeat (2) @(negedge clk);
        rst = 1'b0;

        // Fill every channel through the write port, keeping a model copy.
        for (int i = 0; i < N*VECS; i++) begin
            @(negedge clk);
            we    = 1'b1;
            wch   = i / VECS;
            waddr = i % VECS;
            wdata = '0;
            for (int j = 0; j < LANES; j++) begin
                model[i][j] = $random(seed);
                wdata[j*8 +: 8] = model[i][j];
            end
        end
        @(negedge clk);
        we = 1'b0;

        // One query, broadcast unchanged to all channels.
        for (int j = 0; j < LANES; j++) begin
            query[j] = $random(seed);
            q[j*8 +: 8] = query[j];
        end

        // Brute force: largest dot product, lowest global index wins a tie.
        best_score = -1000000;
        bi = 0;
        for (int i = 0; i < N*VECS; i++) begin
            dot = 0;
            for (int j = 0; j < LANES; j++)
                dot = dot + model[i][j] * query[j];
            if (dot > best_score) begin
                best_score = dot;
                bi = i;
            end
        end

        @(negedge clk);
        start = 1'b1;
        @(posedge clk);
        #1 t0 = cyc;
        @(negedge clk);
        start = 1'b0;

        while (!done) begin
            @(posedge clk);
            #1;
        end
        t1 = cyc;
        // t0 is the edge that samples the command, so the command cycle counts.
        lat = t1 - t0 + 1;

        if (score !== best_score) begin
            $display("FAIL N=%0d score %0d, expected %0d", N, score, best_score);
            errors = errors + 1;
        end
        if (index !== bi) begin
            $display("FAIL N=%0d index %0d, expected %0d", N, index, bi);
            errors = errors + 1;
        end
        if (channel !== bi / VECS) begin
            $display("FAIL N=%0d channel %0d, expected %0d", N, channel, bi / VECS);
            errors = errors + 1;
        end
        if (lat !== VECS + 1 + LOGN) begin
            $display("FAIL N=%0d latency %0d, expected %0d", N, lat, VECS + 1 + LOGN);
            errors = errors + 1;
        end

        if (errors == 0)
            $display("PASS N=%0d winner=%0d score=%0d latency=%0d",
                     N, bi, best_score, lat);
        else begin
            $display("FAIL N=%0d with %0d errors", N, errors);
            tb_scan_channels.failed = tb_scan_channels.failed + 1;
        end

        tb_scan_channels.finished = tb_scan_channels.finished + 1;
        if (tb_scan_channels.finished == 2) begin
            if (tb_scan_channels.failed) $fatal(1, "channel engine test failed");
            $display("PASS all channel configurations");
            $finish;
        end
    end
endmodule

module tb_scan_channels;
    integer finished = 0;
    integer failed = 0;
    logic clk = 1'b0;
    always #5 clk = ~clk;

    check_scan #(.N(2)) u_two (clk);
    check_scan #(.N(8)) u_eight (clk);
endmodule
