`timescale 1ns/1ps

// Page directory for the corpus pages held on chip, plus the three ways its
// contents change. A session loads a stored template, all at once or, in background
// mode, whenever no command is waiting. Idle time swaps in pages
// the last query missed when they are used more often than a resident page. The
// end of a session can write the pages it used back as that signature's template.
// Contents never change while a query runs.
module scan_residency (
    input  logic              clk,
    input  logic              rst_n,

    // Combinational lookups for the fetcher, the scanner and the list sequencer.
    input  logic  [2:0][15:0] look_page,
    output logic        [2:0] look_hit,
    output logic   [2:0][4:0] look_frame,

    input  logic              session,       // Load up to `pages` of `sig`.
    input  logic        [3:0] sig,
    input  logic        [4:0] pages,
    input  logic              query_start,
    input  logic              abort,         // A command arrived, drop idle work.
    input  logic              engine_idle,
    input  logic              background,    // Loading yields to a waiting command.
    input  logic              waiting,       // A session or query wants to start.
    input  logic              learn,
    input  logic              save,
    output logic              quiet,         // A session or a query may start.

    input  logic              visit,         // One per page a query touches.
    input  logic       [15:0] visit_page,
    input  logic              visit_hit,

    input  logic              tmpl_we,
    input  logic        [8:0] tmpl_waddr,
    input  logic       [15:0] tmpl_wdata,
    input  logic              len_we,

    output logic              req_valid,
    input  logic              req_ready,
    output logic       [15:0] req_page,
    input  logic              rsp_valid,
    output logic        [8:0] fill_addr      // Data RAM address of this beat.
);
    localparam FIRST = 4;                    // Frames 0..3 buffer streamed bursts.
    localparam MARGIN = 7;                   // Extra uses a page needs to replace another.
    typedef enum logic [3:0] {
        IDLE, INIT, KEEP, LOAD, SETTLE, POP, COUNT, SCAN, DECIDE, REQUEST, FILL, SAVE, STORE,
        RESUME
    } state_t;
    state_t state;

    logic [31:0] valid, keep, used;
    logic [31:0][15:0] tag;
    logic [15:0][5:0] len;
    logic [15:0] first_tag, frame_tag;

    // Port 2 doubles as the loader's and learner's lookup while no query runs.
    logic [15:0] tmpl_q, log_q, own_page;
    logic [2:0][15:0] key;
    logic own;
    assign own      = state == KEEP || state == LOAD || state == POP;
    assign own_page = state == POP ? log_q : tmpl_q;
    assign key      = {own ? own_page : look_page[2], look_page[1:0]};
    always_comb begin
        look_hit   = '0;
        look_frame = '0;
        for (int p = 0; p < 3; p++)
            for (int f = FIRST; f < 32; f++)
                if (valid[f] && tag[f] == key[p]) begin
                    look_hit[p]   = 1'b1;
                    look_frame[p] = look_frame[p] | 5'(f);
                end
    end

    assign first_tag = tag[FIRST];
    assign frame_tag = tag[frame];

    // Usage counters age lazily: a count halves once per 128 queries.
    logic [10:0] epoch_count;
    logic [3:0] epoch;
    assign epoch = epoch_count[10:7];
    function automatic logic [7:0] aged(input logic [11:0] word, input logic [3:0] now);
        logic [3:0] age;
        age = now - word[11:8];
        aged = age >= 4'd8 ? 8'd0 : word[7:0] >> age;
    endfunction

    logic count_re, touched, last_write;
    logic [10:0] count_raddr, touched_page, last_page;
    logic [11:0] count_q, count_word, last_word;
    logic [7:0] count, bumped;
    assign count_word = (touched && last_write && last_page == touched_page) ? last_word : count_q;
    assign count      = aged(count_word, epoch);
    assign bumped     = &count ? count : count + 8'd1;
    logic [10:0] sweep;                      // Clears the counters after reset.

    logic [6:0] log_wr, log_rd;
    logic log_push;
    assign log_push = visit && !visit_hit && !log_wr[6];

    logic [4:0] frame, victim, free_frame, pick;
    logic [5:0] index, limit;
    logic [15:0] candidate;
    logic [7:0] candidate_count, best_count;
    logic any_free, best_valid, frame_valid_q;
    logic [4:0] frame_q;
    logic [3:0] save_sig, active_sig;
    logic save_pending;
    logic [31:0] saved;

    // Load into an empty frame if one exists, otherwise over an unkept page.
    logic [31:0] empty, open;
    assign empty = ~valid & 32'hffff_fff0;
    assign open  = |empty ? empty : (~keep & 32'hffff_fff0);
    assign any_free = |empty;
    always_comb begin
        free_frame = '0;
        for (int f = 31; f >= FIRST; f--)
            if (open[f]) free_frame = 5'(f);
    end

    // In-order fills. The queue holds target frames of outstanding page bursts.
    logic [7:0][4:0] target;
    logic [2:0] target_wr, target_rd;
    logic [3:0] outstanding;
    logic [3:0] beat;
    logic fire, page_done, load_step;
    // A background load keeps two page bursts in flight. That covers the latency
    // and bounds how long a query waits. An offered request is never withdrawn.
    logic load_pending, held, stop, room;
    logic [5:0] load_index;
    assign stop      = background && waiting && !held;
    assign room      = background ? outstanding < 4'd2 : !outstanding[3];
    assign req_valid = rst_n && ((state == LOAD && !look_hit[2] && room && !stop)
                                  || state == REQUEST);
    assign req_page  = state == LOAD ? tmpl_q : candidate;
    assign fire      = req_valid && req_ready;
    assign fill_addr = {target[target_rd], beat};
    assign page_done = rsp_valid && outstanding != 0 && beat == 4'd15;
    assign load_step = state == LOAD && !stop && (look_hit[2] || fire);

    logic interrupt;
    assign interrupt = session || abort;
    assign quiet = rst_n && !(state == INIT || state == KEEP
                              || ((state == LOAD || state == SETTLE)
                                  && !(background && outstanding == 0 && !held))
                              || state == REQUEST || state == FILL);

    logic [5:0] wanted, next_index;
    logic tmpl_re;
    logic [8:0] tmpl_raddr;
    assign wanted     = {1'b0, pages} < len[sig] ? {1'b0, pages} : len[sig];
    assign next_index = index + 6'd1;
    always_comb begin
        tmpl_re    = 1'b0;
        tmpl_raddr = {active_sig, next_index[4:0]};
        if (session) begin
            tmpl_re = 1'b1;
            tmpl_raddr = {sig, 5'd0};
        end else if (state == KEEP) begin
            tmpl_re = 1'b1;
            if (next_index == limit) tmpl_raddr = {active_sig, 5'd0};
        end else if (state == RESUME) begin
            tmpl_re = 1'b1;
            tmpl_raddr = {active_sig, load_index[4:0]};
        end else if (load_step)
            tmpl_re = 1'b1;
    end

    logic store;
    assign store = state == STORE && best_valid && !interrupt;
    scan_ram #(.WIDTH(16), .DEPTH(512)) template_ram (
        .clk(clk),
        .we((tmpl_we && !len_we) || store),
        .waddr(store ? {save_sig, index[4:0]} : tmpl_waddr),
        .wdata(store ? tag[pick] : tmpl_wdata),
        .re(tmpl_re), .raddr(tmpl_raddr), .rdata(tmpl_q)
    );
    scan_ram #(.WIDTH(16), .DEPTH(64)) log_ram (
        .clk(clk), .we(log_push), .waddr(log_wr[5:0]), .wdata(visit_page),
        .re(state == IDLE), .raddr(log_rd[5:0]), .rdata(log_q)
    );
    always_comb begin
        count_re    = 1'b1;
        count_raddr = visit_page[10:0];
        if (!visit)
            case (state)
                POP:     count_raddr = log_q[10:0];
                COUNT:   count_raddr = first_tag[10:0];
                default: count_raddr = frame_tag[10:0];
            endcase
    end
    scan_ram #(.WIDTH(12), .DEPTH(2048)) count_ram (
        .clk(clk), .we(touched || state == INIT),
        .waddr(state == INIT ? sweep : touched_page),
        .wdata(state == INIT ? 12'd0 : {epoch, bumped}),
        .re(count_re), .raddr(count_raddr), .rdata(count_q)
    );

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            state <= INIT;
            valid <= '0; keep <= '0; used <= '0;
            len <= '0;
            epoch_count <= '0;
            touched <= 1'b0; last_write <= 1'b0;
            sweep <= '0;
            log_wr <= '0; log_rd <= '0;
            target_wr <= '0; target_rd <= '0; outstanding <= '0; beat <= '0;
            save_pending <= 1'b0;
            load_pending <= 1'b0; held <= 1'b0;
        end else begin
            held <= req_valid && !req_ready;
            if (tmpl_we && len_we) len[tmpl_waddr[3:0]] <= tmpl_wdata[5:0];

            // Read, age, increment and write back one counter per page visit.
            touched <= visit;
            touched_page <= visit_page[10:0];
            last_write <= touched;
            last_page <= touched_page;
            last_word <= {epoch, bumped};
            if (log_push) log_wr <= log_wr + 7'd1;
            if (visit && visit_hit) used[look_frame[0]] <= 1'b1;
            if (query_start) epoch_count <= epoch_count + 11'd1;
            if (save) begin
                save_pending <= 1'b1;
                save_sig <= active_sig;
            end

            if (fire) begin
                target[target_wr] <= state == LOAD ? free_frame : victim;
                target_wr <= target_wr + 3'd1;
            end
            if (rsp_valid && outstanding != 0) beat <= beat + 4'd1;
            if (page_done) target_rd <= target_rd + 3'd1;
            outstanding <= outstanding + {3'd0, fire} - {3'd0, page_done};

            frame_q <= frame;
            case (state)
                INIT: begin
                    sweep <= sweep + 11'd1;
                    if (&sweep) state <= IDLE;
                end
                IDLE: if (engine_idle && !interrupt) begin
                    index <= '0;
                    frame <= 5'(FIRST);
                    saved <= '0;
                    best_valid <= 1'b0;
                    if (load_pending) state <= RESUME;
                    else if (save_pending) state <= SAVE;
                    else if (learn && log_rd != log_wr) state <= POP;
                end
                KEEP: begin
                    if (look_hit[2]) begin
                        keep[look_frame[2]] <= 1'b1;
                        used[look_frame[2]] <= 1'b1;
                    end
                    index <= next_index;
                    if (next_index == limit) begin
                        index <= '0;
                        state <= LOAD;
                    end
                end
                LOAD: if (load_step) begin
                    if (fire) begin
                        tag[free_frame] <= tmpl_q;
                        valid[free_frame] <= 1'b1;
                        keep[free_frame] <= 1'b1;
                        used[free_frame] <= 1'b1;
                    end
                    index <= next_index;
                    load_index <= next_index;
                    if (next_index == limit) begin
                        load_pending <= 1'b0;
                        state <= SETTLE;
                    end
                end else if (stop)
                    state <= SETTLE;
                // The template RAM needs a cycle to return the interrupted entry.
                RESUME: begin
                    index <= load_index;
                    state <= LOAD;
                end
                SETTLE: if (outstanding == 0) state <= IDLE;

                // Learning. Every abandoned step simply drops the candidate.
                POP: begin
                    candidate <= log_q;
                    log_rd <= log_rd + 7'd1;
                    state <= look_hit[2] ? IDLE : COUNT;
                end
                COUNT: begin
                    candidate_count <= count;
                    best_valid <= 1'b0;
                    frame <= 5'(FIRST + 1);
                    victim <= free_frame;
                    state <= any_free ? REQUEST : SCAN;
                end
                SCAN: begin
                    // The count now visible belongs to the frame before `frame`.
                    if (!best_valid || count < best_count) begin
                        best_valid <= 1'b1;
                        best_count <= count;
                        victim <= frame - 5'd1;
                    end
                    frame <= frame + 5'd1;
                    if (frame == 5'd0) state <= DECIDE;
                end
                DECIDE: state <= {1'b0, candidate_count} > {1'b0, best_count} + 9'(MARGIN) ? REQUEST : IDLE;
                REQUEST: if (fire) begin
                    valid[victim] <= 1'b0;
                    state <= FILL;
                end
                FILL: if (page_done) begin
                    tag[victim] <= candidate;
                    valid[victim] <= 1'b1;
                    used[victim] <= 1'b1;
                    state <= IDLE;
                end

                // Write used pages back in descending order of use.
                SAVE: begin
                    if (frame_valid_q && (!best_valid || count > best_count)) begin
                        best_valid <= 1'b1;
                        best_count <= count;
                        pick <= frame_q;
                    end
                    if (frame != 5'd0) frame <= frame + 5'd1;
                    if (frame == 5'd0 && !frame_valid_q) state <= STORE;
                end
                STORE: begin
                    frame <= 5'(FIRST);
                    best_valid <= 1'b0;
                    if (best_valid) begin
                        saved[pick] <= 1'b1;
                        index <= next_index;
                        state <= SAVE;
                    end else begin
                        if (index != 0) len[save_sig] <= index;
                        save_pending <= 1'b0;
                        state <= IDLE;
                    end
                end
                default: state <= IDLE;
            endcase
            frame_valid_q <= state == SAVE && frame != 5'd0
                             && valid[frame] && used[frame] && !saved[frame];

            if (interrupt) begin
                log_wr <= '0;
                log_rd <= '0;
                state <= IDLE;
            end
            if (session) begin
                active_sig <= sig;
                save_pending <= 1'b0;
                keep <= '0;
                used <= '0;
                index <= '0;
                limit <= wanted;
                load_index <= '0;
                load_pending <= wanted != 0;
                if (wanted != 0) state <= KEEP;
            end
        end
    end
endmodule
