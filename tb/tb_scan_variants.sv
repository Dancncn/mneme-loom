`timescale 1ns/1ps

// Cycle-exact equivalence between EXEC_ONLY (ENABLE_PROF=0, default) and EXEC_PROF
// (ENABLE_PROF=1) on the same fixed scan_engine, plus liveness checks on the
// read-only feedback counters. Self-contained; runs on plain Icarus.
module tb_scan_variants;
    localparam logic [31:0] BASELINE = 32'h0000_0340;

    logic clk = 1'b0, rst_n = 1'b0;
    always #5 clk = !clk;

    logic cfg_we = 0;
    logic [14:0] cfg_addr = 0;
    logic [31:0] cfg_wdata = 0;
    logic status_read = 0;
    logic result_ready = 1, mem_req_ready = 1;
    logic mem_rsp_valid = 0;
    logic [511:0] mem_rsp_data = 0;

    logic [7:0] prof_addr = 8'd32;
    logic [31:0] clean_prof_rdata, prof_rdata;

    logic cfg_ready_c, status_valid_c, mem_req_valid_c, result_valid_c, result_last_c;
    logic [31:0] status_c, result_score_c;
    logic [19:0] mem_req_addr_c, result_id_c;
    logic [4:0] mem_req_len_c;
    logic session_fire_c, start_fire_c, idle_c;

    logic cfg_ready_p, status_valid_p, mem_req_valid_p, result_valid_p, result_last_p;
    logic [31:0] status_p, result_score_p;
    logic [19:0] mem_req_addr_p, result_id_p;
    logic [4:0] mem_req_len_p;
    logic session_fire_p, start_fire_p, idle_p;

    scan_probe_wrap #(.ENABLE_PROF(0)) u_clean (
        .clk(clk), .rst_n(rst_n),
        .cfg_we(cfg_we), .cfg_addr(cfg_addr), .cfg_wdata(cfg_wdata), .cfg_ready(cfg_ready_c),
        .status_valid(status_valid_c), .status(status_c), .status_read(status_read),
        .mem_req_valid(mem_req_valid_c), .mem_req_ready(mem_req_ready),
        .mem_req_addr(mem_req_addr_c), .mem_req_len(mem_req_len_c),
        .mem_rsp_valid(mem_rsp_valid), .mem_rsp_data(mem_rsp_data),
        .result_valid(result_valid_c), .result_ready(result_ready),
        .result_last(result_last_c), .result_id(result_id_c), .result_score(result_score_c),
        .session_fire(session_fire_c), .start_fire(start_fire_c), .idle(idle_c),
        .prof_addr(prof_addr), .prof_rdata(clean_prof_rdata)
    );

    scan_probe_wrap #(.ENABLE_PROF(1)) u_prof (
        .clk(clk), .rst_n(rst_n),
        .cfg_we(cfg_we), .cfg_addr(cfg_addr), .cfg_wdata(cfg_wdata), .cfg_ready(cfg_ready_p),
        .status_valid(status_valid_p), .status(status_p), .status_read(status_read),
        .mem_req_valid(mem_req_valid_p), .mem_req_ready(mem_req_ready),
        .mem_req_addr(mem_req_addr_p), .mem_req_len(mem_req_len_p),
        .mem_rsp_valid(mem_rsp_valid), .mem_rsp_data(mem_rsp_data),
        .result_valid(result_valid_p), .result_ready(result_ready),
        .result_last(result_last_p), .result_id(result_id_p), .result_score(result_score_p),
        .session_fire(session_fire_p), .start_fire(start_fire_p), .idle(idle_p),
        .prof_addr(prof_addr), .prof_rdata(prof_rdata)
    );

    function automatic logic [511:0] make_beat(input logic [19:0] addr);
        logic [31:0] h;
        for (int b = 0; b < 64; b++) begin
            h = (addr * 32'h9e37 + b * 32'h45d9) ^ (addr >> 2);
            make_beat[b*8 +: 8] = h[15:8] ^ h[7:0];
        end
    endfunction

    // Memory model with LFSR-driven stalls; same bus_free/due rule as tb_scan_soc.
    integer m_lat = 16, m_iv = 1, gap = 2;
    logic stall = 0;
    integer q_first [0:255], q_interval [0:255], q_len [0:255];
    logic [19:0] q_addr [0:255];
    integer q_wr = 0, q_rd = 0, sent = 0, bus_free = 0, due = 0, cycle = 0;
    logic [31:0] lfsr = 32'h12345678;

    always @(posedge clk) begin
        cycle <= cycle + 1;
        lfsr <= {lfsr[30:0], lfsr[31] ^ lfsr[21] ^ lfsr[1] ^ lfsr[0]};
        result_ready <= !stall || lfsr[1:0] != 2'b00;
        mem_req_ready <= !stall || lfsr[3:2] != 2'b00;
        if (rst_n && mem_req_valid_c && mem_req_ready) begin
            q_first[q_wr % 256] = cycle + m_lat + (stall ? int'(lfsr[13:8]) % 40 : 0);
            q_interval[q_wr % 256] = m_iv;
            q_len[q_wr % 256] = int'(mem_req_len_c);
            q_addr[q_wr % 256] = mem_req_addr_c;
            q_wr = q_wr + 1;
        end
        mem_rsp_valid <= 1'b0;
        if (q_rd != q_wr) begin
            if (sent == 0)
                due = q_first[q_rd % 256] > bus_free + gap ? q_first[q_rd % 256] : bus_free + gap;
            if (cycle + 1 >= due) begin
                mem_rsp_valid <= 1'b1;
                mem_rsp_data <= make_beat(q_addr[q_rd % 256] + 20'(sent));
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

    integer mismatches = 0, starts_fired = 0, status_rises = 0;
    logic prev_status_valid = 0;
    always @(posedge clk) if (rst_n) begin
        prev_status_valid <= status_valid_c;
        if (start_fire_c) starts_fired <= starts_fired + 1;
        if (status_valid_c && !prev_status_valid) status_rises <= status_rises + 1;
        if (clean_prof_rdata !== 32'd0) begin
            mismatches <= mismatches + 1;
            $fatal(1, "EXEC_ONLY prof_rdata is nonzero: %h", clean_prof_rdata);
        end
        if (cfg_ready_c !== cfg_ready_p || status_valid_c !== status_valid_p || status_c !== status_p
            || mem_req_valid_c !== mem_req_valid_p || mem_req_addr_c !== mem_req_addr_p
            || mem_req_len_c !== mem_req_len_p || result_valid_c !== result_valid_p
            || result_last_c !== result_last_p || result_id_c !== result_id_p
            || result_score_c !== result_score_p || session_fire_c !== session_fire_p
            || start_fire_c !== start_fire_p || idle_c !== idle_p) begin
            mismatches <= mismatches + 1;
            if (mismatches <= 5)
                $display("MISMATCH cycle %0d: req %b/%b addr %h/%h res %b/%b status %h/%h",
                         cycle, mem_req_valid_c, mem_req_valid_p, mem_req_addr_c, mem_req_addr_p,
                         result_valid_c, result_valid_p, status_c, status_p);
        end
    end

    task automatic wr(input logic [14:0] a, input logic [31:0] d);
        @(negedge clk);
        cfg_we = 1; cfg_addr = a; cfg_wdata = d;
        #1;
        while (!cfg_ready_c) begin @(negedge clk); #1; end
        @(negedge clk);
        cfg_we = 0; cfg_addr = 0; cfg_wdata = 0;
        #1;
    endtask

    logic [31:0] prng = 32'hdeadbeef;
    function automatic logic [31:0] rand_word();
        prng = prng ^ (prng << 13);
        prng = prng ^ (prng >> 17);
        prng = prng ^ (prng << 5);
        return prng;
    endfunction

    logic [31:0] w;
    logic [63:0] entry;
    integer i, j, kind, waited, pol;
    integer bucket_sum;

    initial begin
        // Two collections (task 0 and 1), four lists each, dim=64.
        repeat (6) @(posedge clk);
        @(negedge clk); rst_n = 1;
        repeat (2052) @(negedge clk);

        for (j = 0; j < 2; j++) begin
            wr(15'h3000 + 15'(8*j), 32'h2040_0100 + 32'(j * 16'h1000));
            wr(15'h3004 + 15'(8*j), 32'h0000_4210);
        end
        for (j = 0; j < 8; j++) begin
            entry = (64'(j % 4 * 16) << 36) | (64'd16 << 20) | 64'(16'h1104 + (j % 4)*16 + (j / 4)*4096);
            wr(15'h4000 + 15'(8*j), entry[31:0]);
            wr(15'h4004 + 15'(8*j), entry[63:32]);
        end

        // Exercise FIXED, THRESHOLD and TABLE with random/illegal fixed words and
        // both well-formed and malformed STARTs.
        for (i = 0; i < 800; i++) begin
            kind = int'(rand_word() % 7);
            case (kind)
                0: begin
                    pol = int'(rand_word() % 3);
                    // policy in bits 3:0 (keep bits 3:2 of nibble 0 -> policy = pol)
                    wr(15'h2000, (32'(rand_word() % 40) << 8) | 32'(pol));
                end
                1: begin
                    w = (rand_word() % 2 == 0) ? 32'h0000_0340 | (rand_word() & 32'h3ff)
                                               : 32'h0000_0360 | (rand_word() & 32'h3ff);
                    wr(15'h2004, w);
                end
                2: begin
                    m_lat = 12 + int'(rand_word() % 60);
                    m_iv = 1 + int'(rand_word() % 4);
                    wr(15'h2008, (32'(rand_word() % 4) << 8) | 32'(rand_word() % 255));
                end
                3, 4, 5: begin
                    m_lat = 12 + int'(rand_word() % 60);
                    m_iv = 1 + int'(rand_word() % 4);
                    if (kind == 3) begin
                        w = (32'(rand_word() % 2) << 20) | 32'(rand_word() % 16'h8000);
                    end else if (kind == 4) begin
                        w = (32'(rand_word() % 2) << 20) | 32'h000f_fff0 | 32'(rand_word() % 16);
                    end else begin
                        // Mix invalid task (5) and reserved bit 23.
                        w = (rand_word() % 2 == 0) ? 32'h0050_0000 : 32'h0080_0000;
                    end
                    if (rand_word() % 4 == 0) begin
                        w = w | 32'h8000_0000;
                        wr(15'h200c, 32'(rand_word() % 5000));
                    end
                    wr(15'h2010, w);
                    waited = 0;
                    while (!status_valid_c && waited < 100000) begin
                        @(negedge clk); waited = waited + 1;
                    end
                    if (!status_valid_c) $fatal(1, "Query status timeout at cmd %0d word %h", i, w);
                    @(negedge clk); status_read = 1;
                    @(negedge clk); status_read = 0;
                end
                default: begin
                    stall = !stall;
                    repeat (int'(rand_word() % 200)) @(negedge clk);
                end
            endcase
        end

        stall = 0;
        repeat (2000) @(negedge clk);
        prof_addr = 8'd32; #1;
        if (prof_rdata !== 32'h5052_4f46) $fatal(1, "Missing PROF magic: %h", prof_rdata);
        prof_addr = 8'd33; #1;
        if (prof_rdata !== 32'(starts_fired) || prof_rdata == 0)
            $fatal(1, "start_cnt %0d != start_fire count %0d", prof_rdata, starts_fired);
        prof_addr = 8'd38; #1; bucket_sum = int'(prof_rdata);
        prof_addr = 8'd39; #1; bucket_sum += int'(prof_rdata);
        prof_addr = 8'd40; #1; bucket_sum += int'(prof_rdata);
        prof_addr = 8'd41; #1; bucket_sum += int'(prof_rdata);
        if (bucket_sum != status_rises || bucket_sum == 0)
            $fatal(1, "Latency buckets sum %0d != status completions %0d", bucket_sum, status_rises);

        if (mismatches != 0) $fatal(1, "Variant mismatches: %0d", mismatches);
        $display("VARIANT EQUIV PASS: cycles=%0d starts=%0d status_rises=%0d mismatches=0",
                 cycle, starts_fired, status_rises);
        $finish;
    end

    initial begin
        #2000000000;
        $fatal(1, "Global timeout");
    end
endmodule
