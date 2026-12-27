`timescale 1ns/1ps

// Drives scan_soc with a script and logs raw timestamps and results. All
// checking against the Python reference happens in bench/retrieval.py.
// Script line: word latency interval idle has_deadline deadline
// With DRAM_MODEL, Ramulator replaces the fixed-latency memory and the latency
// column holds the load of other masters in percent of peak bandwidth.
`ifdef DRAM_MODEL
import "DPI-C" function void dram_open(input string path, input int clock_ratio, input int seed);
import "DPI-C" function void dram_load(input int percent);
import "DPI-C" function void dram_request(input int address, input int length);
import "DPI-C" function int dram_tick();
import "DPI-C" function void dram_close(input string path);
`endif

module tb_scan_soc #(parameter int MEMORY_BEATS = 131072);
    logic clk = 1'b0, rst_n = 1'b0;
    always #5 clk = !clk;

    logic host_valid = 1'b0, host_ready;
    logic [31:0] host_data = '0;
    logic mem_req_valid, mem_req_ready, mem_rsp_valid = 1'b0;
    logic [19:0] mem_req_addr;
    logic [4:0] mem_req_len;
    logic [511:0] mem_rsp_data = '0;
    logic result_valid, result_ready, result_last;
    logic [19:0] result_id;
    logic [31:0] result_score, done_status;
    logic done, session_fire, start_fire, engine_idle, trap, fault;
    scan_soc dut (.*);

    logic [511:0] memory [0:MEMORY_BEATS-1];
    logic [31:0] boot [0:4095];
    integer cycle = 0, gap = 2;
    string dir;
    integer popped = 0;
    integer script, events, results, boot_words, scanned;
    logic stall = 1'b0;

    // Pipelined in-order memory. Latency and spacing are sampled per request.
    integer latency = 24, interval = 1;
    integer q_first [0:63], q_interval [0:63], q_len [0:63];
    logic [19:0] q_addr [0:63];
    integer q_wr = 0, q_rd = 0, sent = 0, bus_free = 0, due = 0;
    integer beats = 0, bursts = 0;
    logic ready_now = 1'b1, take_now = 1'b1;
    assign mem_req_ready = ready_now;
    assign result_ready  = take_now;
    always @(posedge clk) begin
        cycle <= cycle + 1;
        ready_now <= !stall || $urandom_range(3) != 0;
        take_now  <= !stall || $urandom_range(3) != 0;
        if (mem_req_valid && mem_req_ready) begin
            q_first[q_wr % 64] = cycle + latency + (stall ? $urandom_range(40) : 0);
            q_interval[q_wr % 64] = interval;
            q_len[q_wr % 64] = int'(mem_req_len);
            q_addr[q_wr % 64] = mem_req_addr;
            q_wr = q_wr + 1;
            bursts = bursts + 1;
            if (q_wr - q_rd > 60 || mem_req_len == 0 || mem_req_len > 16)
                $fatal(1, "Bad request at cycle %0d", cycle);
        end
        mem_rsp_valid <= 1'b0;
`ifdef DRAM_MODEL
        // The bridge keeps request order, so the queue above only checks limits.
        if (mem_req_valid && mem_req_ready) begin
            dram_request(int'(mem_req_addr), int'(mem_req_len));
            q_rd = q_wr;
        end
        arrival = dram_tick();
        if (arrival >= 0) begin
            mem_rsp_valid <= 1'b1;
            mem_rsp_data <= memory[arrival];
            beats = beats + 1;
        end
`else
        if (q_rd != q_wr) begin
            if (sent == 0)
                due = q_first[q_rd % 64] > bus_free + gap ? q_first[q_rd % 64] : bus_free + gap;
            if (cycle + 1 >= due) begin
                mem_rsp_valid <= 1'b1;
                mem_rsp_data <= memory[int'(q_addr[q_rd % 64]) + sent];
                beats = beats + 1;
                sent = sent + 1;
                due = cycle + 1 + q_interval[q_rd % 64];
                if (sent == q_len[q_rd % 64]) begin
                    bus_free = due;
                    sent = 0;
                    q_rd = q_rd + 1;
                end
            end
        end
`endif
    end
