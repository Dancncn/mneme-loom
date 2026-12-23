`timescale 1ns/1ps

module tb_loom_soc;
    logic clk = 1;
    logic rst_n, mem_req_ready, mem_req_valid, mem_rsp_valid;
    logic [15:0] mem_req_addr;
    logic [31:0] mem_rsp_data, job_config, job_bases;
    logic cfg_fire, start_fire, dispatch, selected_resident, prepared_hit;
    logic trap, fault, out_valid, result_read, publish, done;
    logic signed [31:0] out_sum, publish_data;
    loom_soc dut (.*);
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

    // Each stage consumes results in order, never ahead of its producer.
    task automatic check_result(input string stage, input logic signed [31:0] data,
                                input integer cycle, available,
                                inout integer count, first_tick, last_tick);
        if (count >= available || data !== expected[count])
            $fatal(1, "Case %0d %s dot %0d: got %0d expected %0d, available %0d",
                   case_id, stage, count, data, expected[count], available);
        if (count == 0) first_tick = cycle;
        last_tick = cycle;
        count = count + 1;
    endtask

    task automatic run_job(input logic first, input integer variant);
        integer cycle, cfg_cycle, start_cycle, dispatch_cycle;
        integer produced, reads, published, first_hw, last_hw;
        integer first_read, last_read, first_publish, last_publish;
        integer word_index, due, beats_left, read_bytes;
        logic finished, resident, prepared;
        @(negedge clk);
        rst_n = 0;
        mem_req_ready = 0;
        mem_rsp_valid = 0;
        job_config = {12'b0, variant == 4, first, variant == 4 ? 2'd3 : variant[1:0],
                      latency[7:0], uses[7:0]};
        job_bases = {B_BASE[15:0], 16'b0};
        repeat (4) @(posedge clk);
        cycle = 0;
        cfg_cycle = 0;
        start_cycle = 0;
        dispatch_cycle = 0;
        produced = 0;
        reads = 0;
        published = 0;
        word_index = 0;
        due = 0;
        beats_left = 0;
        read_bytes = 0;
        finished = 0;
        resident = 0;
        prepared = 0;
        while (!finished) begin
            @(negedge clk);
            rst_n = 1;
            cycle = cycle + 1;
            if (cycle > 512 + (256 + 8*(latency+4))*uses)
                $fatal(1, "Timeout: case %0d variant %0d, %0d results published",
                       case_id, variant, published);
            // One burst in flight. Four words return starting L edges after request.
            mem_req_ready = beats_left == 0;
            mem_rsp_valid = beats_left != 0 && cycle >= due;
            mem_rsp_data = mem_rsp_valid ? memory[word_index] : 'x;
            @(posedge clk);
            if ((^{cfg_fire, start_fire, dispatch, result_read, publish, done, mem_req_valid}) === 1'bx)
                $fatal(1, "Unknown control at case %0d cycle %0d", case_id, cycle);
            if (cfg_fire) begin
                if (cfg_cycle != 0 || dut.accel.bus_wdata !== job_config)
                    $fatal(1, "Incorrect or repeated CONFIG");
                cfg_cycle = cycle;
            end
            if (start_fire) begin
                if (cfg_cycle == 0 || start_cycle != 0 || dut.accel.bus_wdata !== job_bases)
                    $fatal(1, "Incorrect or out-of-order START");
                start_cycle = cycle;
            end
            if (dispatch) begin
                if (uses == 0 || start_cycle == 0 || dispatch_cycle != 0
                    || $isunknown(selected_resident) || $isunknown(prepared_hit))
                    $fatal(1, "Unexpected dispatch at case %0d cycle %0d", case_id, cycle);
                dispatch_cycle = cycle;
                resident = selected_resident;
                prepared = prepared_hit;
            end
            if (mem_req_valid && mem_req_ready) begin
                if (dispatch_cycle == 0 || $isunknown(mem_req_addr) || mem_req_addr[3:0] != 0
                    || (mem_req_addr >= 64 && mem_req_addr < B_BASE[15:0])
                    || int'(mem_req_addr) >= B_BASE + 64*uses)
                    $fatal(1, "Unexpected burst at byte %h", mem_req_addr);
                word_index = int'(mem_req_addr) / 4;
                due = cycle + latency;
                beats_left = 4;
            end
            if (mem_rsp_valid) begin
                word_index = word_index + 1;
                read_bytes = read_bytes + 4;
                beats_left = beats_left - 1;
            end

            // CPU transfers are sampled before the edge updates the mailbox.
            if (result_read)
                check_result("RESULT", dut.accel.bus_rdata, cycle, produced,
                             reads, first_read, last_read);
            if (publish)
                check_result("PUBLISH", publish_data, cycle, reads,
                             published, first_publish, last_publish);
            finished = done;
            if (done && dut.cpu_wdata !== 32'd1) $fatal(1, "Bad DONE value");
            #1;
            if (trap !== 0 || fault !== 0 || $isunknown(out_valid))
                $fatal(1, "Case %0d cycle %0d: trap=%b fault=%b valid=%b",
                       case_id, cycle, trap, fault, out_valid);
            if (out_valid)
                check_result("MAC", out_sum, cycle, uses, produced, first_hw, last_hw);
        end
        if (start_cycle == 0 || produced != uses || reads != uses || published != uses
            || beats_left != 0 || read_bytes != (resident ? 64*(uses+1) : 128*uses))
            $fatal(1, "Incomplete job %0d: %0d produced, %0d read, %0d published, %0d bytes",
                   case_id, produced, reads, published, read_bytes);
        if (uses > 0) begin
            dots = dots + published;
            $fdisplay(csv, "%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d,%0d",
                      case_id, latency, uses, first, variant, resident, prepared,
                      cfg_cycle, start_cycle, dispatch_cycle, first_hw, last_hw,
                      first_read, last_read, first_publish, last_publish, cycle, read_bytes);
        end
    endtask

    initial begin
        case_id = -1;
        uses = 0;
        latency = 4;
        run_job(0, 4);  // Empty command: firmware must reach DONE without a read.
        fd = $fopen("build/holdout.txt", "r");
        if (fd == 0) $fatal(1, "Cannot open build/holdout.txt");
        if ($fscanf(fd, "%d", cases) != 1 || $isunknown(cases) || cases < 1)
            $fatal(1, "Invalid case count");
        csv = $fopen("build/system.csv", "w");
        if (csv == 0) $fatal(1, "Cannot write build/system.csv");
        $fdisplay(csv, "case_id,latency,uses,first,variant,resident,prepared,cfg_cycle,start_cycle,dispatch_cycle,first_hw,last_hw,first_read,last_read,first_publish,last_publish,done_cycle,read_bytes");
        for (case_id = 0; case_id < cases; case_id = case_id + 1) begin
            load_case();
            for (integer f = 0; f < 2; f = f + 1)
                for (integer v = 0; v < 5; v = v + 1)
                    run_job(f[0], v);
        end
        $fclose(fd);
        $fclose(csv);
        $display("PASS: PicoRV32 empty job, %0d measured jobs, %0d results read and published",
                 cases*10, dots);
        $finish;
    end
endmodule
