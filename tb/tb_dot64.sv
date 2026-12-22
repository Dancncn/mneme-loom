`timescale 1ns/1ps

module tb_dot64;
    logic clk = 1;
    logic rst_n, in_valid, in_ready, out_valid;
    logic signed [7:0] in_a, in_b;
    logic signed [31:0] out_sum;
    dot64 dut (.*);

    integer cycles = 0;
    always #5 clk <= ~clk;
    always @(posedge clk) cycles <= cycles + 1;

    reg [8*64-1:0] label, replay_label;
    integer expected, held_sum;

    // Drive before the sampling edge, then observe the registered outputs
    // after nonblocking assignments. Even idle cycles must hold the last sum.
    task automatic tick(input logic reset_n, valid,
                        input logic signed [7:0] a, b,
                        input logic last);
        @(negedge clk);
        rst_n = reset_n;
        in_valid = valid;
        in_a = a;
        in_b = b;
        @(posedge clk);
        if (in_ready !== reset_n)
            $fatal(1, "%0s cycle %0d: ready=%b expected %b",
                   label, cycles + 1, in_ready, reset_n);
        #1;
        if (!reset_n) held_sum = 0;
        else if (last) held_sum = expected;
        if (out_valid !== last || out_sum !== held_sum)
            $fatal(1, "%0s cycle %0d: valid=%b sum=%0d expected valid=%b sum=%0d",
                   label, cycles, out_valid, out_sum, last, held_sum);
    endtask

    integer fd, count, n, i, x, y;
    integer stream_start, start_cycle, latency, stream_cycles;
    integer replay_sum = 0;
    logic signed [7:0] replay_a [0:63], replay_b [0:63];

    initial begin
        fd = $fopen("build/vectors.txt", "r");
        if (fd == 0) $fatal(1, "Cannot open build/vectors.txt");
        if ($fscanf(fd, "%d", count) != 1 || $isunknown(count) || count <= 0)
            $fatal(1, "Invalid vector count");

        label = "reset";
        tick(0, 1, 12, -34, 0);
        tick(1, 0, 12, -34, 0);
        stream_start = cycles;
        for (n = 0; n < count; n = n + 1) begin
            if ($fscanf(fd, "%s %d", label, expected) != 2 || $isunknown(expected))
                $fatal(1, "Invalid header for vector %0d", n);
            start_cycle = cycles;
            for (i = 0; i < 64; i = i + 1) begin
                if ($fscanf(fd, "%d %d", x, y) != 2 || $isunknown(x) || $isunknown(y)
                    || x < -128 || x > 127 || y < -128 || y > 127)
                    $fatal(1, "%0s: invalid INT8 pair %0d", label, i);
                if (expected != 0) begin
                    replay_a[i] = x[7:0];
                    replay_b[i] = y[7:0];
                    replay_label = label;
                    replay_sum = expected;
                end
                tick(1, 1, x[7:0], y[7:0], i == 63);
            end
            latency = cycles - start_cycle;
            if (latency != 64) $fatal(1, "%0s: took %0d cycles", label, latency);
        end
        stream_cycles = cycles - stream_start;
        if ($fscanf(fd, "%s", label) == 1) $fatal(1, "Unexpected trailing data");
        $fclose(fd);
        if (replay_sum == 0) $fatal(1, "Need a nonzero result for replay");

        // Abort just as the 64th pair is presented. Restart without an idle cycle.
        label = "abort";
        tick(1, 0, 0, 0, 0);
        repeat (63) tick(1, 1, -128, -128, 0);
        tick(0, 1, -128, -128, 0);

        label = replay_label;
        expected = replay_sum;
        start_cycle = cycles;
        for (i = 0; i < 64; i = i + 1) begin
            if (i == 1 || i == 63) tick(1, 0, -128, 127, 0);
            if (i == 31) repeat (2) tick(1, 0, -128, 127, 0);
            tick(1, 1, replay_a[i], replay_b[i], i == 63);
        end
        latency = cycles - start_cycle;
        if (latency != 68) $fatal(1, "Replay took %0d cycles", latency);
        tick(1, 0, 0, 0, 0);

        $display("PASS: %0d back-to-back vectors, %0d cycles total, %0d cycles/task",
                 count, stream_cycles, stream_cycles / count);
        $display("PASS: mid-task reset, replay %0s with 4 bubbles in %0d cycles",
                 label, latency);
        $finish;
    end
endmodule
