`timescale 1ns/1ps

// Synchronous RAM with one read and one write port. Reading a word on the edge
// that writes it returns the old word. rdata holds until the next read.
module scan_ram #(
    parameter WIDTH = 32,
    parameter DEPTH = 512,
    parameter ABITS = $clog2(DEPTH)
) (
    input  logic             clk,
    input  logic             we,
    input  logic [ABITS-1:0] waddr,
    input  logic [WIDTH-1:0] wdata,
    input  logic             re,
    input  logic [ABITS-1:0] raddr,
    output logic [WIDTH-1:0] rdata
);
    logic [WIDTH-1:0] mem [0:DEPTH-1];
    always_ff @(posedge clk) begin
        if (we) mem[waddr] <= wdata;
        if (re) rdata <= mem[raddr];
    end
endmodule
