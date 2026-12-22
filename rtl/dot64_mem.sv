`timescale 1ns/1ps

// One command computes A dot B[j] for cmd_count consecutive 64-byte B vectors.
// A zero-length command is a no-op, never a wrapped 256-dot batch.
module dot64_mem (
    input  logic               clk,
    input  logic               rst_n,

    input  logic               cmd_valid,
    output logic               cmd_ready,
    input  logic               cmd_resident,
    input  logic         [7:0] cmd_count,
    input  logic        [15:0] cmd_a_base,
    input  logic        [15:0] cmd_b_base,

    output logic               mem_req_valid,
    input  logic               mem_req_ready,
    output logic        [15:0] mem_req_addr,
    input  logic               mem_rsp_valid,
    input  logic        [31:0] mem_rsp_data,

    output logic               out_valid,
    output logic signed [31:0] out_sum,
    output logic               mac_fire,
    output logic               preloading
);
    typedef enum logic [1:0] {IDLE, LOAD_A, TILE_A, TILE_B} phase_t;
    phase_t phase;
    logic resident;
    logic [7:0] remaining;
    logic [15:0] a_base, b_base;

    // Each 16-byte tile uses slot (tile index mod 2). Tile 4 means all
    // requests for this dot are done, even if MACs are still in flight.
    logic [2:0] tile;
    logic [1:0] full;
    logic [1:0] beat;
    logic pending, req_fire, rsp_fire;
    logic [5:0] elem;

    assign cmd_ready     = rst_n && phase == IDLE;
    assign preloading    = rst_n && phase == LOAD_A;
    assign mem_req_addr  = (phase == TILE_B ? b_base : a_base)
                           + {10'd0, tile[1:0], 4'd0};
    assign mem_req_valid = rst_n && phase != IDLE && !pending
                           && tile < 3'd4 && !full[tile[0]];
    assign req_fire      = mem_req_valid && mem_req_ready;
    assign rsp_fire      = rst_n && pending && mem_rsp_valid;

    // Single-port synchronous A store. Prime word 0 with the first B request
    // of each dot. Read the next word while consuming the current last byte.
    logic [31:0] a_sram [0:15];
    logic [31:0] a_q;
    logic [3:0] sram_addr;
    logic first_word, next_word;
    assign first_word = req_fire && tile == 3'd0;
    assign next_word  = mac_fire && elem[1:0] == 2'd3 && elem != 6'd63;
    assign sram_addr  = preloading ? {tile[1:0], beat}
                                   : (first_word ? 4'd0 : elem[5:2] + 4'd1);

    always_ff @(posedge clk) begin
        if (preloading && rsp_fire)
            a_sram[sram_addr] <= mem_rsp_data;
        else if (resident && phase == TILE_B && (first_word || next_word))
            a_q <= a_sram[sram_addr];
    end

    // Word address = {slot, beat}. Only a complete B burst exposes the slot.
    logic [31:0] a_tiles [0:7];
    logic [31:0] b_tiles [0:7];
    logic [31:0] a_word, b_word;
    logic in_valid, in_ready;
    always_ff @(posedge clk) begin
        if (rsp_fire && phase == TILE_A)
            a_tiles[{tile[0], beat}] <= mem_rsp_data;
        if (rsp_fire && phase == TILE_B)
            b_tiles[{tile[0], beat}] <= mem_rsp_data;
    end

    assign a_word   = resident ? a_q : a_tiles[elem[4:2]];
    assign b_word   = b_tiles[elem[4:2]];
    assign in_valid = full[elem[4]];
    assign mac_fire = in_valid && in_ready;

    dot64 mac (
        .clk(clk), .rst_n(rst_n),
        .in_valid(in_valid), .in_ready(in_ready),
        .in_a(a_word[elem[1:0]*8 +: 8]),
        .in_b(b_word[elem[1:0]*8 +: 8]),
        .out_valid(out_valid), .out_sum(out_sum)
    );

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            phase     <= IDLE;
            resident  <= 1'b0;
            remaining <= '0;
            a_base    <= '0;
            b_base    <= '0;
            tile      <= '0;
            beat      <= '0;
            pending   <= 1'b0;
            full      <= '0;
            elem      <= '0;
        end else if (cmd_valid && cmd_ready && cmd_count != 0) begin
            phase     <= cmd_resident ? LOAD_A : TILE_A;
            resident  <= cmd_resident;
            remaining <= cmd_count;
            a_base    <= cmd_a_base;
            b_base    <= cmd_b_base;
        end else begin
            if (req_fire)
                pending <= 1'b1;
            if (rsp_fire) begin
                beat <= beat + 2'd1;
                if (beat == 2'd3) begin
                    pending <= 1'b0;
                    case (phase)
                        LOAD_A: begin
                            if (tile == 3'd3) begin
                                phase <= TILE_B;
                                tile  <= '0;
                            end else
                                tile <= tile + 3'd1;
                        end
                        TILE_A: phase <= TILE_B;
                        TILE_B: begin
                            full[tile[0]] <= 1'b1;
                            tile <= tile + 3'd1;
                            if (!resident)
                                phase <= TILE_A;
                        end
                        default: phase <= IDLE;
                    endcase
                end
            end

            // The fetcher may complete the other slot on this same edge.
            if (mac_fire) begin
                elem <= elem + 6'd1;
                if (elem[3:0] == 4'd15)
                    full[elem[4]] <= 1'b0;
                if (elem == 6'd63) begin
                    tile      <= '0;
                    b_base    <= b_base + 16'd64;
                    remaining <= remaining - 8'd1;
                    if (remaining == 8'd1)
                        phase <= IDLE;
                end
            end
        end
    end
endmodule
