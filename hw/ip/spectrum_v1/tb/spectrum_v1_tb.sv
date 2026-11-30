/*
 * Self-checking testbench for spectrum_v1
 * Paced input: every sample must be used, and every output row is compared
 * bit for bit with the integer model in spectrum_model.py.  Full-rate input:
 * the blocks the module takes and the rows it sends are logged to
 * fullrate.txt for the model to check after the run.  Also checks the
 * registers, the frame header, quiesce, a stalled output and the self-test;
 * prints PASS or stops at the first failure
 * Reads input.hex and expected.hex from the working directory; the model
 * writes them with cases.svh, fullrate.svh, counts.svh and sizes.svh
 */

`timescale 1ns/100ps

module spectrum_v1_tb;

  localparam [15:0] MAGIC = 16'h000;
  localparam [15:0] ABI_VERSION = 16'h004;
  localparam [15:0] MODULE_ID = 16'h008;
  localparam [15:0] CAPABILITIES = 16'h014;
  localparam [15:0] CONTROL = 16'h020;
  localparam [15:0] STATUS = 16'h024;
  localparam [15:0] FRAME_BYTES = 16'h028;
  localparam [15:0] ERROR_CODE = 16'h02C;
  localparam [15:0] SELFTEST_SIGNATURE = 16'h030;
  localparam [15:0] INPUT_BEATS = 16'h040;
  localparam [15:0] FRAMES_OUT = 16'h048;
  localparam [15:0] FRAMES_DROPPED = 16'h050;
  localparam [15:0] EXT_VERSION = 16'h100;
  localparam [15:0] FFT_LOG2 = 16'h104;
  localparam [15:0] AVG_LOG2 = 16'h108;
  localparam [15:0] ROW_PERIOD_US = 16'h10C;
  localparam [15:0] SAMPLES_USED = 16'h110;
  localparam [15:0] AVG_COUNT = 16'h118;

  localparam [31:0] STATUS_IDLE = 32'h01;
  localparam [31:0] STATUS_SELFTEST_BUSY = 32'h02;
  localparam [31:0] STATUS_SELFTEST_PASS = 32'h04;
  localparam [31:0] STATUS_ERROR = 32'h10;

  localparam [31:0] TEST_BUILD_ID = 32'h55BC08D0;
  // 10 cycles per microsecond: a 1000 us row period is 10000 cycles, longer than any frame
  localparam integer TEST_CLK_HZ = 10000000;
  localparam integer ROW_PERIOD = 1000;
  localparam integer ROW_PERIOD_CYCLES = 10000;
  localparam integer SELFTEST_MAX_CYCLES = 1000000;
  // cycles per paced input beat: more than the engine needs per sample at every N, so it is never behind
  localparam integer PACED_SPACING = 8;

  reg         clk = 1'b0;
  reg         resetn = 1'b0;

  reg  [63:0] s_tdata = 64'd0;
  reg  [63:0] s_tuser = 64'd0;
  reg         s_tvalid = 1'b0;
  wire        s_tready;
  wire [63:0] m_tdata;
  wire        m_tvalid;
  reg         m_tready = 1'b0;
  wire        m_tlast;

  wire [15:0] awaddr;
  wire        awvalid;
  wire        awready;
  wire [31:0] wdata;
  wire        wvalid;
  wire        wready;
  wire [ 1:0] bresp;
  wire        bvalid;
  wire        bready;
  wire [15:0] araddr;
  wire        arvalid;
  wire        arready;
  wire [31:0] rdata;
  wire [ 1:0] rresp;
  wire        rvalid;
  wire        rready;
  wire        irq;

`include "sizes.svh"

  reg  [23:0] input_mem [0:INPUT_BEATS_TOTAL-1];
  reg  [63:0] expected_mem [0:EXPECTED_WORDS_TOTAL-1];

  reg  [47:0] sample_index = 48'd0;
  reg         mark_discontinuity = 1'b0;
  integer     beats_refused = 0;

  // output side: 0 = always ready, 1 = random, 2 = stalled
  integer     sink_mode = 0;
  integer     beat = 0;
  integer     frames_seen = 0;
  reg  [63:0] header [0:3];
  reg  [63:0] payload [0:2047];
  integer     frame_beats = 0;

  reg  [31:0] value;
  integer     i;

  // full-rate monitor: input_mem offset and sample index of the beat on the bus
  integer     log_file;
  reg         full_rate = 1'b0;
  integer     bus_offset = 0;
  reg  [47:0] bus_index = 48'd0;
  integer     taken_offset = 0;
  integer     blocks_taken = 0;
  reg  [47:0] block_index [0:255];

  spectrum_v1 #(
    .BUILD_ID (TEST_BUILD_ID),
    .CLK_HZ (TEST_CLK_HZ)
  ) dut (
    .rm_clk (clk),
    .rm_resetn (resetn),
    .s_axis_tdata (s_tdata),
    .s_axis_tuser (s_tuser),
    .s_axis_tvalid (s_tvalid),
    .s_axis_tready (s_tready),
    .s_axis_tlast (1'b0),
    .m_axis_tdata (m_tdata),
    .m_axis_tvalid (m_tvalid),
    .m_axis_tready (m_tready),
    .m_axis_tlast (m_tlast),
    .s_axil_awaddr (awaddr),
    .s_axil_awvalid (awvalid),
    .s_axil_awready (awready),
    .s_axil_wdata (wdata),
    .s_axil_wstrb (4'hF),
    .s_axil_wvalid (wvalid),
    .s_axil_wready (wready),
    .s_axil_bresp (bresp),
    .s_axil_bvalid (bvalid),
    .s_axil_bready (bready),
    .s_axil_araddr (araddr),
    .s_axil_arvalid (arvalid),
    .s_axil_arready (arready),
    .s_axil_rdata (rdata),
    .s_axil_rresp (rresp),
    .s_axil_rvalid (rvalid),
    .s_axil_rready (rready),
    .irq (irq));

  axil_master_bfm #(.ADDR_WIDTH (16)) bus (
    .clk (clk),
    .awaddr (awaddr), .awvalid (awvalid), .awready (awready),
    .wdata (wdata), .wvalid (wvalid), .wready (wready),
    .bresp (bresp), .bvalid (bvalid), .bready (bready),
    .araddr (araddr), .arvalid (arvalid), .arready (arready),
    .rdata (rdata), .rresp (rresp), .rvalid (rvalid), .rready (rready));

  always #5 clk = ~clk;

  initial begin
    #2000000000;
    $display("FAIL: timeout");
    $fatal(1);
  end

  task fail(input [511:0] message);
    begin
      $display("FAIL at %0t: %0s", $time, message);
      $fatal(1);
    end
  endtask

  task check(input [63:0] got, input [63:0] want, input [511:0] message);
    begin
      if (got !== want) begin
        $display("FAIL at %0t: %0s: got %016x, want %016x", $time, message, got, want);
        $fatal(1);
      end
    end
  endtask

  task wait_cycles(input integer count);
    begin
      repeat (count) @(posedge clk);
    end
  endtask

  // sink
  always @(posedge clk) begin
    case (sink_mode)
      0: m_tready <= 1'b1;
      1: m_tready <= ($urandom % 3) != 0;
      default: m_tready <= 1'b0;
    endcase
  end

  always @(posedge clk) begin
    if (m_tvalid && m_tready) begin
      if (beat < 4) begin
        header[beat] <= m_tdata;
      end else if (beat < 2052) begin
        payload[beat - 4] <= m_tdata;
      end
      if (m_tlast) begin
        frame_beats <= beat + 1;
        frames_seen <= frames_seen + 1;
        beat <= 0;
      end else begin
        beat <= beat + 1;
      end
    end
    // the ingress gate offers each beat for one cycle only
    if (s_tvalid && !s_tready) begin
      beats_refused <= beats_refused + 1;
    end
  end

  // full rate: log where each block the module takes starts, and check it takes N beats in a row
  always @(posedge clk) begin
    if (full_rate && dut.sample_valid) begin
      if (dut.collect_index == 13'd0) begin
        $fdisplay(log_file, "block %0d", bus_offset);
        if (blocks_taken < 256) block_index[blocks_taken] <= bus_index;
        blocks_taken <= blocks_taken + 1;
      end else if (bus_offset != taken_offset + 1) begin
        $display("FAIL at %0t: a block skipped from input offset %0d to %0d", $time, taken_offset, bus_offset);
        $fatal(1);
      end
      taken_offset <= bus_offset;
    end
  end

  /* Offer count beats from input_mem, starting at offset; gap > 0 leaves random idle cycles between beats. */
  task send_block(input integer offset, input integer count, input integer gap);
    integer k;
    reg [23:0] sample;
    begin
      for (k = 0; k < count; k = k + 1) begin
        sample = input_mem[offset + k];
        s_tdata <= {16'hDEAD, 16'hBEEF, {4{sample[23]}}, sample[23:12], {4{sample[11]}}, sample[11:0]};
        s_tuser <= {13'd0, 2'b11, mark_discontinuity, sample_index};
        s_tvalid <= 1'b1;
        mark_discontinuity <= 1'b0;
        sample_index <= sample_index + 48'd1;
        @(posedge clk);
        if (gap > 0) begin
          s_tvalid <= 1'b0;
          wait_cycles($urandom % (gap + 1));
        end
      end
      s_tvalid <= 1'b0;
    end
  endtask

  /* Offer count beats from input_mem at offset, one every spacing cycles plus up to jitter more. */
  task send_paced(input integer offset, input integer count, input integer spacing, input integer jitter);
    integer k;
    reg [23:0] sample;
    begin
      for (k = 0; k < count; k = k + 1) begin
        sample = input_mem[offset + k];
        s_tdata <= {16'hDEAD, 16'hBEEF, {4{sample[23]}}, sample[23:12], {4{sample[11]}}, sample[11:0]};
        s_tuser <= {13'd0, 2'b11, mark_discontinuity, sample_index};
        s_tvalid <= 1'b1;
        bus_offset <= offset + k;
        bus_index <= sample_index;
        mark_discontinuity <= 1'b0;
        sample_index <= sample_index + 48'd1;
        @(posedge clk);
        s_tvalid <= 1'b0;
        wait_cycles(spacing - 1 + ((jitter > 0) ? $urandom % (jitter + 1) : 0));
      end
    end
  endtask

  task wait_frame(input integer frames_before, input integer max_cycles);
    integer cycles;
    begin
      cycles = 0;
      while (frames_seen == frames_before) begin
        @(posedge clk);
        cycles = cycles + 1;
        if (cycles > max_cycles) fail("no frame arrived");
      end
      @(posedge clk);
    end
  endtask

  task wait_idle(input integer max_cycles);
    integer cycles;
    begin
      cycles = 0;
      bus.read(STATUS, value);
      while ((value & STATUS_IDLE) == 0) begin
        cycles = cycles + 4;
        if (cycles > max_cycles) fail("module did not go idle");
        bus.read(STATUS, value);
      end
    end
  endtask

  task read64(input [15:0] addr, output [63:0] data);
    reg [31:0] low;
    reg [31:0] high;
    begin
      bus.read(addr, low);
      bus.read(addr + 16'd4, high);
      data = {high, low};
    end
  endtask

  /* Upper bound in cycles for one FFT, its power pass and the frame. */
  function integer compute_cycles(input integer log2n);
    begin
      compute_cycles = (1 << log2n) / 2 * (log2n + 4) + 21 * (log2n + 3) + 100;
    end
  endfunction

  task check_header(input integer log2n, input [31:0] frame_number, input [47:0] first_index,
                    input discontinuity, input dropped);
    begin
      check(header[0][31:0], 64'h594B5350, "frame magic");
      check(header[0][55:32], 64'h200101, "ABI version and header size");
      check(header[0][63:56], {58'd1, 2'b00, dropped, discontinuity}, "frame flags");
      check(header[1][15:0], 64'h0003, "module ID in the frame");
      check(header[1][31:16], 64'h0005, "payload format");
      check(header[1][63:32], frame_number, "frame sequence");
      check(header[2], first_index, "first sample index");
      check(header[3][31:0], 4 << log2n, "payload bytes");
      check(header[3][63:32], 64'd0, "input samples per frame");
      check(frame_beats, 4 + (1 << (log2n - 1)), "frame length in beats");
    end
  endtask

  /*
   * One configuration against the model: rows frames of avg_count blocks each, or 2^avg_log2 when
   * avg_count is 0, every beat of a row offered back to back at the paced rate; input beats from
   * input_mem at input_offset, rows expected at expected_offset
   */
  task run_case(input integer log2n, input integer avg_log2, input integer avg_count, input integer rows,
                input integer input_offset, input integer expected_offset);
    integer row;
    integer word;
    integer size;
    integer row_words;
    integer row_beats;
    integer offset;
    integer per_row;
    integer frames_before;
    reg [47:0] first_index;
    reg [63:0] counter;
    reg [63:0] used_before;
    reg [63:0] used_after;
    begin
      size = 1 << log2n;
      row_words = size / 2;
      per_row = (avg_count != 0) ? avg_count : 1 << avg_log2;
      row_beats = size * per_row;
      offset = input_offset;
      sink_mode = ((avg_log2 + avg_count) % 2 == 0) ? 0 : 1;
      beats_refused = 0;
      bus.write(FFT_LOG2, log2n);
      bus.write(AVG_LOG2, avg_log2);
      bus.write(AVG_COUNT, avg_count);
      bus.write(ROW_PERIOD_US, ROW_PERIOD);
      bus.read(FRAME_BYTES, value);
      check(value, 32 + 4 * size, "FRAME_BYTES");
      read64(FRAMES_OUT, counter);
      read64(SAMPLES_USED, used_before);
      frames_before = frames_seen;
      mark_discontinuity <= 1'b1;
      bus.write(CONTROL, 32'h1);
      wait_cycles(4);
      for (row = 0; row < rows; row = row + 1) begin
        first_index = sample_index;
        send_paced(offset, row_beats, PACED_SPACING, (log2n % 2 == 0) ? 0 : 3);
        offset = offset + row_beats;
        wait_frame(frames_before + row, 2 * compute_cycles(log2n) + 8 * size);
        check_header(log2n, row, first_index, row == 0, 1'b0);
        for (word = 0; word < row_words; word = word + 1) begin
          if (payload[word] !== expected_mem[expected_offset + row * row_words + word]) begin
            $display("FAIL at %0t: N=%0d avg=%0d row %0d word %0d (%0s): got %016x, want %016x", $time, size,
                     per_row, row, word, (word < row_words / 2) ? "average" : "peak", payload[word],
                     expected_mem[expected_offset + row * row_words + word]);
            $fatal(1);
          end
        end
        // by now the next row period has started and the module waits for samples
        wait_cycles(ROW_PERIOD_CYCLES + 200);
      end
      bus.write(CONTROL, 32'h0);
      wait_idle(200);
      check(beats_refused, 0, "input beats refused while running");
      check(frames_seen - frames_before, rows, "frames in the case");
      read64(FRAMES_OUT, value);
      check(value, counter[31:0] + rows, "FRAMES_OUT");
      read64(SAMPLES_USED, used_after);
      check(used_after - used_before, rows * row_beats, "SAMPLES_USED: every paced beat is used");
      $display("case N=%0d avg=%0d rows=%0d: ok, every sample used", size, per_row, rows);
    end
  endtask

  /*
   * Input faster than the module can use: beats from input_mem at input_offset, one every spacing
   * cycles, until rows frames have arrived.  Blocks taken and payload words go to the log for the model
   */
  task run_full_rate(input integer number, input integer log2n, input integer avg_log2, input integer avg_count,
                     input integer rows, input integer spacing, input integer input_offset,
                     input integer input_count);
    integer row;
    integer word;
    integer size;
    integer per_row;
    integer sent;
    integer frames_before;
    integer blocks_before;
    reg [63:0] used_before;
    reg [63:0] used_after;
    reg [63:0] beats_before;
    reg [63:0] beats_after;
    begin
      size = 1 << log2n;
      per_row = (avg_count != 0) ? avg_count : 1 << avg_log2;
      sink_mode = 0;
      beats_refused = 0;
      $fdisplay(log_file, "case %0d %0d %0d", number, log2n, per_row);
      bus.write(FFT_LOG2, log2n);
      bus.write(AVG_LOG2, avg_log2);
      bus.write(AVG_COUNT, avg_count);
      bus.write(ROW_PERIOD_US, ROW_PERIOD);
      read64(SAMPLES_USED, used_before);
      read64(INPUT_BEATS, beats_before);
      frames_before = frames_seen;
      blocks_taken = 0;
      blocks_before = 0;
      full_rate = 1'b1;
      bus.write(CONTROL, 32'h1);
      wait_cycles(4);
      sent = 0;
      row = 0;
      fork
        begin : sender
          while (sent < input_count) begin
            send_paced(input_offset + sent, 1, spacing, 0);
            sent = sent + 1;
          end
        end
        begin : receiver
          while (row < rows) begin
            wait_frame(frames_before + row, 4 * compute_cycles(log2n) * per_row + 4 * ROW_PERIOD_CYCLES);
            check(header[1][63:32], row, "full-rate frame sequence");
            check(header[2], block_index[blocks_before], "full-rate first sample index");
            check(frame_beats, 4 + (1 << (log2n - 1)), "full-rate frame length in beats");
            for (word = 0; word < size / 2; word = word + 1) begin
              $fdisplay(log_file, "word %016x", payload[word]);
            end
            blocks_before = blocks_before + per_row;
            row = row + 1;
          end
          disable sender;
        end
      join
      s_tvalid <= 1'b0;
      full_rate = 1'b0;
      bus.write(CONTROL, 32'h0);
      wait_idle(200 + 2 * size);
      check(beats_refused, 0, "input beats refused while running");
      read64(SAMPLES_USED, used_after);
      read64(INPUT_BEATS, beats_after);
      if (used_after - used_before < rows * size * per_row) fail("SAMPLES_USED below the rows sent");
      $display("full-rate case N=%0d avg=%0d, a beat every %0d cycles: %0d of %0d beats used (%0d %%)", size,
               per_row, spacing, used_after - used_before, beats_after - beats_before,
               100 * (used_after - used_before) / (beats_after - beats_before));
    end
  endtask

  task check_selftest(input [31:0] signature);
    integer cycles;
    begin
      bus.write(CONTROL, 32'h2);
      cycles = 0;
      bus.read(STATUS, value);
      while ((value & STATUS_SELFTEST_BUSY) != 0) begin
        wait_cycles(100);
        cycles = cycles + 100;
        if (cycles > SELFTEST_MAX_CYCLES) fail("self-test longer than 10 ms");
        bus.read(STATUS, value);
      end
      check(value & (STATUS_SELFTEST_PASS | STATUS_IDLE), STATUS_SELFTEST_PASS | STATUS_IDLE, "self-test result");
      bus.read(SELFTEST_SIGNATURE, value);
      check(value, signature, "self-test signature");
      $display("self-test: ok, signature %08x in under %0d cycles", value, cycles + 100);
    end
  endtask

  /* A run started with avg_count FFTs per row holds 256 x log2 of it, as the model's table gives, a few cycles on */
  task check_count_log(input integer avg_count, input integer expected);
    begin
      bus.write(FFT_LOG2, 32'd8);
      bus.write(AVG_COUNT, avg_count);
      bus.write(CONTROL, 32'h1);
      wait_cycles(8);
      bus.read(STATUS, value);
      check(value & STATUS_ERROR, 0, "STATUS.ERROR for a valid AVG_COUNT");
      check(dut.count_log, expected, "256 x log2 of the FFTs per row");
      bus.write(CONTROL, 32'h0);
      wait_idle(200);
    end
  endtask

  task reset_dut;
    begin
      resetn = 1'b0;
      wait_cycles(4);
      resetn = 1'b1;
      wait_cycles(2);
    end
  endtask

  task check_invalid(input [15:0] address, input [31:0] bad);
    begin
      reset_dut;
      bus.write(address, bad);
      bus.write(CONTROL, 32'h1);
      wait_cycles(4);
      bus.read(ERROR_CODE, value);
      check(value, 32'h1, "ERROR_CODE after an invalid configuration");
      bus.read(STATUS, value);
      check(value & (STATUS_ERROR | STATUS_IDLE), STATUS_ERROR | STATUS_IDLE, "STATUS after an invalid configuration");
      bus.write(CONTROL, 32'h0);
    end
  endtask

  initial begin
    $readmemh("input.hex", input_mem);
    $readmemh("expected.hex", expected_mem);
    reset_dut;

    bus.read(MAGIC, value);
    check(value, 32'h594B5350, "MAGIC");
    bus.read(ABI_VERSION, value);
    check(value, 32'h101, "ABI_VERSION");
    bus.read(MODULE_ID, value);
    check(value, 32'h3, "MODULE_ID");
    bus.read(CAPABILITIES, value);
    check(value, 32'h9, "CAPABILITIES");
    bus.read(EXT_VERSION, value);
    check(value, 32'h102, "EXT_VERSION");
    bus.read(FFT_LOG2, value);
    check(value, 32'd10, "FFT_LOG2 reset value");
    bus.read(AVG_LOG2, value);
    check(value, 32'd4, "AVG_LOG2 reset value");
    bus.read(AVG_COUNT, value);
    check(value, 32'd0, "AVG_COUNT reset value");
    bus.read(ROW_PERIOD_US, value);
    check(value, 32'd100000, "ROW_PERIOD_US reset value");
    bus.read(FRAME_BYTES, value);
    check(value, 32'd4128, "FRAME_BYTES reset value");
    bus.read(SAMPLES_USED, value);
    check(value, 32'd0, "SAMPLES_USED reset value");
    bus.read(16'h11C, value);
    check(value, 32'd0, "unused extension register");
    bus.read(STATUS, value);
    check(value, STATUS_IDLE, "STATUS after reset");

    // quiesce in the middle of an FFT: idle soon, no frame, and the next run is clean
    bus.write(FFT_LOG2, 32'd12);
    bus.write(AVG_LOG2, 32'd0);
    bus.write(ROW_PERIOD_US, ROW_PERIOD);
    bus.write(CONTROL, 32'h1);
    wait_cycles(4);
    send_block(0, 4096, 0);
    wait_cycles(9000);
    if ((dut.e_state != 4'd1) && (dut.e_state != 4'd2)) fail("quiesce test: the engine is not inside the FFT");
    bus.write(CONTROL, 32'h0);
    wait_idle(60);
    check(frames_seen, 0, "frames after a quiesce inside the FFT");
    check(s_tready, 1'b0, "tready after quiesce");

`include "cases.svh"

    log_file = $fopen("fullrate.txt", "w");
`include "fullrate.svh"
    $fclose(log_file);

`include "counts.svh"

    // quiesce while a frame is leaving: the frame is completed
    sink_mode = 0;
    bus.write(FFT_LOG2, 32'd8);
    bus.write(AVG_LOG2, 32'd0);
    bus.write(AVG_COUNT, 32'd0);
    bus.write(ROW_PERIOD_US, ROW_PERIOD);
    i = frames_seen;
    mark_discontinuity <= 1'b1;
    bus.write(CONTROL, 32'h1);
    wait_cycles(4);
    send_block(0, 256, 0);
    while (!m_tvalid) @(posedge clk);
    sink_mode = 2;
    wait_cycles(20);
    bus.write(CONTROL, 32'h0);
    wait_cycles(20);
    bus.read(STATUS, value);
    check(value & STATUS_IDLE, 0, "STATUS.IDLE while a frame is stalled");
    check(frames_seen, i, "frames while the output is stalled");
    sink_mode = 0;
    wait_frame(i, 400);
    check(frame_beats, 132, "length of the frame completed after quiesce");
    wait_idle(40);

    // output stalled for more than two row periods: the next frame says frames were dropped
    read64(FRAMES_DROPPED, value);
    check(value, 0, "FRAMES_DROPPED before the stall");
    i = frames_seen;
    mark_discontinuity <= 1'b1;
    bus.write(CONTROL, 32'h1);
    wait_cycles(4);
    send_block(0, 256, 0);
    while (!m_tvalid) @(posedge clk);
    sink_mode = 2;
    wait_cycles(3 * ROW_PERIOD_CYCLES);
    sink_mode = 0;
    wait_frame(i, 400);
    wait_cycles(50);
    send_block(0, 256, 0);
    wait_frame(i + 1, 2 * compute_cycles(8) + 2048);
    check(header[0][63:56], 8'h12, "flags of the frame after a stalled one");
    read64(FRAMES_DROPPED, value);
    if (value == 0) fail("FRAMES_DROPPED did not count");
    bus.write(CONTROL, 32'h0);
    wait_idle(200);

    check_invalid(FFT_LOG2, 32'd7);
    check_invalid(FFT_LOG2, 32'd13);
    check_invalid(AVG_LOG2, 32'd14);
    check_invalid(AVG_COUNT, 32'd65536);
    check_invalid(ROW_PERIOD_US, 32'd999);

    check(irq, 1'b0, "irq with IRQ_ENABLE at 0");
    $display("PASS");
    $finish;
  end

endmodule
