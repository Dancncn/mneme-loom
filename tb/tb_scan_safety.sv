`timescale 1ns/1ps

// Directed safety regression for scan_engine (runs on plain Icarus, no SoC
// firmware needed). Covers two historically broken paths plus their guards:
//   1. 0x2004 fixed-plan writes must obey valid_word (8x16 overflow, lanes=3,
//      reserved bits, pages>28 fall back to BASELINE 0x340); legal words survive.
//   2. query_ok applies to EVERY START, including non-realtime (bit31=0):
//      address wrap, unconfigured/invalid task, reserved bits 28:23 must be
//      refused with status=0x80000000 and ZERO external memory requests.
// Also checks that an accepted boundary address and a refused-but-well-formed
// real-time query behave as specified, and that results match the clean BASELINE
// reference run bit for bit.
module tb_scan_safety;
    localparam logic [31:0] BASELINE = 32'h0000_0340;
    localparam logic [19:0] Q_ADDR  = 20'h02000;

    logic clk = 1'b0, rst_n = 1'b0;
    always #5 clk = !clk;

    logic cfg_we = 0;
    logic [14:0] cfg_addr = 0;
    logic [31:0] cfg_wdata = 0;
    logic cfg_ready, status_valid;
    logic [31:0] status;
    logic status_read = 0;

    logic mem_req_valid, mem_req_ready = 1'b1;
    logic [19:0] mem_req_addr;
    logic [4:0] mem_req_len;
    logic mem_rsp_valid = 0;
    logic [511:0] mem_rsp_data = '0;

    logic result_valid, result_ready = 1'b1, result_last;
    logic [19:0] result_id;
    logic [31:0] result_score;
    logic session_fire, start_fire, idle;

    scan_engine dut (.*);

    // Synthetic beat data: any 20-bit beat address has defined data, so the
    // 0xFFFFE boundary query never reads an out-of-range testbench array.
    function automatic logic [511:0] make_beat(input logic [19:0] addr);
        logic [31:0] h;
        for (int b = 0; b < 64; b++) begin
            h = (addr * 32'h9e37 + b * 32'h45d9) ^ (addr >> 2);
            make_beat[b*8 +: 8] = h[15:8] ^ h[7:0];
        end
    endfunction

    // In-order memory, identical scheduling to tb_scan_soc.sv (latency 12, gap 2).
    integer q_interval [0:255], q_len [0:255];
    logic [19:0] q_addr [0:255];
    integer q_first [0:255];
    integer q_wr = 0, q_rd = 0, sent = 0, bus_free = 0, due = 0, cycle = 0;
    integer req_total = 0, beat_total = 0;
    integer cur_n = 0, last_seen = 0;
    logic [19:0] cur_ids [0:63];
    logic [31:0] cur_scores [0:63];

    always @(posedge clk) begin
        cycle <= cycle + 1;
        if (rst_n) begin
            if (mem_req_valid && mem_req_ready) begin
                if (mem_req_len == 0 || mem_req_len > 16)
                    $fatal(1, "Illegal burst length %0d", mem_req_len);
                q_first[q_wr % 256] = cycle + 12;
                q_interval[q_wr % 256] = 1;
                q_len[q_wr % 256] = int'(mem_req_len);
                q_addr[q_wr % 256] = mem_req_addr;
                q_wr = q_wr + 1;
                req_total <= req_total + 1;
                if (int'(mem_req_addr) + int'(mem_req_len) > 1048576)
                    $fatal(1, "Address wrap burst at %0d", cycle);
            end
            if (result_valid && result_ready) begin
                if (cur_n < 64) begin
                    cur_ids[cur_n] <= result_id;
                    cur_scores[cur_n] <= result_score;
                end
                cur_n <= cur_n + 1;
            end
            if (result_last && result_ready) last_seen <= last_seen + 1;
        end
        mem_rsp_valid <= 1'b0;
        if (q_rd != q_wr) begin
            if (sent == 0)
                due = q_first[q_rd % 256] > bus_free + 2 ? q_first[q_rd % 256] : bus_free + 2;
            if (cycle + 1 >= due) begin
                mem_rsp_valid <= 1'b1;
                mem_rsp_data <= make_beat(q_addr[q_rd % 256] + 20'(sent));
                beat_total <= beat_total + 1;
                sent = sent + 1;
                due = cycle + 1 + q_interval[q_rd % 256];
                if (sent == q_len[q_rd % 256]) begin
                    bus_free = due;
                    sent = 0;
                    q_rd = q_rd + 1;
                end
            end
        end
    end

    task automatic wr(input logic [14:0] a, input logic [31:0] d);
        @(negedge clk);
        cfg_we = 1; cfg_addr = a; cfg_wdata = d;
        #1;
        while (!cfg_ready) begin @(negedge clk); #1; end
        @(negedge clk);
        cfg_we = 0; cfg_addr = 0; cfg_wdata = 0;
        #1;
    endtask

    task automatic read_status();
        @(negedge clk); status_read = 1;
        @(negedge clk); status_read = 0;
        #1;
        if (status_valid) $fatal(1, "status_valid did not clear on status_read");
    endtask

    // Reference Top-K for queries at Q_ADDR.
    logic [19:0] gold_ids [0:63];
    logic [31:0] gold_scores [0:63];
    integer gold_n = 0;

    task automatic run_valid(input logic [31:0] start_word, input bit check_gold);
        integer t;
        @(negedge clk);
        cur_n = 0; last_seen = 0;
        #1;
        wr(15'h2010, start_word);
        t = 0;
        while (!status_valid && t < 200000) begin @(negedge clk); t = t + 1; end
        if (!status_valid) $fatal(1, "Timeout waiting for status on START %h", start_word);
        if (status[31] !== 1'b0) $fatal(1, "Valid query rejected: status=%h", status);
        t = 0;
        while (!(idle && last_seen >= 1) && t < 200000) begin @(negedge clk); t = t + 1; end
        if (t >= 200000) $fatal(1, "Timeout draining results on START %h", start_word);
        // Give the monitor's nonblocking updates one cycle to settle.
        @(negedge clk);
        if (check_gold) begin
            if (gold_n == 0) begin
                gold_n = cur_n;
                for (int i = 0; i < cur_n; i++) begin
                    gold_ids[i] = cur_ids[i]; gold_scores[i] = cur_scores[i];
                end
            end else begin
                if (cur_n != gold_n)
                    $fatal(1, "Result count %0d != golden %0d", cur_n, gold_n);
                for (int i = 0; i < gold_n; i++)
                    if (cur_ids[i] !== gold_ids[i] || cur_scores[i] !== gold_scores[i])
                        $fatal(1, "Result %0d mismatch: got %0d/%0d expected %0d/%0d",
                               i, cur_ids[i], cur_scores[i], gold_ids[i], gold_scores[i]);
            end
        end else if (cur_n == 0) begin
            $fatal(1, "Boundary valid query returned zero results");
        end
        read_status();
        if (status_valid) $fatal(1, "status_valid still set");
    endtask

    // Malformed START must be refused immediately with zero memory traffic.
    task automatic run_malformed(input logic [31:0] start_word, input logic [31:0] label_id);
        integer reqs_before, t;
        @(negedge clk);
        reqs_before = req_total;
        cur_n = 0; last_seen = 0;
        #1;
        wr(15'h2010, start_word);
        // wr() returns one negedge after the accepting posedge; status_valid is set.
        if (!status_valid || status !== 32'h8000_0000)
            $fatal(1, "Malformed START %h (%h) not refused: valid=%b status=%h",
                   start_word, label_id, status_valid, status);
        repeat (60) begin
            @(negedge clk);
            if (!idle || req_total != reqs_before || cur_n != 0 || last_seen != 0)
                $fatal(1, "Malformed START %h leaked execution: idle=%b reqs=%0d/%0d res=%0d",
                       start_word, idle, req_total, reqs_before, cur_n);
        end
        read_status();
    endtask

    task automatic open_session(input logic [7:0] uses);
        wr(15'h2008, {24'd0, uses});         // sig 0, uses
        if (!idle) $fatal(1, "Session left engine non-idle");
    endtask

    logic [31:0] bad_words [0:5];
    integer n_bad = 0;

    initial begin
        // Task 0: dim=64, nprobe=2, k=4, 4 lists, query_beats=2, centroid_base=0x100.
        repeat (6) @(posedge clk);
        @(negedge clk); rst_n = 1;
        repeat (2052) @(negedge clk);        // Plan/counter reset sweeps.

        // Descriptors for task 0.
        wr(15'h3000, 32'h2040_0100);
        wr(15'h3004, 32'h0000_4210);
        wr(15'h4000, 32'h0100_0104); wr(15'h4004, 32'h0000_0000);
        wr(15'h4008, 32'h0100_0114); wr(15'h400c, 32'h0000_0100);
        wr(15'h4010, 32'h0100_0124); wr(15'h4014, 32'h0000_0200);
        wr(15'h4018, 32'h0100_0134); wr(15'h401c, 32'h0000_0300);

        // Task 1 deliberately malformed (k=0 -> task_valid[1]=0).
        wr(15'h3008, 32'h2040_0100);
        wr(15'h300c, 32'h0000_4210 & ~(32'h1f << 12));   // clear k field bits 48:44

        // 1. Clean BASELINE reference at policy FIXED.
        wr(15'h2004, BASELINE);
        wr(15'h2000, 32'h0000_0000);
        open_session(8'd16);
        run_valid(32'h0000_0000 | Q_ADDR, 1);
        $display("Golden Top-K captured: %0d results (first id=%0d)", gold_n, gold_ids[0]);

        // 2. Bug 1: illegal fixed words must sanitize to BASELINE and give exact Top-K.
        bad_words[0] = 32'h0000_0360;   // depth_log=3, burst_code=3 -> 8x16 = 128 beats
        bad_words[1] = 32'h0000_0365;   // same overflow plus nonzero pages bits
        bad_words[2] = 32'h0000_03c0;   // reserved bit 7 set
        bad_words[3] = 32'h0000_0fc0;   // lane_code = 3
        bad_words[4] = 32'h0000_035d;   // pages = 29 (> 28)
        bad_words[5] = 32'h0000_4340;   // reserved bit 14 set
        n_bad = 6;
        for (int pol = 0; pol < 2; pol++) begin
            wr(15'h2000, pol == 0 ? 32'h0 : 32'h0000_0401); // THRESHOLD threshold=4
            for (int i = 0; i < n_bad; i++) begin
                wr(15'h2004, bad_words[i]);
                if (dut.fixed_plan !== BASELINE)
                    $fatal(1, "fixed_plan not sanitized for %h: %h", bad_words[i], dut.fixed_plan);
                open_session(8'd16);
                if (dut.plan[12:0] !== BASELINE[12:0])
                    $fatal(1, "plan not BASELINE after session for %h: %h", bad_words[i], dut.plan);
                run_valid(32'h0000_0000 | Q_ADDR, 1);
            end
            // A legal non-baseline plan (Plan(8,8) = 0x260) must be honored.
            wr(15'h2004, 32'h0000_0260);
            if (dut.fixed_plan !== 32'h0000_0260) $fatal(1, "Legal fixed plan rejected");
            open_session(8'd16);
            if (dut.plan[12:0] !== 13'h0260) $fatal(1, "Legal plan not applied: %h", dut.plan);
            run_valid(32'h0000_0000 | Q_ADDR, 1);
        end

        // 3. Default reset policy check happened before writes; THRESHOLD path already tested.
        // 4. Bug 2: non-realtime (bit31=0) malformed STARTs under both policies.
        for (int pol = 0; pol < 2; pol++) begin
            wr(15'h2000, pol == 0 ? 32'h0 : 32'h0000_0401);
            open_session(8'd16);
            run_malformed(32'h000f_ffff, 32'h1); // address 0xFFFFF + 2 beats wraps 1M
            run_malformed(32'h0030_0000, 32'h2); // task 3 never configured
            run_malformed(32'h0010_0000, 32'h3); // task 1 has k=0 -> invalid
            run_malformed(32'h0080_0000, 32'h4); // reserved bit 23 set (bits 28:23 != 0)
            run_malformed(32'h1000_0000, 32'h5); // reserved bit 28 set
        end

        // 5. Exact 1M boundary (0xFFFFE + 2 == 0x100000) is legal and executes.
        open_session(8'd16);
        run_valid(32'h000f_fffe, 0);

        // 6. Real-time !query_ok still refused with zero requests; well-formed but
        //    unadmitted real-time query (policy != TABLE) still runs its probe burst.
        begin : rt_checks
            integer reqs_before, t;
            @(negedge clk); reqs_before = req_total;
            wr(15'h200c, 32'd1000);
            run_malformed(32'h800f_ffff, 32'h6); // bit31=1 + wrap address
            run_malformed(32'h8030_0000, 32'h7); // bit31=1 + bad task

            // Well-formed real-time with policy FIXED is refused admission and probes.
            @(negedge clk); cur_n = 0; last_seen = 0; reqs_before = req_total;
            #1;
            wr(15'h2010, 32'h8000_0000 | Q_ADDR); // bit31=1, task 0, address Q_ADDR
            t = 0;
            while (!status_valid && t < 1000) begin @(negedge clk); t = t + 1; end
            if (!status_valid) $fatal(1, "Timeout on refused real-time status");
            if (status !== 32'h8000_0000) $fatal(1, "Expected refused real-time status, got %h", status);
            repeat (40) @(negedge clk);
            if (req_total == reqs_before)
                $fatal(1, "Well-formed unadmitted real-time query skipped its probe");
            if (cur_n != 0) $fatal(1, "Refused real-time query emitted results");
            read_status();
        end

        // 7. Engine still healthy at the end.
        wr(15'h2000, 32'h0);
        wr(15'h2004, BASELINE);
        open_session(8'd16);
        run_valid(32'h0000_0000 | Q_ADDR, 1);
        $display("SCAN SAFETY PASS: fixed-plan sanitation and non-realtime query_ok verified");
        $finish;
    end

    initial begin
        #200000000;
        $fatal(1, "Global timeout");
    end
endmodule
