`timescale 1ns/1ps

module tb_read_latency;
    logic clk = 1;
    logic rst_n, mem_req_valid, mem_req_ready, mem_rsp_valid;
    logic [7:0] estimate;
    read_latency dut (.*);
    always #5 clk <= ~clk;

    task automatic tick(input logic reset_n, valid, ready, response,
                        input logic [7:0] expected);
        @(negedge clk);
        rst_n = reset_n;
        mem_req_valid = valid;
        mem_req_ready = ready;
        mem_rsp_valid = response;
        @(posedge clk);
        #1;
        if (estimate !== expected)
            $fatal(1, "At %0t: estimate %0d expected %0d", $time, estimate, expected);
    endtask

    task automatic burst(input integer stalls, latency, input logic [7:0] expected);
        repeat (stalls) tick(1, 1, 0, 0, estimate);
        tick(1, 1, 1, 0, estimate);
        repeat (latency-1) tick(1, 0, 0, 0, estimate);
        repeat (4) tick(1, 0, 0, 1, expected);
    endtask

    initial begin
        tick(0, 0, 0, 0, 0);
        burst(3, 1, 4);
        repeat (5) tick(1, 0, 1, 0, 4);
        burst(0, 6, 5);  // 4.50
        burst(0, 1, 4);  // 3.75, retaining fractional history
        burst(1, 15, 7);
        tick(1, 1, 1, 0, 7);
        tick(0, 0, 0, 1, 0);  // Cancel a pending response.
        tick(1, 0, 0, 1, 0);
        burst(260, 1, 255);
        burst(0, 300, 255);
        burst(0, 1, 192);
        $display("PASS: first-word latency, stalls, EWMA, reset and saturation");
        $finish;
    end
endmodule
