`timescale 1ns/1ps

module tb_dot64_mem;
    logic clk = 1;
    logic rst_n, cmd_valid, cmd_ready, cmd_resident;
    logic [7:0] cmd_count;
    logic [15:0] cmd_a_base, cmd_b_base;
    logic mem_req_valid, mem_req_ready, mem_rsp_valid;
    logic [15:0] mem_req_addr;
    logic [31:0] mem_rsp_data;
    logic out_valid, mac_fire, preloading;
    logic signed [31:0] out_sum;
    dot64_mem dut (.*);
    always #5 clk <= ~clk;

    localparam integer B_BASE = 4096;
    logic [31:0] memory [0:2047];
    integer expected [0:63];
    integer csv, batches = 0, dots = 0;

    function automatic logic [7:0] byte_at(input integer addr);
        byte_at = memory[addr/4][8*(addr%4) +: 8];
    endfunction

    task automatic load_memory;
        integer fd, count, j, i, base, value;
        fd = $fopen("build/memory.txt", "r");
        if (fd == 0) $fatal(1, "Cannot open build/memory.txt");
        if ($fscanf(fd, "%d", count) != 1 || count !== 64)
            $fatal(1, "Expected 64 B vectors");
        // j = -1 is A. Pack lane 0 into the low byte of each response.
        for (j = -1; j < count; j = j + 1) begin
            base = (j < 0) ? 0 : B_BASE + 64*j;
            if (j >= 0) begin
                if ($fscanf(fd, "%d", value) != 1 || $isunknown(value))
                    $fatal(1, "Invalid reference for dot %0d", j);
                expected[j] = value;
            end
            for (i = 0; i < 64; i = i + 1) begin
                if ($fscanf(fd, "%d", value) != 1 || $isunknown(value)
                    || value < -128 || value > 127)
                    $fatal(1, "Invalid INT8 at byte %0d", base+i);
                memory[(base+i)/4][8*(i%4) +: 8] = value[7:0];
            end
        end
        $fclose(fd);
    endtask

    task automatic reset_dut;
        @(negedge clk);
        rst_n = 0;
        cmd_valid = 0;
        mem_req_ready = 0;
        mem_rsp_valid = 0;
        @(posedge clk);
        #1;
        if (out_valid !== 0 || out_sum !== 0 || mem_req_valid !== 0 || mac_fire !== 0)
            $fatal(1, "Reset failed to abort the batch");
    endtask

    // One cold command. The untimed stress runs abort a pending burst or
    // swap A and B[0] to check that each command latches fresh base addresses.
    task automatic run_batch(input logic resident, input integer uses, latency,
                             input logic stress, abort_batch);
        integer a_base, b_base, cycles, first_cycles, preload_cycles, macs, results;
        integer requests, bytes_read, addr, word_index, due, beats_left;
        logic stalled, last_mac;
        a_base = (stress && !abort_batch) ? B_BASE : 0;
        b_base = B_BASE - a_base;
        cycles = 0;
        first_cycles = 0;
        preload_cycles = 0;
        macs = 0;
        results = 0;
        requests = 0;
        bytes_read = 0;
        beats_left = 0;
        due = 0;
        word_index = 0;
        stalled = 0;

        // Interrupt after one beat of a burst while a dot is already in flight.
        while (results < uses && !(abort_batch && macs > 0 && beats_left == 3)) begin
            @(negedge clk);
            cycles = cycles + 1;
            if (cycles > 1024*uses)
                $fatal(1, "Timeout: resident=%b N=%0d L=%0d", resident, uses, latency);
            rst_n = 1;
            cmd_valid = cycles == 1;
            cmd_count = cmd_valid ? uses[7:0] : 0;
            cmd_resident = cmd_valid ? resident : !resident;
            cmd_a_base = cmd_valid ? a_base[15:0] : '1;
            cmd_b_base = cmd_valid ? b_base[15:0] : '1;

            // Single outstanding burst. Stress adds request backpressure and
            // one idle cycle between response words, with no response retry.
            mem_req_ready = beats_left == 0 && (!stress || stalled);
            mem_rsp_valid = beats_left != 0 && cycles == due;
            mem_rsp_data = mem_rsp_valid ? memory[word_index] : 'x;
            @(posedge clk);
            if (cmd_ready !== cmd_valid || $isunknown(mem_req_valid)
                || $isunknown(mac_fire) || (stalled && !mem_req_valid))
                $fatal(1, "Handshake error at cycle %0d", cycles);
            if (preloading !== (resident && cycles > 1 && bytes_read < 64))
                $fatal(1, "Wrong preload interval at cycle %0d", cycles);
            if (preloading) preload_cycles = preload_cycles + 1;

            stalled = mem_req_valid && !mem_req_ready;
            if (mem_req_valid) begin
                if (resident)
                    addr = requests < 4 ? a_base + 16*requests : b_base + 16*(requests-4);
                else
                    addr = requests%2 == 0 ? a_base + 16*((requests/2)%4) : b_base + 16*(requests/2);
                if ({16'b0,mem_req_addr} !== addr)
                    $fatal(1, "Request %0d: address %h expected %h", requests, mem_req_addr, addr);
                if (mem_req_ready) begin
                    requests = requests + 1;
                    word_index = addr / 4;
                    due = cycles + latency;
                    beats_left = 4;
                end
            end
            if (mem_rsp_valid) begin
                word_index = word_index + 1;
                bytes_read = bytes_read + 4;
                beats_left = beats_left - 1;
                due = cycles + (stress ? 2 : 1);
            end

            last_mac = mac_fire && macs%64 == 63;
            if (mac_fire) begin
                // A common byte permutation in both operands preserves the dot.
                // Check the order at the MAC input as well as the final sum.
                if (dut.mac.in_a !== byte_at(a_base + macs%64)
                    || dut.mac.in_b !== byte_at(b_base + macs))
                    $fatal(1, "Wrong operand at MAC %0d, resident=%b", macs, resident);
                macs = macs + 1;
            end
            #1;
            if (out_valid !== last_mac)
                $fatal(1, "Wrong out_valid at cycle %0d, MAC count %0d", cycles, macs);
            if (out_valid) begin
                if (out_sum !== expected[results])
                    $fatal(1, "resident=%b dot %0d: got %0d expected %0d",
                           resident, results, out_sum, expected[results]);
                if (results == 0) first_cycles = cycles;
                results = results + 1;
            end
            if (cmd_ready !== (results == uses))
                $fatal(1, "Wrong cmd_ready after cycle %0d", cycles);
        end
        if (abort_batch) begin
            if (results != 0) $fatal(1, "Missed reset injection");
            reset_dut();
        end else if (beats_left != 0 || stalled || requests*16 != bytes_read
                     || bytes_read != (resident ? 64*(uses+1) : 128*uses) || macs != 64*uses)
            $fatal(1, "Unexpected completion: %0d bytes, %0d MACs", bytes_read, macs);
        if (!stress) begin
            $fdisplay(csv, "%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d",
                      latency, uses, resident, cycles, first_cycles, preload_cycles,
                      bytes_read, macs, cycles - macs - 1);
            batches = batches + 1;
            dots = dots + results;
        end
    endtask

    initial begin
        load_memory();
        reset_dut();
        @(negedge clk);
        rst_n = 1;
        cmd_valid = 1;
        cmd_count = 0;
        cmd_resident = 1;
        @(posedge clk);
        #1;
        if (cmd_ready !== 1 || mem_req_valid !== 0 || out_valid !== 0)
            $fatal(1, "Empty batch must leave the controller idle");

        run_batch(0, 1, 1, 1, 1);
        run_batch(0, 1, 1, 1, 0);
        run_batch(1, 1, 1, 1, 1);
        run_batch(1, 1, 1, 1, 0);
        $display("PASS: both paths under reset, request stalls, response gaps and swapped bases");

        csv = $fopen("build/measurements.csv", "w");
        if (csv == 0) $fatal(1, "Cannot write build/measurements.csv");
        $fdisplay(csv, "latency,uses,resident,cycles,first_cycles,preload_cycles,read_bytes,mac_cycles,wait_cycles");
        for (integer l = 4; l <= 12; l = l + 4) begin
            for (integer n = 1; n <= 64; n = n < 16 ? n + 1 : n*2) begin
                run_batch(0, n, l, 0, 0);
                run_batch(1, n, l, 0, 0);
            end
        end
        $fclose(csv);
        $display("PASS: %0d measured batches, %0d dots matched Python", batches, dots);
        $finish;
    end
endmodule
