`timescale 1ns/1ps

module tb_plan_cost;
    logic clk = 1;
    always #5 clk <= ~clk;
    // A flattened netlist has one fixed mode and no remaining parameters.
`ifdef GATE_MODE
    localparam integer FIRST = `GATE_MODE, LAST = FIRST;
`else
    localparam integer FIRST = 0, LAST = 3;
`endif
    logic [LAST:FIRST] done;

    for (genvar m = FIRST; m <= LAST; m++) begin : g_mode
        logic rst_n = 0, cfg_valid = 0, cmd_valid = 0, cmd_ready;
        logic cmd_first, use_history, dispatch, prepared_hit, selected_resident;
        logic [7:0] cmd_latency;
        logic mem_req_valid, mem_rsp_valid = 0, out_valid, preloading, mac_fire;
        logic [15:0] mem_req_addr;
        logic [31:0] mem_rsp_data;
        logic signed [31:0] out_sum;

        plan_cost
`ifndef GATE_MODE
            #(.MODE(m))
`endif
        dut (
            .cmd_policy(2'd3), .cfg_overlap(1'b1), .cmd_count(8'd2),
            .cmd_a_base(16'd0), .cmd_b_base(16'd4096), .mem_req_ready(1'b1), .*
        );

        // The same work is issued to all four variants.
        task automatic run(input logic first, history,
                           input logic [7:0] hint, input integer latency,
                           input logic path, hit);
            integer due, beats, cycle, results, bursts, macs;
            @(negedge clk);
            rst_n = 1;
            cfg_valid = 1;
            cmd_first = first;
            use_history = history;
            cmd_latency = hint;
            @(posedge clk);
            if (cmd_ready !== 1 || dispatch !== 0) $fatal(1, "MODE %0d CONFIG", m);
            @(negedge clk);
            cfg_valid = 0;
            cmd_valid = 1;
            @(posedge clk);
            if (dispatch !== 1 || selected_resident !== path || prepared_hit !== hit)
                $fatal(1, "MODE %0d: path=%b hit=%b", m, selected_resident, prepared_hit);
            due = 0;
            beats = 0;
            cycle = 0;
            results = 0;
            bursts = 0;
            macs = 0;
            while (results < 2) begin
                @(negedge clk);
                cmd_valid = 0;
                cycle++;
                if (cycle > 500) $fatal(1, "MODE %0d timeout", m);
                mem_rsp_valid = beats > 0 && cycle >= due;
                @(posedge clk);
                if (mem_req_valid) begin
                    if (beats != 0) $fatal(1, "Overlapping bursts");
                    // A=2, B[0]=-1, B[1]=3 in every lane.
                    mem_rsp_data = mem_req_addr < 64 ? 32'h02020202 :
                                   mem_req_addr < 4160 ? 32'hffffffff : 32'h03030303;
                    due = cycle + latency;
                    beats = 4;
                    bursts++;
                end
                if (mem_rsp_valid) beats--;
                if (mac_fire) macs++;
                if (preloading && !path) $fatal(1, "Unexpected preload");
                #1;
                if (out_valid) begin
                    if (out_sum !== (results == 0 ? -128 : 384))
                        $fatal(1, "MODE %0d: dot %0d returned %0d", m, results, out_sum);
                    results++;
                end
            end
            if (macs != 128 || bursts != (path ? 12 : 16))
                $fatal(1, "MODE %0d: MAC or traffic count", m);
        endtask

        initial begin
            done[m] = 0;
            repeat (2) @(posedge clk);
            run(0, 1,  4,  4, m != 1, m == 1); // Cold history falls back.
            run(0, 1, 12, 12, m < 2, m != 0); // Previous delay was 4.
            repeat (3) @(posedge clk);
            run(0, 1,  4,  4, m != 1, m != 0); // Retained delay was 12.
            run(0, 0, 12,  4,      1, m != 0); // Override with external hint.
            run(1, 0, 12,  4, m != 0, m != 0); // First-result threshold.
            done[m] = 1;
        end
    end

    initial begin
        wait (&done);
        $display("PASS: modes %0d..%0d, 5 jobs and 10 dots per mode", FIRST, LAST);
        $finish;
    end
endmodule
