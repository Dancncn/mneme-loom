`timescale 1ns/1ps

module dot64 (
    input  logic               clk,
    input  logic               rst_n,
    input  logic               in_valid,
    output logic               in_ready,
    input  logic signed  [7:0] in_a,
    input  logic signed  [7:0] in_b,
    output logic               out_valid,
    output logic signed [31:0] out_sum
);
    logic         [5:0] count;  // Pairs already accumulated in this task.
    logic signed [31:0] acc;
    logic signed [15:0] product;
    logic signed [31:0] product_ext;
    logic signed [31:0] next_sum;

    assign in_ready    = rst_n;
    assign product     = in_a * in_b;
    assign product_ext = {{16{product[15]}}, product};
    assign next_sum    = acc + product_ext;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            count     <= '0;
            acc       <= '0;
            out_valid <= 1'b0;
            out_sum   <= '0;
        end else begin
            out_valid <= 1'b0;
            if (in_valid && in_ready) begin
                if (count == 6'd63) begin
                    // Include pair 64 and prepare for pair 1 on the next edge.
                    out_sum   <= next_sum;
                    out_valid <= 1'b1;
                    count     <= '0;
                    acc       <= '0;
                end else begin
                    count <= count + 6'd1;
                    acc   <= next_sum;
                end
            end
        end
    end
endmodule
