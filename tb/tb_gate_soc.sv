`timescale 1ns/1ps

// The same port-only test runs against RTL and the flattened gate netlist.
module tb_gate_soc;
    logic clk = 1, rst_n, mem_req_ready, mem_req_valid, mem_rsp_valid;
    logic [15:0] mem_req_addr;
    logic [31:0] mem_rsp_data, job_config, job_bases;
    logic cfg_fire, start_fire, dispatch, selected_resident, prepared_hit;
    logic trap, fault, out_valid, result_read, publish, done;
    logic signed [31:0] out_sum, publish_data;
`ifdef ROUTED
    supply0 VSS;
    supply1 VDD;
`endif
    loom_soc dut (.*);
    always #5 clk <= ~clk;

    // A and B0 repeat [-3, -128, 127, 1]. B1 repeats [-128, 127, -128, -128]
    // except for a zero final word. The two dots are 16*32523 and 15*(-32256).
    function automatic integer expected(input integer index);
        expected = index == 0 ? 520368 : -483840;
    endfunction

    task automatic run(input logic [1:0] policy, input logic first, overlap,
                       input logic [7:0] latency, input logic resident);
        integer cycle, cfg, start, issued, produced, reads, stores;
        integer bursts, addr, due, beats;
        logic finished;
        @(negedge clk);
        rst_n = 0;
        mem_req_ready = 0;
        mem_rsp_valid = 0;
        job_bases = 32'h1000_0000;
        job_config = {12'b0, overlap, first, policy, latency, 8'd2};
        repeat (4) @(posedge clk);
        cycle = 0; cfg = 0; start = 0; issued = 0;
        produced = 0; reads = 0; stores = 0;
        bursts = 0; addr = 0; due = 0; beats = 0; finished = 0;
        while (!finished) begin
            @(negedge clk);
            rst_n = 1;
            cycle = cycle + 1;
            if (cycle > 512) $fatal(1, "Timeout on config %h", job_config);
            mem_req_ready = beats == 0;
            mem_rsp_valid = beats != 0 && cycle >= due;
            mem_rsp_data = addr < 'h1040 ? 32'h017f80fd :
                           addr < 'h107c ? 32'h80807f80 : 0;
            @(posedge clk);
            if ((^{cfg_fire, start_fire, dispatch, mem_req_valid, result_read, publish, done}) === 1'bx)
                $fatal(1, "Unknown control at cycle %0d", cycle);
            if (cfg_fire) begin
                if (cfg != 0) $fatal(1, "Repeated CONFIG");
                cfg = cycle;
            end
            if (start_fire) begin
                if (cfg == 0 || cfg >= cycle || start != 0) $fatal(1, "Bad START");
                start = cycle;
            end
            if (dispatch) begin
                if (issued != 0 || start == 0 || cycle != start + (policy == 3 && !overlap ? 1 : 0)
                    || selected_resident !== resident || prepared_hit !== overlap)
                    $fatal(1, "Bad dispatch for config %h", job_config);
                issued = cycle;
                $display("config=%h cfg=%0d start=%0d dispatch=%0d resident=%b",
                         job_config, cfg, start, issued, selected_resident);
            end
            if (mem_req_valid && mem_req_ready) begin
                if (resident)
                    addr = bursts < 4 ? 16*bursts : 4096 + 16*(bursts-4);
                else
                    addr = bursts%2 == 0 ? 16*((bursts/2)%4) : 4096 + 16*(bursts/2);
                if (issued == 0 || {16'd0,mem_req_addr} !== addr)
                    $fatal(1, "Bad request %0d at cycle %0d", bursts, cycle);
                bursts = bursts + 1;
                due = cycle + int'(latency);
                beats = 4;
            end
            if (mem_rsp_valid) begin
                beats = beats - 1;
                addr = addr + 4;
            end
            if (result_read) begin
                if (reads >= produced) $fatal(1, "Unexpected RESULT");
                reads = reads + 1;
                $display("read=%0d", cycle);
            end
            if (publish) begin
                if (stores >= reads || publish_data !== expected(stores)) $fatal(1, "Bad PUBLISH");
                stores = stores + 1;
                $display("publish=%0d sum=%0d", cycle, publish_data);
            end
            finished = done;
            #1;
            if (trap !== 0 || fault !== 0 || $isunknown(out_valid))
                $fatal(1, "CPU or bus failure at cycle %0d", cycle);
            if (out_valid) begin
                if (produced >= 2 || out_sum !== expected(produced)) $fatal(1, "Bad dot");
                produced = produced + 1;
                $display("hardware=%0d sum=%0d", cycle, out_sum);
            end
        end
        if (stores != 2 || beats != 0 || bursts != (resident ? 12 : 16))
            $fatal(1, "Incomplete batch");
        $display("done=%0d bursts=%0d", cycle, bursts);
    endtask

    initial begin
        // policy, first-result priority, early lookup, latency, expected path
        run(0, 0, 0, 4, 0);
        run(1, 0, 0, 4, 1);
        run(2, 0, 0, 4, 1);
        run(3, 0, 0, 4, 0);
        run(3, 0, 1, 4, 0);
        run(3, 0, 1, 8, 1);
        run(3, 1, 1, 8, 0);
        $display("PASS: 7 CPU jobs, 14 signed dots read and published");
        $finish(0);
    end
endmodule
