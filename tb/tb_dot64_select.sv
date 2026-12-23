`timescale 1ns/1ps

module tb_dot64_select;
    logic clk = 1;
    logic rst_n, cmd_valid, cmd_ready, cmd_first;
    logic cfg_valid = 0, cfg_overlap = 0, prepared_hit;
    logic [1:0] cmd_policy;
    logic [7:0] cmd_count, cmd_latency;
    logic [15:0] cmd_a_base, cmd_b_base;
    logic dispatch, selected_resident, mem_req_valid, mem_req_ready, mem_rsp_valid;
    logic [15:0] mem_req_addr;
    logic [31:0] mem_rsp_data;
    logic out_valid, mac_fire, preloading;
    logic signed [31:0] out_sum;
    dot64_select dut (.*);
    always #5 clk <= ~clk;

    localparam integer B_BASE = 4096;
    logic [31:0] memory [0:2047];
    integer expected [0:63];
    integer fd, csv, cases, case_id, uses, latency, dots = 0;

    task automatic load_case;
        integer j, i, base, value;
        if ($fscanf(fd, "%d %d", uses, latency) != 2 || $isunknown(uses)
            || $isunknown(latency) || uses < 1 || uses > 64 || latency < 1 || latency > 255)
            $fatal(1, "Invalid case %0d", case_id);
        // A comes first, followed by (Python result, B) for each dot.
        for (j = -1; j < uses; j = j + 1) begin
            base = j < 0 ? 0 : B_BASE + 64*j;
            if (j >= 0) begin
                if ($fscanf(fd, "%d", value) != 1 || $isunknown(value))
                    $fatal(1, "Missing reference for case %0d dot %0d", case_id, j);
                expected[j] = value;
            end
            for (i = 0; i < 64; i = i + 1) begin
                if ($fscanf(fd, "%d", value) != 1 || $isunknown(value)
                    || value < -128 || value > 127)
                    $fatal(1, "Invalid INT8 at case %0d address %0d", case_id, base+i);
                memory[(base+i)/4][8*(i%4) +: 8] = value[7:0];
            end
        end
    endtask

    // Probe unmeasured control cases without allowing any data transfer.
    task automatic probe(input logic reset_n, input logic [1:0] policy,
                         input logic [7:0] n, hint, input logic should_dispatch);
        @(negedge clk);
        rst_n = reset_n;
        cmd_valid = reset_n;
        cmd_first = 0;
        cmd_policy = policy;
        cmd_count = n;
        cmd_latency = hint;
        cmd_a_base = 0;
        cmd_b_base = B_BASE[15:0];
        mem_req_ready = 0;
        mem_rsp_valid = 0;
        @(posedge clk);
        if (cmd_ready !== reset_n || dispatch !== should_dispatch || mem_req_valid !== 0)
            $fatal(1, "Unexpected command state: rst_n=%b policy=%d N=%d", reset_n, policy, n);
        // Only reset checks need post-edge values. Otherwise the caller
        // samples the selected path on the dispatch edge itself.
        if (!reset_n) begin
            #1;
            if (out_valid !== 0 || out_sum !== 0) $fatal(1, "Reset left a stale result");
        end else if (out_valid !== 0) $fatal(1, "Unexpected result during control checks");
    endtask

    task automatic configure(input logic overlap, input logic [7:0] n, hint);
        @(negedge clk);
        rst_n = 1;
        cfg_valid = 1;
        cfg_overlap = overlap;
        cmd_valid = 0;
        cmd_policy = 3;
        cmd_count = n;
        cmd_latency = hint;
        @(posedge clk);
        if (cmd_ready !== 1 || dispatch !== 0 || prepared_hit !== 0 || mem_req_valid !== 0)
            $fatal(1, "CONFIG started execution");
        #1;
        cfg_valid = 0;
        cfg_overlap = 0;
        cmd_count = 0;
        cmd_latency = 0;
    endtask

    task automatic check_controls;
        logic rule_path, early_path;
        probe(0, 0, 0, 0, 0);
        probe(1, 3, 1, 4, 0);  // Start lookup, then cancel before dispatch.
        probe(0, 0, 0, 0, 0);
        configure(1, 1, 4);
        configure(1, 64, 12);  // Replace the plan, then delay START.
        repeat (3) @(posedge clk);
        probe(1, 3, 64, 12, 1);
        if (prepared_hit !== 1) $fatal(1, "Missing prepared plan");
        early_path = selected_resident;
        probe(0, 0, 0, 0, 0);
        configure(1, 64, 12);
        configure(0, 64, 12);  // Disabling overlap invalidates the same key.
        probe(1, 3, 64, 12, 0);
        @(negedge clk);
        cmd_valid = 0;
        @(posedge clk);
        if (dispatch !== 1 || prepared_hit !== 0 || $isunknown(early_path)
            || selected_resident !== early_path)
            $fatal(1, "Early and serial lookups disagree");
        probe(0, 0, 0, 0, 0);
        configure(1, 64, 12);
        probe(0, 0, 0, 0, 0);
        probe(1, 3, 64, 12, 0);  // Reset discarded the prepared plan.
        probe(0, 0, 0, 0, 0);
        configure(1, 0, 4);
        probe(1, 3, 0, 4, 0);  // Empty command leaves the selector idle.
        for (integer n = 1; n <= 64; n = n*64) begin
            probe(1, 2, n[7:0], 0, 1);
            rule_path = selected_resident;
            probe(0, 0, 0, 0, 0);
            configure(1, n[7:0], 0);
            probe(1, 3, n[7:0], 0, 1);
            if (prepared_hit !== 0 || $isunknown(rule_path) || selected_resident !== rule_path)
                $fatal(1, "Unknown latency did not fall back to the rule");
            probe(0, 0, 0, 0, 0);
        end
    endtask

    task automatic run_batch(input logic first, input logic [1:0] policy);
        integer cycles, select_cycles, first_cycles, results, macs;
        integer requests, addr, word_index, due, beats_left;
        logic resident, last_mac;
        cycles = 0;
        select_cycles = -1;
        first_cycles = 0;
        results = 0;
        macs = 0;
        requests = 0;
        word_index = 0;
        due = 0;
        beats_left = 0;
        resident = 0;
        while (results < uses) begin
            @(negedge clk);
            cycles = cycles + 1;
            if (cycles > (128 + 8*(latency+4))*uses)
                $fatal(1, "Timeout: case %0d policy %0d", case_id, policy);
            // Change all command fields immediately after the accepted edge.
            rst_n = 1;
            cmd_valid = cycles == 1;
            cmd_policy = cmd_valid ? policy : ~policy;
            cmd_first = cmd_valid ? first : !first;
            cmd_count = cmd_valid ? uses[7:0] : 0;
            cmd_latency = cmd_valid ? latency[7:0] : 0;
            cmd_a_base = cmd_valid ? 0 : '1;
            cmd_b_base = cmd_valid ? B_BASE[15:0] : '1;
            mem_req_ready = beats_left == 0;
            mem_rsp_valid = beats_left != 0 && cycles >= due;
            mem_rsp_data = mem_rsp_valid ? memory[word_index] : 'x;
            @(posedge clk);
            if (cmd_ready !== cmd_valid || $isunknown(dispatch) || prepared_hit !== 0
                || dispatch !== (dut.engine.cmd_valid && dut.engine.cmd_ready))
                $fatal(1, "Bad handshake at case %0d cycle %0d", case_id, cycles);
            if (dispatch) begin
                if (select_cycles >= 0 || $isunknown(selected_resident)
                    || dut.engine.cmd_resident !== selected_resident
                    || dut.engine.cmd_count !== uses[7:0] || dut.engine.cmd_a_base !== 0
                    || dut.engine.cmd_b_base !== B_BASE[15:0])
                    $fatal(1, "Repeated or corrupted dispatch at case %0d", case_id);
                resident = selected_resident;
                select_cycles = cycles - 1;
            end

            // Identical single-burst memory for all four policies. The first
            // response lands L edges after acceptance, then one word per edge.
            if ($isunknown(mem_req_valid) || $isunknown(mac_fire)
                || preloading !== (resident && !dispatch && requests*4 - beats_left < 16))
                $fatal(1, "Invalid engine state at cycle %0d", cycles);
            if (mem_req_valid && mem_req_ready) begin
                if (resident)
                    addr = requests < 4 ? 16*requests : B_BASE + 16*(requests-4);
                else
                    addr = requests%2 == 0 ? 16*((requests/2)%4) : B_BASE + 16*(requests/2);
                if (select_cycles < 0 || {16'b0,mem_req_addr} !== addr)
                    $fatal(1, "Invalid request %0d for case %0d", requests, case_id);
                requests = requests + 1;
                word_index = addr / 4;
                due = cycles + latency;
                beats_left = 4;
            end
            if (mem_rsp_valid) begin
                word_index = word_index + 1;
                beats_left = beats_left - 1;
            end

            last_mac = mac_fire && macs%64 == 63;
            if (mac_fire) macs = macs + 1;
            #1;
            if (out_valid !== last_mac)
                $fatal(1, "Bad result timing at case %0d cycle %0d", case_id, cycles);
            if (out_valid) begin
                if (out_sum !== expected[results])
                    $fatal(1, "Case %0d policy %0d dot %0d: got %0d expected %0d",
                           case_id, policy, results, out_sum, expected[results]);
                if (results == 0) first_cycles = cycles;
                results = results + 1;
            end
            if (cmd_ready !== (results == uses)) $fatal(1, "Wrong busy duration");
        end
        if (select_cycles < 0 || beats_left != 0 || requests != (resident ? 4*(uses+1) : 8*uses))
            $fatal(1, "Missing dispatch or wrong burst count for case %0d", case_id);
        dots = dots + results;
        $fdisplay(csv, "%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d",
                  case_id, latency, uses, first, policy, resident, select_cycles, first_cycles, cycles);
    endtask

    initial begin
        check_controls();
        fd = $fopen("build/holdout.txt", "r");
        if (fd == 0) $fatal(1, "Cannot open build/holdout.txt");
        if ($fscanf(fd, "%d", cases) != 1 || $isunknown(cases) || cases < 1)
            $fatal(1, "Invalid case count");
        csv = $fopen("build/selection.csv", "w");
        if (csv == 0) $fatal(1, "Cannot write build/selection.csv");
        $fdisplay(csv, "case_id,latency,uses,first,policy,resident,select_cycles,first_cycles,cycles");
        for (case_id = 0; case_id < cases; case_id = case_id + 1) begin
            load_case();
            for (integer f = 0; f < 2; f = f + 1)
                for (integer p = 0; p < 4; p = p + 1)
                    run_batch(f[0], p[1:0]);
        end
        $fclose(fd);
        $fclose(csv);
        $display("PASS: prelookup, reconfiguration, reset, empty command and fallback");
        $display("PASS: %0d holdout cases, %0d batches, %0d dots matched Python", cases, cases*8, dots);
        $finish;
    end
endmodule
