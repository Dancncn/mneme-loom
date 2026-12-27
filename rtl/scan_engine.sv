`timescale 1ns/1ps

// Retrieval engine: encode the query, scan the centroids, scan the probed lists
// and return the exact top K over them. Two walkers follow one job queue. The
// fetcher runs ahead and streams missing pages into the burst buffer. The
// scanner feeds the array from the buffer or from resident pages, in order.
module scan_engine (
    input  logic          clk,
    input  logic          rst_n,

    // Register writes from the control processor.
    input  logic          cfg_we,
    input  logic   [14:0] cfg_addr,          // Byte offset, see docs/retrieval.md.
    input  logic   [31:0] cfg_wdata,
    output logic          cfg_ready,         // Low while a command must wait.
    output logic          status_valid,
    output logic   [31:0] status,
    input  logic          status_read,

    output logic          mem_req_valid,
    input  logic          mem_req_ready,
    output logic   [19:0] mem_req_addr,      // In 64-byte beats.
    output logic    [4:0] mem_req_len,
    input  logic          mem_rsp_valid,
    input  logic  [511:0] mem_rsp_data,

    output logic          result_valid,
    input  logic          result_ready,
    output logic          result_last,       // May come alone if fewer than K exist.
    output logic   [19:0] result_id,
    output logic   [31:0] result_score,

    output logic          session_fire,
    output logic          start_fire,
    output logic          idle
);
    // ---- Configuration -----------------------------------------------------
    logic we_ctrl, we_fixed, we_session, we_deadline, we_start, we_save, we_scale, we_guard, we_contract;
    logic we_task, we_list, we_plan, we_template, we_length;
    assign we_ctrl     = cfg_we && cfg_addr == 15'h2000;
    assign we_fixed    = cfg_we && cfg_addr == 15'h2004;
    assign we_session  = cfg_we && cfg_addr == 15'h2008;
    assign we_deadline = cfg_we && cfg_addr == 15'h200c;
    assign we_start    = cfg_we && cfg_addr == 15'h2010;
    assign we_save     = cfg_we && cfg_addr == 15'h2018;
    assign we_scale    = cfg_we && cfg_addr == 15'h201c;
    assign we_guard    = cfg_we && cfg_addr[14:4] == 11'h202;
    assign we_contract = cfg_we && cfg_addr == 15'h2030;
    assign we_task     = cfg_we && cfg_addr[14:6] == 9'h0c0;
    assign we_list     = cfg_we && cfg_addr[14:12] == 3'd4;
    assign we_plan     = cfg_we && cfg_addr[14:11] == 4'hA;
    assign we_template = cfg_we && cfg_addr[14:12] == 3'd6;
    assign we_length   = we_template && cfg_addr[11];

    // Plan word: {bound[15:0], 2'b0, certified, grouped, lanes[1:0], burst[1:0],
    //             1'b0, depth[1:0], pages[4:0]}. The certified bound is the only
    // field a deadline is ever compared with.
    localparam logic [31:0] BASELINE = 32'h0000_0340; // Four 16-beat bursts, no pages.
    logic [1:0] policy;                      // 0 fixed, 1 threshold (default), 2 table.
    logic learn, background;
    logic [7:0] threshold;
    logic [3:0][11:0] guard;                 // {beat spacing, latency} limit per class.
    // Service contract: every beat arrives at most `lag` cycles after a server that
    // works at one beat per `rate` cycles would have finished it.
    logic contract;
    logic [3:0] rate;
    logic [11:0] lag;
    logic [1:0] plan_class;                  // Service class the plan was chosen for.
    logic [31:0] fixed_plan, plan, table_q, fixed_word;
    logic valid_word;
    logic [15:0] deadline;
    logic [8:0] scale;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            policy <= 2'd1; learn <= 1'b0; background <= 1'b0; threshold <= '0;
            fixed_plan <= BASELINE;
            deadline <= '0; scale <= 9'd128;
            guard <= '0;
            contract <= 1'b0; rate <= '0; lag <= '0;
        end else begin
            if (we_ctrl) {threshold, background, learn, policy} <= {cfg_wdata[15:8], cfg_wdata[3:0]};
            if (we_fixed) fixed_plan <= fixed_word;
            if (we_deadline) deadline <= |cfg_wdata[31:16] ? 16'd0 : cfg_wdata[15:0];
            if (we_scale) scale <= cfg_wdata[8:0];
            if (we_contract) begin
                contract <= cfg_wdata[31];
                rate <= |cfg_wdata[30:20] || |cfg_wdata[15:12] ? 4'd0 : cfg_wdata[19:16];
                lag <= cfg_wdata[11:0];
            end
            if (we_guard) guard[cfg_addr[3:2]] <= |cfg_wdata[31:12] ? 12'd0 : cfg_wdata[11:0];
        end
    end

    // Two words per collection.
    logic [63:0] task_mem [0:7];
    logic [31:0] task_low;
    logic [2:0] task_index;
    logic low_pending;
    logic [7:0] task_valid;
    logic [63:0] descriptor, start_task;
    logic query_ok;
    assign descriptor = {cfg_wdata, task_low};
    assign start_task = task_mem[cfg_wdata[22:20]];
    // Reject malformed descriptors and address wrap before issuing even a probe.
    assign query_ok = task_valid[cfg_wdata[22:20]] && cfg_wdata[28:23] == 0
                      && {1'b0, cfg_wdata[19:0]} + {16'd0, start_task[39:35]} <= 21'h100000;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            task_valid <= '0;
            low_pending <= 1'b0;
        end else if (we_task && !cfg_addr[2]) begin
            task_low <= cfg_wdata;
            task_index <= cfg_addr[5:3];
            low_pending <= 1'b1;
            task_valid[cfg_addr[5:3]] <= 1'b0;
        end else if (we_task) begin
            low_pending <= 1'b0;
            task_mem[cfg_addr[5:3]] <= descriptor;
            task_valid[cfg_addr[5:3]] <= low_pending && task_index == cfg_addr[5:3]
                && descriptor[63:58] == 0 && descriptor[28:20] != 0
                && {1'b0, descriptor[19:0]} + {12'd0, descriptor[28:20]} <= 21'h100000
                && descriptor[43:40] != 0 && descriptor[43:40] <= 8
                && descriptor[48:44] != 0 && descriptor[48:44] <= 16
                && (descriptor[34:33] == 0
                    ? descriptor[32:29] != 0 && descriptor[39:35] == {descriptor[32:29], 1'b0}
                    : descriptor[34:33] != 3 && descriptor[32:29] == 1 && descriptor[39:35] == 1);
        end
    end
    logic [63:0] task_word;
    logic [19:0] centroid_base;
    logic [8:0] centroid_beats, list_offset;
    logic [3:0] vector_beats, probes;
    logic [1:0] mode;
    logic [4:0] query_beats, results;
    assign {list_offset, results, probes, query_beats, mode, vector_beats,
            centroid_beats, centroid_base} = task_word[57:0];

    // ---- Session: choose a plan, then load its pages -----------------------
    typedef enum logic [2:0] {IDLE, LOOKUP, OPEN, CENTROIDS, RUN, PROBE, SETTLE} state_t;
    state_t state;
    logic quiet, session_go, reject;
    logic [7:0] uses, seen_latency;
    logic [8:0] live_latency;
    logic [4:0] seen_interval;
    logic [2:0] bucket;
    logic [1:0] service;
    logic latency_known, guard_ok, table_session;
    logic served;                            // Contract monitor, see below.
    logic [11:0] max_late;
    logic [9:0] scrub;
    logic [11:0] limit;
    logic [31:0] direct_plan;
    logic [3:0] lookup_sig;
    assign uses = cfg_wdata[7:0];
    always_comb begin
        bucket = '0;
        for (int i = 0; i < 8; i++)
            if (uses[i]) bucket = 3'(i);
    end
    // The class comes from the first beat of the previous query, never from a
    // hint. Without a valid measurement the lookup lands on the baseline row.
    assign service = !latency_known || seen_latency > 8'd112 ? 2'd3 :
                     seen_latency > 8'd72 ? 2'd2 : seen_latency > 8'd40 ? 2'd1 : 2'd0;
    always_comb begin
        direct_plan = fixed_plan;
        if (policy == 2'd1 && uses < threshold) direct_plan[4:0] = '0;
    end
    assign idle         = state == IDLE;
    assign cfg_ready    = (!(we_session || we_start) || (idle && quiet)) && (!we_plan || scrub[9]);
    assign session_fire = we_session && cfg_ready;
    assign start_fire   = we_start && cfg_ready;
    assign session_go   = (session_fire && policy != 2'd2) || state == LOOKUP;
    assign limit        = guard[plan_class];
    assign guard_ok     = contract ? served && rate != 0 && max_late <= lag
                          : latency_known && seen_latency != 0 && seen_latency <= limit[7:0]
                          && seen_interval != 0 && seen_interval <= {1'b0, limit[11:8]};
    // Signature bit 0 selects a topic profile within the same collection. A
    // malformed descriptor is refused in every policy; only a well-formed
    // real-time query additionally needs a certified table plan.
    assign reject       = !query_ok || (cfg_wdata[31] && !(table_session && policy == 2'd2
                          && lookup_sig[3:1] == cfg_wdata[22:20] && plan[13] && guard_ok
                          && plan[31:16] != 0 && plan[31:16] <= deadline));

    // Clear unknown/stale rows in parallel with the directory's reset sweep.
    // Delay early plan writes until the sweep is done. The only depth/burst
    // combination that overflows the 64-beat buffer is 8 x 16. Fixed-plan writes
    // obey the same word rules as the table and fall back to BASELINE.
    always_ff @(posedge clk)
        if (!rst_n) scrub <= '0;
        else if (!scrub[9]) scrub <= scrub + 10'd1;
    assign valid_word = cfg_wdata[15:14] == 0 && !cfg_wdata[7] && cfg_wdata[11:10] != 3
                        && cfg_wdata[4:0] <= 28 && !(&{cfg_wdata[9:8], cfg_wdata[6:5]});
    assign fixed_word = valid_word ? {19'd0, cfg_wdata[12:0]} : BASELINE;
    scan_ram #(.WIDTH(32), .DEPTH(512)) plan_ram (
        .clk(clk), .we(we_plan || !scrub[9]), .waddr(scrub[9] ? cfg_addr[10:2] : scrub[8:0]),
        .wdata(scrub[9] && valid_word ? cfg_wdata : BASELINE),
        .re(session_fire), .raddr({cfg_wdata[11:8], service, bucket}), .rdata(table_q)
    );
    always_ff @(posedge clk) begin
        if (!rst_n)
            plan <= BASELINE;
        else if (state == LOOKUP)
            plan <= table_q;
        else if (session_go)
            plan <= direct_plan;
        else if (we_fixed)
            plan <= fixed_word;
        if (session_fire) lookup_sig <= cfg_wdata[11:8];
        if (!rst_n || we_ctrl || we_fixed || we_task || we_guard || we_contract || we_plan || we_list || we_scale)
            table_session <= 1'b0;
        else if (session_fire)
            table_session <= policy == 2'd2 && cfg_wdata[29:12] == 0 && !cfg_wdata[31];
        if (!rst_n)
            plan_class <= 2'd3;
        else if (session_fire)
            plan_class <= service;
    end

    logic [1:0] depth_log, burst_code, lane_code;
    logic grouped;
    logic [4:0] burst;
    logic [3:0] depth;
    assign depth_log  = plan[6:5];
    assign burst_code = plan[9:8];           // 2, 4, 8 or 16 beats.
    assign lane_code  = plan[11:10];         // 64, 32 or 16 lanes.
    assign grouped    = plan[12];
    assign depth      = 4'd1 << depth_log;
    assign burst      = 5'd2 << burst_code;

    // ---- Job queue -----------------------------------------------------------
    // {raw, tail[1:0], first id[19:0], beats[15:0], base[19:0]}
    logic [58:0] job [0:15];
    logic [58:0] push_job, fetch_job, scan_job;
    logic [3:0] job_wr, fetch_rd, scan_rd;
    logic push;
    logic [19:0] query_base;
    logic [63:0] list_q;                     // List descriptor in the same layout.
    assign fetch_job = job[fetch_rd];
    assign scan_job  = job[scan_rd];
    always_ff @(posedge clk)
        if (push) job[job_wr] <= push_job;

    // Burst and page arithmetic shared by both walkers.
    function automatic logic [4:0] smallest(input logic [4:0] a, input logic [4:0] b,
                                             input logic [15:0] left);
        logic [4:0] m;
        m = a < b ? a : b;
        smallest = {11'd0, m} < left ? m : left[4:0];
    endfunction

    // ---- Fetcher -------------------------------------------------------------
    logic fetch_active, fetch_raw, fetch_entry, fetch_hit, fetch_fire, fetch_step;
    logic fetch_done, fetch_load;
    logic [19:0] fetch_addr;
    logic [15:0] fetch_left;
    logic [4:0] fetch_room, fetch_size;
    logic [3:0] slots_used;
    logic [2:0][15:0] look_page;
    logic [2:0] look_hit;
    logic [2:0][4:0] look_frame;
    assign fetch_room = 5'd16 - {1'b0, fetch_addr[3:0]};
    assign fetch_hit  = look_hit[0] && !fetch_raw;
    assign fetch_size = fetch_hit ? smallest(fetch_room, 5'd16, fetch_left)
                                  : smallest(fetch_room, burst, fetch_left);
    logic walk_req, page_req, page_req_valid;
    logic [15:0] page_req_page;
    assign walk_req   = fetch_active && !fetch_hit && slots_used < depth;
    assign fetch_fire = walk_req && mem_req_ready;
    assign fetch_step = fetch_active && (fetch_hit || fetch_fire);
    assign fetch_done = fetch_step && fetch_left == {11'd0, fetch_size};
    assign fetch_load = (!fetch_active || fetch_done) && fetch_rd != job_wr;
    assign page_req   = page_req_valid && idle;
    assign mem_req_valid = rst_n && (walk_req || page_req);
    assign mem_req_addr  = walk_req ? fetch_addr : {page_req_page, 4'd0};
    assign mem_req_len   = walk_req ? fetch_size : 5'd16;

    // ---- Burst buffer bookkeeping --------------------------------------------
    logic [7:0][4:0] arrived, slot_size;
    logic [2:0] alloc, fill, head, slot_mask;
    logic slot_free;
    logic [5:0] fill_index;
    logic [8:0] page_fill_addr;
    logic stream_beat;
    assign slot_mask   = 3'(depth - 4'd1);
    assign stream_beat = mem_rsp_valid && !idle;
    assign fill_index  = ({3'd0, fill} << (burst_code + 3'd1)) + {1'b0, arrived[fill]};

    // ---- Scanner ---------------------------------------------------------------
    logic scan_active, scan_raw, scan_hit, scan_fire, scan_done, scan_load, end_slot;
    logic [19:0] scan_addr, scan_id;
    logic [15:0] scan_left;
    logic [1:0] scan_tail;
    logic [4:0] in_slot;
    logic [3:0] vector_beat;
    logic [2:0] hold;                        // Cycles until the next read may issue.
    logic [1:0] substep, last_sub;
    logic stepping, step_fire, step_final;
    logic [8:0] data_raddr;
    logic [5:0] slot_index;
    logic [511:0] data_q, query_q;
    assign scan_hit   = look_hit[1] && !scan_raw;
    assign slot_index = ({3'd0, head} << (burst_code + 3'd1)) + {1'b0, in_slot};
    assign data_raddr = scan_hit ? {look_frame[1], scan_addr[3:0]} : {3'd0, slot_index};
    assign scan_fire  = scan_active && hold == 0 && (scan_hit || arrived[head] > in_slot);
    assign scan_done  = scan_fire && scan_left == 16'd1;
    assign end_slot   = in_slot + 5'd1 == burst || (&scan_addr[3:0]) || scan_left == 16'd1;
    assign slot_free  = scan_fire && !scan_hit && end_slot;
    assign scan_load  = (!scan_active || scan_done) && scan_rd != job_wr;
    assign last_sub   = scan_raw ? 2'd1 : lane_code == 2'd0 ? 2'd0 : lane_code == 2'd1 ? 2'd1 : 2'd3;
    assign look_page  = {list_q[19:4], scan_addr[19:4], fetch_addr[19:4]};

    scan_ram #(.WIDTH(512), .DEPTH(512)) data_ram (
        .clk(clk), .we(mem_rsp_valid),
        .waddr(stream_beat ? {3'd0, fill_index} : page_fill_addr), .wdata(mem_rsp_data),
        .re(scan_fire), .raddr(data_raddr), .rdata(data_q)
    );

    // Follow-up steps of a beat. The final step needs the beat's own attributes.
    logic sub_active, sub_raw, sub_end;
    logic [1:0] sub_last;
    logic [3:0] sub_mask, beat_mask, step_groups;
    logic [19:0] sub_id;
    logic [4:0] sub_beat;
    logic beat_end;
    assign beat_end = vector_beat + 4'd1 == vector_beats;
    always_comb begin
        beat_mask = mode == 2'd0 ? 4'b0001 : mode == 2'd1 ? 4'b0011 : 4'b1111;
        if (scan_left == 16'd1 && scan_tail != 0)
            beat_mask = 4'((5'd1 << scan_tail) - 5'd1);
        step_groups = 4'b1111;
        case (lane_code)
            2'd0: step_groups = 4'b1111;
            2'd1: step_groups = substep[0] ? 4'b1100 : 4'b0011;
            default: step_groups = 4'b0001 << substep;
        endcase
    end
    assign stepping   = scan_fire || sub_active;
    assign substep    = sub_active ? sub_last : 2'd0;     // sub_last counts up.
    assign step_final = scan_fire ? last_sub == 2'd0 : sub_last == last_sub;
    assign step_fire  = stepping && !(scan_fire ? scan_raw : sub_raw);

    always_ff @(posedge clk) begin
        if (!rst_n || start_fire) begin
            fetch_active <= 1'b0; fetch_rd <= '0; slots_used <= '0;
            alloc <= '0; fill <= '0; head <= '0; arrived <= '0;
            scan_active <= 1'b0; scan_rd <= '0; in_slot <= '0;
            vector_beat <= '0; hold <= '0; sub_active <= 1'b0;
        end else begin
            if (fetch_step) begin
                fetch_addr <= fetch_addr + {15'd0, fetch_size};
                fetch_left <= fetch_left - {11'd0, fetch_size};
                fetch_entry <= fetch_hit || fetch_size == fetch_room;
            end
            if (fetch_done) fetch_active <= 1'b0;
            if (fetch_load) begin
                {fetch_raw, fetch_left, fetch_addr} <= {fetch_job[58], fetch_job[35:0]};
                fetch_active <= 1'b1;
                fetch_entry <= 1'b1;
                fetch_rd <= fetch_rd + 4'd1;
            end
            if (fetch_fire) begin
                slot_size[alloc] <= fetch_size;
                alloc <= (alloc + 3'd1) & slot_mask;
            end
            slots_used <= slots_used + {3'd0, fetch_fire} - {3'd0, slot_free};

            if (stream_beat) begin
                arrived[fill] <= arrived[fill] + 5'd1;
                if (arrived[fill] + 5'd1 == slot_size[fill])
                    fill <= (fill + 3'd1) & slot_mask;
            end
            if (slot_free) begin             // The last beat of `head` arrived earlier.
                arrived[head] <= '0;
                head <= (head + 3'd1) & slot_mask;
            end

            if (hold != 0) hold <= hold - 3'd1;
            if (scan_fire) begin
                scan_addr <= scan_addr + 20'd1;
                scan_left <= scan_left - 16'd1;
                if (!scan_hit) in_slot <= end_slot ? 5'd0 : in_slot + 5'd1;
                hold <= {1'b0, last_sub};
                // The query store must settle before the first centroid reads it.
                if (scan_raw && scan_left == 16'd1) hold <= 3'd4;
                if (!scan_raw) begin
                    vector_beat <= beat_end ? 4'd0 : vector_beat + 4'd1;
                    if (beat_end)
                        scan_id <= scan_id + (mode == 2'd0 ? 20'd1 : mode == 2'd1 ? 20'd2 : 20'd4);
                end
                sub_active <= last_sub != 0;
                sub_last <= 2'd1;
                sub_raw <= scan_raw;
                sub_beat <= scan_left[4:0];
                sub_end <= beat_end; sub_mask <= beat_mask; sub_id <= scan_id;
            end else if (sub_active) begin
                sub_last <= sub_last + 2'd1;
                if (sub_last == (sub_raw ? 2'd1 : last_sub)) sub_active <= 1'b0;
            end
            if (scan_done) scan_active <= 1'b0;
            if (scan_load) begin
                {scan_raw, scan_tail, scan_id, scan_left, scan_addr} <= scan_job;
                scan_active <= 1'b1;
                scan_rd <= scan_rd + 4'd1;
            end
        end
    end

    // ---- Encoder: INT16 to INT8, 16 elements per cycle ------------------------
    logic encode1, encode2, encode3, half1, half2, half3;
    logic [4:0] raw1, raw2, raw3;            // Raw beat number.
    logic [15:0][15:0] element;
    logic [15:0][25:0] scaled;
    logic [15:0][7:0] encoded;
    logic [3:0] query_we;
    logic [255:0] half_data;
    assign half_data = half1 ? data_q[511:256] : data_q[255:0];
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            encode1 <= 1'b0; encode2 <= 1'b0; encode3 <= 1'b0;
        end else begin
            encode1 <= state != SETTLE && stepping && (scan_fire ? scan_raw : sub_raw);
            encode2 <= encode1;
            encode3 <= encode2;
        end
        half1 <= !scan_fire;
        raw1 <= query_beats - (scan_fire ? scan_left[4:0] : sub_beat);
        half2 <= half1; raw2 <= raw1;
        half3 <= half2; raw3 <= raw2;
        if (encode1) element <= half_data;
        if (encode2)
            for (int i = 0; i < 16; i++)
                scaled[i] <= $signed(element[i]) * $signed({1'b0, scale});
    end
    always_comb
        for (int i = 0; i < 16; i++) begin
            logic signed [25:0] rounded;
            rounded = ($signed(scaled[i]) + 26'sd8192) >>> 14;
            encoded[i] = rounded > 26'sd127 ? 8'h7f : rounded < -26'sd128 ? 8'h80 : rounded[7:0];
        end
    // Short queries repeat across the groups so that every group sees a copy.
    always_comb
        case (mode)
            2'd0:    query_we = 4'b0001 << {raw3[0], half3};
            2'd1:    query_we = half3 ? 4'b1010 : 4'b0101;
            default: query_we = half3 ? 4'b0000 : 4'b1111;
        endcase
    genvar g;
    generate
        for (g = 0; g < 4; g = g + 1) begin : query_store
            scan_ram #(.WIDTH(128), .DEPTH(16)) ram (
                .clk(clk), .we(encode3 && query_we[g]), .waddr(raw3[4:1]), .wdata(encoded),
                .re(scan_fire && !scan_raw), .raddr(vector_beat), .rdata(query_q[g*128 +: 128])
            );
        end
    endgenerate

    // ---- Array and sorters -----------------------------------------------------
    logic [3:0] score_valid;
    logic [3:0][31:0] score;
    logic [3:0][19:0] score_id;
    logic array_busy, pop, clear, head_valid;
    logic [31:0] head_score;
    logic [19:0] head_id;
    scan_array array (
        .clk(clk), .rst_n(rst_n),
        .step(step_fire), .step_groups(step_groups), .step_last(step_final),
        .step_end(scan_fire ? beat_end : sub_end), .mode(mode),
        .step_mask(scan_fire ? beat_mask : sub_mask), .step_id(scan_fire ? scan_id : sub_id),
        .data(data_q), .query(query_q),
        .score_valid(score_valid), .score(score), .score_id(score_id), .busy(array_busy)
    );
    scan_topk sorters (
        .clk(clk), .rst_n(rst_n), .clear(clear),
        .in_valid(score_valid), .in_score(score), .in_id(score_id),
        .pop(pop), .head_valid(head_valid), .head_score(head_score), .head_id(head_id)
    );

    // ---- Sequencer ---------------------------------------------------------------
    logic lists_pass, closed, draining, drained_all, drain, last_pop, exhausted;
    logic [4:0] popped, quota;
    logic desc_valid, desc_last, flushing;
    logic [31:0] list_low;
    logic [58:0] late [0:7];
    logic [3:0] late_wr, late_rd;
    logic desc_late, desc_push;
    always_ff @(posedge clk)
        if (we_list && !cfg_addr[2]) list_low <= cfg_wdata;
    scan_ram #(.WIDTH(64), .DEPTH(512)) list_ram (
        .clk(clk), .we(we_list && cfg_addr[2]), .waddr(cfg_addr[11:3]),
        .wdata({cfg_wdata, list_low}),
        .re(pop && !lists_pass), .raddr(list_offset + head_id[8:0]), .rdata(list_q)
    );
    assign drained_all = !scan_active && scan_rd == job_wr && !sub_active && !array_busy;
    assign quota    = lists_pass ? results : {1'b0, probes};
    assign drain    = state == RUN && (draining || (drained_all && (!lists_pass || closed)));
    assign pop      = drain && head_valid && (!lists_pass || !result_valid || result_ready);
    assign last_pop = pop && popped + 5'd1 == quota;
    // One cycle after the final pop the next best head tells whether any remain.
    assign exhausted = drain && !head_valid && (!lists_pass || !result_valid || result_ready);
    assign clear    = last_pop || start_fire;
    assign desc_late = grouped && !look_hit[2];
    assign desc_push = desc_valid && list_q[35:20] != 0;
    // A probe needs two beats of one burst. Short queries may be only one
    // beat, so prefer a pair in the collection's centroid range. At a page
    // boundary skip the last beat if a pair fits in the following page.
    logic [19:0] probe_base;
    logic [15:0] probe_size;
    always_comb begin
        probe_base = query_base;
        probe_size = 16'd2;
        if (centroid_beats >= ((&centroid_base[3:0]) ? 9'd3 : 9'd2))
            probe_base = centroid_base + {19'd0, &centroid_base[3:0]};
        else if (query_beats >= ((&query_base[3:0]) ? 5'd3 : 5'd2))
            probe_base = query_base + {19'd0, &query_base[3:0]};
        else
            probe_size = 16'd1;
    end
    assign push = state == OPEN || state == CENTROIDS || state == PROBE || (desc_push && !desc_late) || flushing;
    always_comb begin
        push_job = {1'b0, list_q[57:0]};
        if (state == OPEN)
            push_job = {1'b1, 2'd0, 20'd0, 11'd0, query_beats, query_base};
        else if (state == PROBE)
            push_job = {1'b1, 2'd0, 20'd0, probe_size, probe_base};
        else if (state == CENTROIDS)
            push_job = {1'b0, 2'd0, 20'd0, 7'd0, centroid_beats, centroid_base};
        else if (flushing)
            push_job = late[late_rd[2:0]];
    end

    // The contract monitor. `ahead` counts the cycles until the reference server has
    // finished everything requested so far. It saturates, which can only make data
    // look later than it is.
    logic [15:0] now, lateness;
    logic [11:0] ahead;
    logic [12:0] ahead_next;
    logic [7:0][15:0] due;                   // Reference finish of each slot's next beat.
    assign lateness   = now - due[fill];
    assign ahead_next = {1'b0, ahead} + 13'(fetch_size) * 13'(rate) - 13'd1;
    always_ff @(posedge clk) begin
        now <= !rst_n ? 16'd0 : now + 16'd1;
        if (!rst_n || start_fire)
            ahead <= '0;
        else if (fetch_fire)
            ahead <= ahead_next[12] ? 12'hfff : ahead_next[11:0];
        else if (ahead != 0)
            ahead <= ahead - 12'd1;
        if (!rst_n || state == OPEN || state == PROBE) begin
            served <= 1'b0;
            max_late <= '0;
        end else if (stream_beat) begin
            served <= 1'b1;
            if (!lateness[15] && lateness > {4'd0, max_late})
                max_late <= |lateness[14:12] ? 12'hfff : lateness[11:0];
            due[fill] <= due[fill] + 16'(rate);
        end
        if (fetch_fire) due[alloc] <= now + 16'(ahead) + 16'(rate);
    end

    // The latency monitor times the raw query burst. Nothing else is in flight.
    logic timing_first, timing_gap;
    logic [4:0] live_gap;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            state <= IDLE;
            result_valid <= 1'b0; result_last <= 1'b0;
            status_valid <= 1'b0; status <= '0;
            latency_known <= 1'b0; seen_latency <= '0; seen_interval <= '0;
            timing_first <= 1'b0; timing_gap <= 1'b0;
            job_wr <= '0; draining <= 1'b0; desc_valid <= 1'b0; flushing <= 1'b0;
            lists_pass <= 1'b0; closed <= 1'b0; popped <= '0;
        end else begin
            if (status_read) status_valid <= 1'b0;
            if (result_ready) {result_valid, result_last} <= '0;
            if (push) job_wr <= job_wr + 4'd1;

            if (state == OPEN || state == PROBE) begin
                timing_first <= 1'b0; timing_gap <= 1'b0; live_latency <= '0;
                latency_known <= 1'b0; seen_interval <= '0;
            end
            if (fetch_fire && fetch_raw && !timing_first) begin
                timing_first <= 1'b1;
                live_latency <= 9'd1;
            end else if (timing_first && !timing_gap) begin
                if (mem_rsp_valid) begin
                    timing_gap <= 1'b1;
                    seen_latency <= live_latency[7:0];
                    latency_known <= !live_latency[8];
                end else if (!live_latency[8])
                    live_latency <= live_latency + 9'd1;
            end
            // Largest within-burst spacing of this query. Zero means no pair
            // was observed. Saturate one count ABOVE the largest legal limit.
            live_gap <= mem_rsp_valid ? 5'd1 : (live_gap[4] ? live_gap : live_gap + 5'd1);
            if (stream_beat && arrived[fill] != 0 && live_gap > seen_interval)
                seen_interval <= live_gap;

            case (state)
                IDLE: begin
                    if (session_fire && policy == 2'd2) state <= LOOKUP;
                    if (start_fire) begin
                        query_base <= cfg_wdata[19:0];
                        task_word <= start_task;
                        job_wr <= '0;
                        lists_pass <= 1'b0; closed <= 1'b0; draining <= 1'b0;
                        popped <= '0; late_wr <= '0; late_rd <= '0;
                        if (reject) begin
                            status_valid <= 1'b1;
                            status <= 32'h8000_0000;
                            if (query_ok) state <= PROBE;
                        end else
                            state <= OPEN;
                    end
                end
                LOOKUP: state <= IDLE;
                OPEN: state <= CENTROIDS;
                CENTROIDS: state <= RUN;
                // A refused query still measures the memory. Otherwise real-time work
                // could never start after reset or recover from a slow phase.
                PROBE: state <= SETTLE;
                SETTLE: if (drained_all) state <= IDLE;
                RUN: begin
                    if (drain) draining <= 1'b1;
                    if (pop) popped <= popped + 5'd1;
                    if (last_pop || exhausted) begin
                        draining <= 1'b0;
                        popped <= '0;
                        lists_pass <= 1'b1;
                        if (lists_pass) begin
                            state <= IDLE;
                            status_valid <= 1'b1;
                            status <= {1'b0, guard_ok, 6'd0, seen_interval[3:0], seen_latency,
                                       7'd0, popped + {4'd0, pop}};
                        end
                    end
                    if (pop && lists_pass) begin
                        result_valid <= 1'b1;
                        result_id <= head_id;
                        result_score <= head_score;
                    end
                    if (lists_pass && (last_pop || exhausted)) result_last <= 1'b1;
                end
                default: state <= IDLE;
            endcase

            desc_valid <= pop && !lists_pass;
            desc_last  <= last_pop && !lists_pass;
            if (desc_push && desc_late) begin
                late[late_wr[2:0]] <= {1'b0, list_q[57:0]};
                late_wr <= late_wr + 4'd1;
            end
            if (desc_valid && desc_last) begin
                if (late_wr != 0 || (desc_push && desc_late)) flushing <= 1'b1;
                else closed <= 1'b1;
            end
            if (flushing) begin
                late_rd <= late_rd + 4'd1;
                if (late_rd + 4'd1 == late_wr) begin
                    flushing <= 1'b0;
                    closed <= 1'b1;
                end
            end
        end
    end

    scan_residency residency (
        .clk(clk), .rst_n(rst_n),
        .look_page(look_page), .look_hit(look_hit), .look_frame(look_frame),
        .session(session_go), .sig(state == LOOKUP ? lookup_sig : cfg_wdata[11:8]),
        .pages(state == LOOKUP ? table_q[4:0] : direct_plan[4:0]),
        .query_start(start_fire), .abort(session_fire || start_fire),
        .engine_idle(idle), .background(background),
        .waiting(we_session || we_start), .learn(learn), .save(we_save), .quiet(quiet),
        .visit(fetch_active && fetch_entry && !fetch_raw && fetch_step),
        .visit_page(fetch_addr[19:4]), .visit_hit(fetch_hit),
        .tmpl_we(we_template), .tmpl_waddr(cfg_addr[10:2]),
        .tmpl_wdata(cfg_wdata[15:0]), .len_we(we_length),
        .req_valid(page_req_valid), .req_ready(mem_req_ready && idle),
        .req_page(page_req_page), .rsp_valid(mem_rsp_valid && idle),
        .fill_addr(page_fill_addr)
    );
endmodule
