/*
 * Self-checking testbench for null_v1 and the common RM control block
 * Checks the ABI 1.0 register map, frame format, counters, quiesce,
 * self-test and interrupt behavior; prints PASS or stops at the first failure
 */

`timescale 1ns/100ps

module null_v1_tb;

  localparam [15:0] MAGIC = 16'h000;
  localparam [15:0] ABI_VERSION = 16'h004;
  localparam [15:0] MODULE_ID = 16'h008;
  localparam [15:0] MODULE_VERSION = 16'h00C;
  localparam [15:0] BUILD_ID = 16'h010;
  localparam [15:0] CAPABILITIES = 16'h014;
  localparam [15:0] SCRATCH = 16'h01C;
  localparam [15:0] CONTROL = 16'h020;
  localparam [15:0] STATUS = 16'h024;
  localparam [15:0] FRAME_BYTES = 16'h028;
  localparam [15:0] ERROR_CODE = 16'h02C;
  localparam [15:0] SELFTEST_SIGNATURE = 16'h030;
  localparam [15:0] INPUT_BEATS = 16'h040;
  localparam [15:0] FRAMES_OUT = 16'h048;
  localparam [15:0] FRAMES_DROPPED = 16'h050;
  localparam [15:0] SATURATED_FRAMES = 16'h058;
  localparam [15:0] IRQ_STATUS = 16'h080;
  localparam [15:0] IRQ_ENABLE = 16'h084;
  localparam [15:0] EXT_VERSION = 16'h100;
  localparam [15:0] FRAME_PERIOD_US = 16'h104;
  localparam [15:0] PAYLOAD_WORDS = 16'h108;

  localparam [31:0] STATUS_IDLE = 32'h01;
  localparam [31:0] STATUS_SELFTEST_BUSY = 32'h02;
  localparam [31:0] STATUS_SELFTEST_PASS = 32'h04;
  localparam [31:0] STATUS_ERROR = 32'h10;
  localparam [31:0] IRQ_IDLE_REACHED = 32'h1;
  localparam [31:0] IRQ_SELFTEST_DONE = 32'h2;
  localparam [31:0] IRQ_ERROR = 32'h4;
  localparam [31:0] IRQ_FRAMES_DROPPED = 32'h8;

  localparam [31:0] TEST_BUILD_ID = 32'h55BC08D0;
  localparam integer MAX_RESPONSE_CYCLES = 16;
  localparam integer CYCLES_PER_US = 100;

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

  reg  [15:0] awaddr = 16'd0;
  reg         awvalid = 1'b0;
  wire        awready;
  reg  [31:0] wdata = 32'd0;
  reg         wvalid = 1'b0;
  wire        wready;
  wire [ 1:0] bresp;
  wire        bvalid;
  reg         bready = 1'b0;
  reg  [15:0] araddr = 16'd0;
  reg         arvalid = 1'b0;
  wire        arready;
  wire [31:0] rdata;
  wire [ 1:0] rresp;
  wire        rvalid;
  reg         rready = 1'b0;
  wire        irq;

  // input side: stands in for the ingress gate, which drops instead of stalling
  reg         input_enable = 1'b0;
  integer     input_interval = 3;
  integer     input_phase = 0;
  reg  [47:0] sample_index = 48'd0;
  reg         mark_discontinuity = 1'b0;
  reg  [63:0] beats_accepted = 64'd0;
  reg  [63:0] beats_dropped = 64'd0;

  // output side: 0 = always ready, 1 = random, 2 = stalled
  integer     sink_mode = 0;
  integer     beat = 0;
  integer     expected_words = 0;
  reg  [31:0] expected_sequence = 32'd0;
  integer     frames_seen = 0;
  reg  [ 7:0] frame_flags = 8'd0;
  reg  [ 7:0] last_flags = 8'd0;
  reg  [63:0] last_first_sample_index = 64'd0;
  integer     frames_flagged_dropped = 0;
  integer     frames_flagged_discontinuity = 0;
  reg  [63:0] held_tdata = 64'd0;
  reg         held_tlast = 1'b0;
  reg         held = 1'b0;

  reg  [31:0] value;
  reg  [63:0] value64;
  integer     count;
  integer     i;

  null_v1 #(
    .BUILD_ID (TEST_BUILD_ID)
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

  always #5 clk = ~clk;

  initial begin
    #200000000;
    $display("FAIL: timeout");
    $fatal(1);
  end

  task fail(input [511:0] message);
    begin
      $display("FAIL at %0t: %0s", $time, message);
      $fatal(1);
    end
  endtask

  task check(input [31:0] got, input [31:0] want, input [511:0] message);
    begin
      if (got !== want) begin
        $display("FAIL at %0t: %0s: got %08x, want %08x", $time, message, got, want);
        $fatal(1);
      end
    end
  endtask

  /* AXI4-Lite write; w_delay cycles between the address and the data. */
  task axil_write_delayed(input [15:0] addr, input [31:0] data, input integer w_delay);
    integer cycles;
    reg     done;
    begin
      awaddr <= addr;
      awvalid <= 1'b1;
      wdata <= data;
      wvalid <= (w_delay == 0);
      bready <= 1'b1;
      cycles = 0;
      done = 1'b0;
      while (!done) begin
        @(posedge clk);
        cycles = cycles + 1;
        if (cycles == w_delay) wvalid <= 1'b1;
        if (awvalid && awready) awvalid <= 1'b0;
        if (wvalid && wready) wvalid <= 1'b0;
        if (bvalid && bready) begin
          done = 1'b1;
          bready <= 1'b0;
          if (bresp !== 2'b00) fail("write response not OKAY");
        end
      end
      if (cycles > MAX_RESPONSE_CYCLES + w_delay) fail("write response too slow");
    end
  endtask

  task axil_write(input [15:0] addr, input [31:0] data);
    begin
      axil_write_delayed(addr, data, 0);
    end
  endtask

  task axil_read(input [15:0] addr, output [31:0] data);
    integer cycles;
    reg     done;
    begin
      araddr <= addr;
      arvalid <= 1'b1;
      rready <= 1'b1;
      cycles = 0;
      done = 1'b0;
      while (!done) begin
        @(posedge clk);
        cycles = cycles + 1;
        if (arvalid && arready) arvalid <= 1'b0;
        if (rvalid && rready) begin
          done = 1'b1;
          rready <= 1'b0;
          data = rdata;
          if (rresp !== 2'b00) fail("read response not OKAY");
        end
      end
      if (cycles > MAX_RESPONSE_CYCLES) fail("read response too slow");
    end
  endtask

  task expect_reg(input [15:0] addr, input [31:0] want, input [511:0] message);
    reg [31:0] got;
    begin
      axil_read(addr, got);
      check(got, want, message);
    end
  endtask

  /* 64-bit counter read by the service rule: high, low, high, retry on mismatch. */
  task read_counter(input [15:0] addr, output [63:0] data);
    reg [31:0] high_first;
    reg [31:0] low;
    reg [31:0] high_second;
    begin
      high_second = 32'd0;
      high_first = 32'd1;
      while (high_first !== high_second) begin
        axil_read(addr + 16'd4, high_first);
        axil_read(addr, low);
        axil_read(addr + 16'd4, high_second);
      end
      data = {high_first, low};
    end
  endtask

  task wait_status(input [31:0] mask, input [31:0] want, input integer max_polls);
    integer    polls;
    reg [31:0] got;
    begin
      polls = 0;
      axil_read(STATUS, got);
      while ((got & mask) !== want) begin
        polls = polls + 1;
        if (polls > max_polls) fail("status wait timed out");
        axil_read(STATUS, got);
      end
    end
  endtask

  task wait_frames(input integer target);
    begin
      while (frames_seen < target) @(posedge clk);
    end
  endtask

  task apply_reset;
    begin
      resetn <= 1'b0;
      input_enable <= 1'b0;
      repeat (4) @(posedge clk);
      resetn <= 1'b1;
      repeat (2) @(posedge clk);
    end
  endtask

  task start_run(input [31:0] period_us, input [31:0] words);
    begin
      axil_write(FRAME_PERIOD_US, period_us);
      axil_write(PAYLOAD_WORDS, words);
      expected_words = words;
      expected_sequence = 32'd0;
      beat = 0;
      frames_seen = 0;
      frames_flagged_dropped = 0;
      frames_flagged_discontinuity = 0;
      axil_write(CONTROL, 32'h1);
    end
  endtask

  task stop_run;
    begin
      axil_write(CONTROL, 32'h0);
      wait_status(STATUS_IDLE, STATUS_IDLE, 20000);
    end
  endtask

  /* MISR over the self-test payload, written independently of the RTL. */
  function [31:0] selftest_model(input integer words);
    reg [31:0] signature;
    reg [63:0] word;
    integer    k;
    begin
      signature = 32'hFFFFFFFF;
      for (k = 0; k < words; k = k + 1) begin
        word = (64'hA5A55A5A << 32) | k;
        signature = (signature << 1) ^ (signature[31] ? 32'h04C11DB7 : 32'd0) ^
          word[63:32] ^ word[31:0];
      end
      selftest_model = signature;
    end
  endfunction

  always @(posedge clk) begin
    if (!resetn) begin
      s_tvalid <= 1'b0;
      input_phase <= 0;
    end else begin
      s_tvalid <= 1'b0;
      if (s_tvalid) begin
        if (s_tready) begin
          beats_accepted <= beats_accepted + 64'd1;
        end else begin
          beats_dropped <= beats_dropped + 64'd1;
          mark_discontinuity <= 1'b1;
        end
      end
      if (input_enable) begin
        if (input_phase >= input_interval - 1) begin
          input_phase <= 0;
          sample_index <= sample_index + 48'd1;
          // the gate offers a beat only when the RM can take it
          if (s_tready) begin
            s_tvalid <= 1'b1;
            s_tdata <= {4{sample_index[15:0]}};
            s_tuser <= {13'd0, 2'b11, mark_discontinuity, sample_index};
            mark_discontinuity <= 1'b0;
          end else begin
            beats_dropped <= beats_dropped + 64'd1;
            mark_discontinuity <= 1'b1;
          end
        end else begin
          input_phase <= input_phase + 1;
        end
      end
    end
  end

  always @(posedge clk) begin
    case (sink_mode)
      0: m_tready <= 1'b1;
      1: m_tready <= ($random & 3) != 0;
      default: m_tready <= 1'b0;
    endcase
  end

  always @(posedge clk) begin
    if (!resetn) begin
      held <= 1'b0;
      if (m_tvalid) fail("m_axis_tvalid high in reset");
      if (s_tready) fail("s_axis_tready high in reset");
      if (irq) fail("irq high in reset");
    end else begin
      if (!dut.run && s_tready) fail("s_axis_tready high while RUN is clear");
      if (held && (!m_tvalid || m_tdata !== held_tdata || m_tlast !== held_tlast)) begin
        fail("output changed while waiting for tready");
      end
      held <= m_tvalid && !m_tready;
      held_tdata <= m_tdata;
      held_tlast <= m_tlast;

      if (m_tvalid && m_tready) begin
        case (beat)
          0: begin
            check(m_tdata[31:0], 32'h594B5350, "header magic");
            check({24'd0, m_tdata[39:32]}, 32'd1, "header abi_major");
            check({24'd0, m_tdata[47:40]}, 32'd0, "header abi_minor");
            check({24'd0, m_tdata[55:48]}, 32'd32, "header header_bytes");
            check({24'd0, m_tdata[63:56] & 8'hFC}, 32'd0, "header reserved flags");
            frame_flags <= m_tdata[63:56];
          end
          1: begin
            check({16'd0, m_tdata[15:0]}, 32'h0001, "header module_id");
            check({16'd0, m_tdata[31:16]}, 32'h0001, "header payload_format");
            check(m_tdata[63:32], expected_sequence, "header sequence");
          end
          2: begin
            check({16'd0, m_tdata[63:48]}, 32'd0, "header first_sample_index upper bits");
            if (m_tdata < last_first_sample_index && expected_sequence != 32'd0) begin
              fail("first_sample_index went backwards");
            end
            if (m_tdata[47:0] > sample_index) fail("first_sample_index ahead of the input");
            last_first_sample_index <= m_tdata;
          end
          3: begin
            check(m_tdata[31:0], expected_words * 8, "header payload_bytes");
            check(m_tdata[63:32], 32'd0, "header input_samples_per_frame");
          end
          default: begin
            check(m_tdata[63:32], expected_sequence, "payload sequence");
            check(m_tdata[31:0], beat - 4, "payload word index");
          end
        endcase
        if (m_tlast !== (beat == expected_words + 3)) fail("tlast off the frame boundary");
        if (m_tlast) begin
          beat <= 0;
          expected_sequence <= expected_sequence + 32'd1;
          frames_seen <= frames_seen + 1;
          last_flags <= frame_flags;
          if (frame_flags[1]) frames_flagged_dropped <= frames_flagged_dropped + 1;
          if (frame_flags[0]) frames_flagged_discontinuity <= frames_flagged_discontinuity + 1;
        end else begin
          beat <= beat + 1;
        end
      end
    end
  end

  initial begin
    apply_reset;

    $display("identity and reset values");
    expect_reg(MAGIC, 32'h594B5350, "MAGIC");
    expect_reg(ABI_VERSION, 32'h00000100, "ABI_VERSION");
    expect_reg(MODULE_ID, 32'h00000001, "MODULE_ID");
    expect_reg(MODULE_VERSION, 32'h00010000, "MODULE_VERSION");
    expect_reg(BUILD_ID, TEST_BUILD_ID, "BUILD_ID");
    expect_reg(CAPABILITIES, 32'h0000000F, "CAPABILITIES");
    expect_reg(CONTROL, 32'd0, "CONTROL reset");
    expect_reg(STATUS, STATUS_IDLE, "STATUS reset");
    expect_reg(FRAME_BYTES, 32'd4096, "FRAME_BYTES reset");
    expect_reg(ERROR_CODE, 32'd0, "ERROR_CODE reset");
    expect_reg(SELFTEST_SIGNATURE, 32'd0, "SELFTEST_SIGNATURE reset");
    expect_reg(IRQ_STATUS, 32'd0, "IRQ_STATUS reset");
    expect_reg(IRQ_ENABLE, 32'd0, "IRQ_ENABLE reset");
    expect_reg(EXT_VERSION, 32'h00000100, "EXT_VERSION");
    expect_reg(FRAME_PERIOD_US, 32'd100000, "FRAME_PERIOD_US reset");
    expect_reg(PAYLOAD_WORDS, 32'd508, "PAYLOAD_WORDS reset");
    for (i = 0; i < 8; i = i + 1) begin
      expect_reg(INPUT_BEATS + 4 * i, 32'd0, "counter reset");
    end

    $display("reserved space, read-only registers and aliasing");
    for (i = 16'h018; i < 16'h100; i = i + 4) begin
      if (i == 16'h018 || (i >= 16'h034 && i <= 16'h03C) || (i >= 16'h060 && i <= 16'h07C) ||
          i >= 16'h088) begin
        axil_write(i, 32'hFFFFFFFF);
        expect_reg(i, 32'd0, "reserved common register");
      end
    end
    for (i = 16'h10C; i < 16'h1000; i = i + 16'h0F4) begin
      axil_write(i, 32'hFFFFFFFF);
      expect_reg(i, 32'd0, "reserved extension register");
    end
    for (i = 16'h1000; i < 17'h10000; i = i + 16'h1000) begin
      axil_write(i, 32'hFFFFFFFF);
      axil_write(i + 16'h01C, 32'hFFFFFFFF);
      axil_write(i + 16'h104, 32'hFFFFFFFF);
      expect_reg(i, 32'd0, "upper offset aliases MAGIC");
      expect_reg(i + 16'h01C, 32'd0, "upper offset aliases SCRATCH");
      expect_reg(i + 16'h104, 32'd0, "upper offset aliases the extension");
    end
    expect_reg(16'hFFFC, 32'd0, "last word of the window");
    axil_write(MAGIC, 32'd0);
    axil_write(STATUS, 32'd0);
    axil_write(FRAME_BYTES, 32'd0);
    axil_write(EXT_VERSION, 32'd0);
    expect_reg(MAGIC, 32'h594B5350, "MAGIC after write");
    expect_reg(STATUS, STATUS_IDLE, "STATUS after write");
    expect_reg(FRAME_BYTES, 32'd4096, "FRAME_BYTES after write");
    expect_reg(EXT_VERSION, 32'h00000100, "EXT_VERSION after write");
    expect_reg(SCRATCH, 32'd0, "SCRATCH untouched by upper writes");
    expect_reg(FRAME_PERIOD_US, 32'd100000, "FRAME_PERIOD_US untouched by upper writes");

    $display("scratch, extension registers and split address/data writes");
    axil_write(SCRATCH, 32'hDEADBEEF);
    expect_reg(SCRATCH, 32'hDEADBEEF, "SCRATCH");
    axil_write_delayed(SCRATCH, 32'h12345678, 5);
    expect_reg(SCRATCH, 32'h12345678, "SCRATCH after delayed data");
    axil_write(PAYLOAD_WORDS, 32'hFFFF0010);
    expect_reg(PAYLOAD_WORDS, 32'h00000010, "PAYLOAD_WORDS reserved bits");
    expect_reg(FRAME_BYTES, 32'd160, "FRAME_BYTES follows PAYLOAD_WORDS");
    axil_write(PAYLOAD_WORDS, 32'd8188);
    expect_reg(FRAME_BYTES, 32'd65536, "FRAME_BYTES at the maximum");
    axil_write(IRQ_ENABLE, 32'hFFFFFFFF);
    expect_reg(IRQ_ENABLE, 32'hFFFF000F, "IRQ_ENABLE reserved bits");
    axil_write(IRQ_ENABLE, 32'd0);

    $display("self-test");
    axil_write(CONTROL, 32'h2);
    expect_reg(CONTROL, 32'd0, "SELFTEST_START reads 0");
    axil_read(STATUS, value);
    if ((value & STATUS_SELFTEST_BUSY) == 0) fail("SELFTEST_BUSY not set");
    wait_status(STATUS_SELFTEST_BUSY, 32'd0, 1000);
    expect_reg(STATUS, STATUS_IDLE | STATUS_SELFTEST_PASS, "STATUS after self-test");
    expect_reg(SELFTEST_SIGNATURE, selftest_model(256), "SELFTEST_SIGNATURE");
    expect_reg(IRQ_STATUS, IRQ_SELFTEST_DONE, "IRQ_STATUS after self-test");
    axil_write(IRQ_STATUS, IRQ_SELFTEST_DONE);
    expect_reg(IRQ_STATUS, 32'd0, "IRQ_STATUS cleared");
    if (frames_seen != 0 || m_tvalid) fail("self-test drove the output stream");

    $display("run: frames, counters and discontinuity");
    sink_mode = 1;
    input_enable <= 1'b1;
    start_run(32'd20, 32'd8);
    wait_frames(20);
    stop_run;
    if (frames_flagged_discontinuity != 1) fail("expected one DISCONTINUITY frame after start");
    if (frames_flagged_dropped != 0) fail("unexpected FRAMES_DROPPED flag");
    read_counter(INPUT_BEATS, value64);
    if (value64 !== beats_accepted || value64 == 64'd0) fail("INPUT_BEATS mismatch");
    read_counter(FRAMES_OUT, value64);
    if (value64 !== frames_seen) fail("FRAMES_OUT mismatch");
    read_counter(FRAMES_DROPPED, value64);
    if (value64 !== 64'd0) fail("FRAMES_DROPPED nonzero");
    read_counter(SATURATED_FRAMES, value64);
    if (value64 !== 64'd0) fail("SATURATED_FRAMES nonzero");
    expect_reg(IRQ_STATUS, IRQ_IDLE_REACHED, "IRQ_STATUS after quiesce");
    axil_write(IRQ_STATUS, IRQ_IDLE_REACHED);

    $display("frame rate follows FRAME_PERIOD_US");
    sink_mode = 0;
    start_run(32'd50, 32'd4);
    wait_frames(1);
    count = 0;
    while (frames_seen < 11) begin
      @(posedge clk);
      count = count + 1;
    end
    if (count < 10 * 50 * CYCLES_PER_US - 10 || count > 10 * 50 * CYCLES_PER_US + 10) begin
      fail("frame period wrong");
    end
    stop_run;
    axil_write(IRQ_STATUS, IRQ_IDLE_REACHED);

    $display("stalled output: frames are skipped whole and flagged");
    start_run(32'd20, 32'd8);
    wait_frames(2);
    sink_mode = 2;
    repeat (5 * 20 * CYCLES_PER_US) @(posedge clk);
    count = frames_seen;
    read_counter(FRAMES_DROPPED, value64);
    if (value64 < 64'd3 || value64 > 64'd5) fail("FRAMES_DROPPED count out of range");
    sink_mode = 0;
    wait_frames(count + 4);
    if (frames_flagged_dropped != 1) fail("FRAMES_DROPPED flag not on exactly one frame");
    axil_read(IRQ_STATUS, value);
    if ((value & IRQ_FRAMES_DROPPED) == 0) fail("IRQ_STATUS.FRAMES_DROPPED not set");
    read_counter(FRAMES_DROPPED, value64);
    count = value64[31:0];
    stop_run;
    read_counter(FRAMES_DROPPED, value64);
    if (value64[31:0] !== count) fail("FRAMES_DROPPED moved with no stall");
    axil_write(IRQ_STATUS, 32'hFFFFFFFF);
    expect_reg(IRQ_STATUS, 32'd0, "IRQ_STATUS cleared after the stall test");

    $display("quiesce mid-frame, interrupt line");
    axil_write(IRQ_ENABLE, IRQ_IDLE_REACHED);
    sink_mode = 1;
    start_run(32'd1000, 32'd200);
    while (beat < 50) @(posedge clk);
    if (irq) fail("irq high before quiesce");
    count = frames_seen;
    axil_write(CONTROL, 32'h0);
    axil_read(STATUS, value);
    if ((value & STATUS_IDLE) != 0) fail("IDLE set with a frame in progress");
    wait_status(STATUS_IDLE, STATUS_IDLE, 20000);
    if (frames_seen != count + 1 || beat != 0) fail("frame in progress was not completed");
    repeat (2) @(posedge clk);
    if (!irq) fail("irq low after IDLE_REACHED");
    repeat (2 * 1000 * CYCLES_PER_US) @(posedge clk);
    if (frames_seen != count + 1 || m_tvalid) fail("frame started after quiesce");
    read_counter(INPUT_BEATS, value64);
    if (value64 !== beats_accepted) fail("INPUT_BEATS mismatch after quiesce");
    if (beats_dropped == 64'd0) fail("input was never refused while idle");
    axil_write(IRQ_STATUS, IRQ_IDLE_REACHED);
    repeat (2) @(posedge clk);
    if (irq) fail("irq high after the cause was cleared");
    axil_write(IRQ_ENABLE, 32'd0);

    $display("restart keeps counters and restarts the sequence");
    read_counter(FRAMES_OUT, value64);
    count = value64[31:0];
    sink_mode = 0;
    start_run(32'd20, 32'd8);
    wait_frames(3);
    stop_run;
    read_counter(FRAMES_OUT, value64);
    if (value64[31:0] !== count + frames_seen) fail("FRAMES_OUT did not accumulate");

    $display("self-test refused while RUN is set");
    axil_write(IRQ_STATUS, 32'hFFFFFFFF);
    start_run(32'd20, 32'd8);
    axil_write(CONTROL, 32'h3);
    expect_reg(STATUS, 32'h4, "STATUS with RUN set: not idle, earlier pass kept");
    stop_run;
    axil_read(IRQ_STATUS, value);
    if ((value & IRQ_SELFTEST_DONE) != 0) fail("self-test ran while RUN was set");

    $display("invalid configuration");
    axil_write(IRQ_STATUS, 32'hFFFFFFFF);
    start_run(32'd20, 32'd0);
    repeat (4) @(posedge clk);
    expect_reg(STATUS, STATUS_IDLE | STATUS_ERROR | STATUS_SELFTEST_PASS, "STATUS after bad config");
    expect_reg(ERROR_CODE, 32'h0001, "ERROR_CODE after bad config");
    expect_reg(IRQ_STATUS, IRQ_ERROR, "IRQ_STATUS after bad config");
    axil_write(CONTROL, 32'h0);
    start_run(32'd0, 32'd8);
    repeat (40) @(posedge clk);
    expect_reg(STATUS, STATUS_IDLE | STATUS_ERROR | STATUS_SELFTEST_PASS, "STATUS with a zero period");
    axil_write(CONTROL, 32'h0);
    start_run(32'd20, 32'd8189);
    repeat (40) @(posedge clk);
    expect_reg(STATUS, STATUS_IDLE | STATUS_ERROR | STATUS_SELFTEST_PASS, "STATUS with an oversize frame");
    if (frames_seen != 0 || m_tvalid) fail("frames emitted from an invalid configuration");
    axil_write(CONTROL, 32'h0);

    $display("reset returns every register to its reset value");
    axil_write(SCRATCH, 32'hCAFEF00D);
    apply_reset;
    expect_reg(STATUS, STATUS_IDLE, "STATUS after reset");
    expect_reg(ERROR_CODE, 32'd0, "ERROR_CODE after reset");
    expect_reg(SCRATCH, 32'd0, "SCRATCH after reset");
    expect_reg(IRQ_STATUS, 32'd0, "IRQ_STATUS after reset");
    expect_reg(PAYLOAD_WORDS, 32'd508, "PAYLOAD_WORDS after reset");
    read_counter(INPUT_BEATS, value64);
    if (value64 !== 64'd0) fail("INPUT_BEATS after reset");
    read_counter(FRAMES_OUT, value64);
    if (value64 !== 64'd0) fail("FRAMES_OUT after reset");

    $display("largest frame");
    sink_mode = 0;
    start_run(32'd100000, 32'd8188);
    wait_frames(1);
    stop_run;

    $display("PASS");
    $finish;
  end

endmodule
