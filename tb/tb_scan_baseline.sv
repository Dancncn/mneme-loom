`timescale 1ns/1ps

// PicoRV32 with a single-cycle multiplier, a barrel shifter and zero-wait memory
// runs firmware/baseline.S. Prints cycles per query and all results.
module tb_scan_baseline;
    logic clk = 1'b0, rst_n = 1'b0;
    always #5 clk = !clk;
    logic trap, valid, instr, ready;
    logic [31:0] addr, wdata, rdata;
    logic [3:0] wstrb;
    /* verilator lint_off PINCONNECTEMPTY */
    picorv32 #(.PROGADDR_RESET(32'h0), .ENABLE_FAST_MUL(1), .BARREL_SHIFTER(1)) cpu (
        .clk(clk), .resetn(rst_n), .trap(trap),
        .mem_valid(valid), .mem_instr(instr), .mem_ready(ready), .mem_addr(addr),
        .mem_wdata(wdata), .mem_wstrb(wstrb), .mem_rdata(rdata),
        .mem_la_read(), .mem_la_write(), .mem_la_addr(), .mem_la_wdata(), .mem_la_wstrb(),
        .pcpi_valid(), .pcpi_insn(), .pcpi_rs1(), .pcpi_rs2(),
        .pcpi_wr(1'b0), .pcpi_rd(32'b0), .pcpi_wait(1'b0), .pcpi_ready(1'b0),
        .irq(32'b0), .eoi(), .trace_valid(), .trace_data()
    );
    /* verilator lint_on PINCONNECTEMPTY */

    logic [31:0] memory [0:2097151];
    logic [31:0] command [0:32767];
    integer cycle = 0, start = 0, next = 0, out;
    string dir;
    logic host;
    assign host  = addr[31:28] == 4'h2;
    assign ready = valid;
    assign rdata = host ? command[next[14:0]] : memory[addr[22:2]];
    initial begin
        if (!$value$plusargs("dir=%s", dir)) dir = "build/scan/soft";
        $readmemh({dir, "/soft.hex"}, memory);
        $readmemh({dir, "/command.hex"}, command);
        out = $fopen({dir, "/soft.csv"}, "w");
        repeat (4) @(posedge clk);
        #1 rst_n = 1'b1;
    end
    always @(posedge clk) begin
        cycle <= cycle + 1;
        if (rst_n && trap !== 1'b0) $fatal(1, "Trap at cycle %0d", cycle);
        if (rst_n && valid) begin
            if (host && wstrb == 0) begin
                if (rdata == 32'hffff_ffff) begin
                    $fclose(out);
                    $display("DONE: %0d queries in %0d cycles", next / 2, cycle);
                    $finish;
                end
                if (!next[0]) start <= cycle;
                next <= next + 1;
            end else if (host) begin
                if (addr[3:0] == 4'h4) $fwrite(out, "%0d,", wdata);
                if (addr[3:0] == 4'h8) $fdisplay(out, "%0d", $signed(wdata));
                if (addr[3:0] == 4'hc) $fdisplay(out, "-1,%0d", cycle - start);
            end else if (wstrb != 0) begin
                for (int i = 0; i < 4; i++)
                    if (wstrb[i]) memory[addr[22:2]][i*8 +: 8] <= wdata[i*8 +: 8];
            end
        end
    end
endmodule