`ifdef DRAM_MODEL
    integer arrival, ratio = 2, seed = 1;
    string dram;
    initial begin
        if (!$value$plusargs("dram=%s", dram)) $fatal(1, "Missing +dram=CONFIG");
        void'($value$plusargs("ratio=%d", ratio));
        void'($value$plusargs("seed=%d", seed));
        dram_open(dram, ratio, seed);
    end
`endif

    // The driver below wakes on clock edges, where simulators may order it before
    // or after combinational updates. It therefore only reads midcycle samples.
    logic s_ready, s_session, s_done;
    logic [31:0] s_status;
    integer s_cycle = 0, s_beats = 0, s_bursts = 0;
    always @(negedge clk) begin
        s_ready = host_ready; s_session = session_fire; s_done = done;
        s_status = done_status; s_cycle = cycle; s_beats = beats; s_bursts = bursts;
    end

    // Host words appear 1 ns after a clock edge and stay until accepted.
    task automatic send(input logic [31:0] value);
        host_valid = 1'b1;
        host_data = value;
        @(posedge clk);
        while (!s_ready) @(posedge clk);
        popped = s_cycle;
        #1 host_valid = 1'b0;
    endtask

    integer fire_cycle = 0, last_cycle = 0;
    always @(posedge clk) begin
        if (rst_n && (trap !== 1'b0 || fault !== 1'b0)) $fatal(1, "CPU fault at %0d", cycle);
        if (session_fire || start_fire) fire_cycle <= cycle;
        if (result_valid && result_ready)
            $fdisplay(results, "%0d,%0d", result_id, $signed(result_score));
        if (result_last && result_ready) begin
            last_cycle <= cycle;
            $fdisplay(results, "-1,0");
        end
    end

    logic [31:0] word, deadline;
    task automatic next_command();
        scanned = $fscanf(script, "%h %d %d %d %d %h", word, next_latency, next_interval,
                          idle, has_deadline, deadline);
    endtask
    integer next_latency, next_interval, idle, has_deadline, bell, first_pop, entry = 0, base_beats, base_bursts;
    initial begin
        if (!$value$plusargs("dir=%s", dir)) dir = "build/scan";
        void'($value$plusargs("gap=%d", gap));
        stall = $test$plusargs("stall");
        $readmemh({dir, "/memory.hex"}, memory);
        $readmemh({dir, "/boot.hex"}, boot);
        script  = $fopen({dir, "/script.txt"}, "r");
        events  = $fopen({dir, "/events.csv"}, "w");
        results = $fopen({dir, "/results.csv"}, "w");
        if (script == 0 || events == 0 || results == 0) $fatal(1, "Missing files in %s", dir);
        $fdisplay(events, "kind,bell,pop,fire,last,done,status,beats,bursts,level,bound,total_beats,late");
        if ($test$plusargs("dump")) begin
            $dumpfile({dir, "/engine.vcd"});
            $dumpvars(0, dut.engine);
        end
        repeat (4) @(posedge clk);
        #1 rst_n = 1'b1;
        boot_words = 0;
        while (boot[boot_words] != 0) begin
            send(boot[boot_words]);
            send(boot[boot_words + 1]);
            boot_words = boot_words + 2;
        end
        send(32'd0);
        next_command();
        while (scanned == 6) begin
            repeat (idle) @(posedge clk);
            #1;
`ifdef DRAM_MODEL
            dram_load(next_latency);
`endif
            latency = next_latency;
            interval = next_interval;
            base_beats = s_beats;
            base_bursts = s_bursts;
            bell = s_cycle + 1;
            send(word);
            first_pop = popped;
            if (has_deadline != 0) send(deadline);
            if (word[30]) begin
                while (!s_session) @(posedge clk);
                @(posedge clk);
                $fdisplay(events, "s,%0d,%0d,%0d,0,0,0,0,0,0,0,%0d,0", bell, first_pop, fire_cycle, s_beats);
            end else begin
                while (!s_done) @(posedge clk);
                if (s_status[31]) last_cycle = fire_cycle;
                $fdisplay(events, "q,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d",
                          bell, first_pop, fire_cycle, last_cycle, s_cycle, s_status,
                          s_beats - base_beats, s_bursts - base_bursts,
                          dut.engine.plan_class, dut.engine.plan[31:16], s_beats,
                          dut.engine.max_late);
            end
            entry = entry + 1;
            next_command();
        end
        $fclose(events);
        $fclose(results);
`ifdef DRAM_MODEL
        dram_close({dir, "/dram.yaml"});
`endif
        $display("DONE: %0d commands in %0d cycles", entry, cycle);
        $finish;
    end
    initial begin
        #400000000000;
        $fatal(1, "Timeout");
    end
endmodule
