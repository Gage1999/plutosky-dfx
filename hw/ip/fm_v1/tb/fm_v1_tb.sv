/*
 * Self-checking testbench for fm_v1
 * Runs the cases tb/fm_model.py writes: paced input, live register writes at
 * audio-sample boundaries, readouts at window ends.  Every audio word of
 * every frame is compared with the model's, and every header field checked.
 * Also checks the registers, a stalled output that drops frames, quiesce
 * with a frame on the output, invalid settings and the self-test; prints
 * PASS or stops at the first failure
 * Reads input.hex and expected.hex from the working directory, with
 * cases.svh and sizes.svh
 */

`timescale 1ns/100ps

module fm_v1_tb;

  localparam [15:0] MAGIC = 16'h000;
  localparam [15:0] ABI_VERSION = 16'h004;
  localparam [15:0] MODULE_ID = 16'h008;
  localparam [15:0] MODULE_VERSION = 16'h00C;
  localparam [15:0] BUILD_ID = 16'h010;
  localparam [15:0] CAPABILITIES = 16'h014;
  localparam [15:0] CONTROL = 16'h020;
  localparam [15:0] STATUS = 16'h024;
  localparam [15:0] FRAME_BYTES = 16'h028;
  localparam [15:0] ERROR_CODE = 16'h02C;
  localparam [15:0] SELFTEST_SIGNATURE = 16'h030;
  localparam [15:0] INPUT_BEATS_REG = 16'h040;
  localparam [15:0] FRAMES_OUT = 16'h048;
  localparam [15:0] FRAMES_DROPPED = 16'h050;
  localparam [15:0] SATURATED_FRAMES = 16'h058;
  localparam [15:0] EXT_VERSION = 16'h100;
  localparam [15:0] DECIMATION = 16'h104;
  localparam [15:0] TUNE_STEP = 16'h108;
  localparam [15:0] WIDTH = 16'h10C;
  localparam [15:0] DEEMPH_ALPHA = 16'h110;
  localparam [15:0] FRAME_SAMPLES = 16'h114;
  localparam [15:0] CHANNEL_POWER = 16'h118;
  localparam [15:0] FREQ_TOTAL = 16'h11C;
  localparam [15:0] MEASUREMENTS = 16'h124;
  localparam [15:0] SQUELCH_THRESHOLD = 16'h128;
  localparam [15:0] SQUELCH_HYSTERESIS = 16'h12C;
  localparam [15:0] SETTLING_HOLD = 16'h130;
  localparam [15:0] SWING_PEAK = 16'h134;

  localparam [31:0] STATUS_IDLE = 32'h01;
  localparam [31:0] STATUS_SELFTEST_BUSY = 32'h02;
  localparam [31:0] STATUS_SELFTEST_PASS = 32'h04;
  localparam [31:0] STATUS_ERROR = 32'h10;

  localparam [31:0] TEST_BUILD_ID = 32'hA52480F0;
  localparam integer SELFTEST_MAX_CYCLES = 1000000;
  // periods of the stall case during which the output is held, to drop frames and then hold one at quiesce
  localparam integer STALL_FROM = 60;
  localparam integer STALL_UNTIL = 160;
  localparam integer HOLD_FROM = 230;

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

  reg  [31:0] input_mem [0:INPUT_BEATS-1];
  reg  [35:0] expected_mem [0:EXPECTED_WORDS-1];

  // the case running
  integer     case_number = -1;
  integer     case_decimation = 64;
  integer     case_period = 640;
  integer     case_frame = 1920;
  integer     case_input = 0;
  integer     case_expected = 0;
  integer     case_spacing_a = 1;
  integer     case_spacing_b = 1;
  integer     case_output = 0;
  integer     periods_sent = 0;
  reg  [47:0] sample_index = 48'd0;
  reg         mark_discontinuity = 1'b0;
  reg         release_output = 1'b0;

  // output monitor
  integer     out_beat = 0;
  reg  [ 7:0] out_flags;
  integer     out_first = 0;
  reg         out_clipped = 1'b0;
  integer     frames_in_case = 0;
  integer     next_first = 0;
  integer     frames_total = 0;
  integer     frames_dropped_seen = 0;
  integer     words_checked = 0;
  integer     last_sample = 0;
  integer     beats_refused = 0;

  reg  [31:0] value;
  reg  [63:0] value64;
  integer     i;

  fm_v1 #(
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

  // sink: ready, random, or held during the stall case's windows
  always @(posedge clk) begin
    case (case_output)
      0: m_tready <= 1'b1;
      1: m_tready <= ($urandom % 3) != 0;
      default: m_tready <= release_output ||
                           !(((periods_sent >= STALL_FROM) && (periods_sent < STALL_UNTIL)) ||
                             (periods_sent >= HOLD_FROM));
    endcase
  end

  /* Check one output beat against the frame format and the model's audio words */
  task monitor_beat(input [63:0] data, input last);
    integer k;
    integer first_index;
    reg [35:0] want;
    begin
      if (out_beat == 0) begin
        check(data[31:0], 32'h594B5350, "header magic");
        check(data[55:32], 24'h200201, "header ABI and size");
        out_flags = data[63:56];
        check(out_flags & 8'hF8, 8'h10, "header flags: channels and reserved bits");
        check(out_flags[0], (frames_in_case == 0), "DISCONTINUITY flag");
      end else if (out_beat == 1) begin
        check(data[31:0], 32'h00060004, "header module and payload format");
        check(data[63:32], frames_in_case, "header sequence");
      end else if (out_beat == 2) begin
        check(data[63:48], 16'd0, "first_sample_index upper bits");
        first_index = data[31:0];
        if (((first_index + 1) % case_period) != 0) fail("first_sample_index not at an audio sample's last beat");
        out_first = (first_index + 1) / case_period - 1;
        if ((out_first % case_frame) != 0) fail("frame does not start on a frame boundary");
        if (out_first < next_first) fail("frame repeats or goes back");
        check(out_flags[1], (out_first != next_first), "FRAMES_DROPPED flag");
        if (out_first != next_first) frames_dropped_seen = frames_dropped_seen + 1;
        if (out_first + case_frame > last_sample) fail("frame beyond the case's audio");
        out_clipped = 1'b0;
      end else if (out_beat == 3) begin
        check(data[31:0], 4 * case_frame, "header payload_bytes");
        check(data[63:32], 10 * case_decimation * case_frame, "header input_samples_per_frame");
      end else begin
        for (k = 0; k < 2; k = k + 1) begin
          want = expected_mem[case_expected + out_first + 2 * (out_beat - 4) + k];
          if (data[32 * k +: 32] !== want[31:0]) begin
            $display("FAIL at %0t: case %0d audio sample %0d: got %08x, want %08x", $time, case_number,
                     out_first + 2 * (out_beat - 4) + k, data[32 * k +: 32], want[31:0]);
            $fatal(1);
          end
          out_clipped = out_clipped | want[32];
          words_checked = words_checked + 1;
        end
      end
      if (last != (out_beat == 4 + case_frame / 2 - 1)) fail("tlast not on the frame's last beat");
      if (last) begin
        check(out_flags[2], out_clipped, "SATURATED flag");
        frames_in_case = frames_in_case + 1;
        frames_total = frames_total + 1;
        next_first = out_first + case_frame;
        out_beat = 0;
      end else begin
        out_beat = out_beat + 1;
      end
    end
  endtask

  always @(posedge clk) begin
    if (m_tvalid && m_tready) begin
      monitor_beat(m_tdata, m_tlast);
    end
    // the ingress gate offers each beat for one cycle only
    if (s_tvalid && !s_tready) begin
      beats_refused <= beats_refused + 1;
    end
  end

  task read64(input [15:0] addr, output [63:0] data);
    reg [31:0] low;
    reg [31:0] high;
    begin
      bus.read(addr, low);
      bus.read(addr + 16'd4, high);
      data = {high, low};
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

  /* Configure and start a case; every live register back to its reset value, as the model starts */
  task begin_case(input integer number, input integer decimation, input [31:0] step, input integer frame,
                  input integer input_base, input integer expected_base, input integer spacing_a,
                  input integer spacing_b, input integer output_mode);
    begin
      case_number = number;
      case_decimation = decimation;
      case_period = 10 * decimation;
      case_frame = frame;
      case_input = input_base;
      case_expected = expected_base;
      case_spacing_a = spacing_a;
      case_spacing_b = spacing_b;
      case_output = output_mode;
      periods_sent = 0;
      frames_in_case = 0;
      next_first = 0;
      last_sample = 0;
      out_beat = 0;
      release_output = 1'b0;
      sample_index = 48'd0;
      bus.write(DECIMATION, decimation);
      bus.write(TUNE_STEP, step);
      bus.write(WIDTH, 32'd0);
      bus.write(DEEMPH_ALPHA, 32'd3542);
      bus.write(FRAME_SAMPLES, frame);
      bus.write(SQUELCH_THRESHOLD, 32'd0);
      bus.write(SQUELCH_HYSTERESIS, 32'd255);
      bus.write(SETTLING_HOLD, 32'd0);
      bus.read(FRAME_BYTES, value);
      check(value, 32 + 4 * frame, "FRAME_BYTES");
      mark_discontinuity = 1'b1;
      bus.write(CONTROL, 32'h1);
      wait_cycles(4);
      $display("case %0d: R = %0d, %0d samples per frame", number, decimation, frame);
    end
  endtask

  /* Offer count audio periods of input, one beat every spacing_a then spacing_b cycles; every beat must be taken */
  task send_periods(input integer count);
    integer k;
    integer total;
    integer base;
    reg [31:0] lanes;
    begin
      total = count * case_period;
      base = case_input + periods_sent * case_period;
      for (k = 0; k < total; k = k + 1) begin
        lanes = input_mem[base + k];
        s_tdata <= {32'd0, lanes};
        s_tuser <= {13'd0, 2'b01, mark_discontinuity, sample_index};
        s_tvalid <= 1'b1;
        mark_discontinuity = 1'b0;
        sample_index = sample_index + 48'd1;
        @(posedge clk);
        if (!s_tready) fail("an input beat was refused");
        s_tvalid <= 1'b0;
        if (((k % 2) == 0 ? case_spacing_a : case_spacing_b) > 1) begin
          wait_cycles(((k % 2) == 0 ? case_spacing_a : case_spacing_b) - 1);
        end
        if (((k + 1) % case_period) == 0) begin
          periods_sent = periods_sent + 1;
          last_sample = periods_sent;
        end
      end
    end
  endtask

  task write_live(input [15:0] addr, input [31:0] data);
    begin
      bus.write(addr, data);
    end
  endtask

  /* Readouts once the window that ended in the periods sent is processed, input paused */
  task check_readout(input [31:0] windows, input [15:0] power, input [63:0] total, input [31:0] swing);
    begin
      wait_cycles(4000);
      bus.read(MEASUREMENTS, value);
      check(value, windows, "MEASUREMENTS");
      bus.read(CHANNEL_POWER, value);
      check(value, power, "CHANNEL_POWER");
      read64(FREQ_TOTAL, value64);
      check(value64, total, "FREQ_TOTAL");
      bus.read(SWING_PEAK, value);
      check(value, swing, "SWING_PEAK");
      $display("  readouts after window %0d: power %0d, total %0d, swing %08x", windows, power, $signed(total),
               swing);
    end
  endtask

  /* Wait for the last whole frame, quiesce and check the case's result */
  task end_case(input integer periods);
    integer cycles;
    begin
      if (case_output == 2) begin
        // a frame is held on the output: quiesce must complete it and start no other
        cycles = 0;
        while (!m_tvalid) begin
          @(posedge clk);
          cycles = cycles + 1;
          if (cycles > 200000) fail("no frame held on the output for the quiesce test");
        end
        wait_cycles(20);
        bus.write(CONTROL, 32'h0);
        check(s_tready, 1'b0, "tready after quiesce");
        wait_cycles(40);
        bus.read(STATUS, value);
        check(value & STATUS_IDLE, 0, "STATUS.IDLE while a frame is held");
        i = frames_in_case;
        release_output = 1'b1;
        cycles = 0;
        while (frames_in_case == i) begin
          @(posedge clk);
          cycles = cycles + 1;
          if (cycles > 10000) fail("the held frame was not completed after quiesce");
        end
        wait_idle(200);
        wait_cycles(2000);
        check(frames_in_case, i + 1, "frames after the held one");
        read64(FRAMES_DROPPED, value64);
        if (value64 == 0) fail("FRAMES_DROPPED did not count");
        if (frames_dropped_seen == 0) fail("no frame carried FRAMES_DROPPED");
      end else begin
        cycles = 0;
        while (next_first < (periods / case_frame) * case_frame) begin
          @(posedge clk);
          cycles = cycles + 1;
          if (cycles > 100000) fail("the case's last frame did not arrive");
        end
        bus.write(CONTROL, 32'h0);
        wait_idle(200);
        check(frames_in_case, periods / case_frame, "frames in the case");
      end
      bus.read(STATUS, value);
      check(value & STATUS_ERROR, 0, "STATUS.ERROR after a case");
      $display("  %0d frames, %0d words checked so far", frames_in_case, words_checked);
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
      check(s_tready, 1'b0, "tready after an invalid configuration");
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
    check(value, 32'h102, "ABI_VERSION");
    bus.read(MODULE_ID, value);
    check(value, 32'h4, "MODULE_ID");
    bus.read(MODULE_VERSION, value);
    check(value, 32'h010000, "MODULE_VERSION");
    bus.read(BUILD_ID, value);
    check(value, TEST_BUILD_ID, "BUILD_ID");
    bus.read(CAPABILITIES, value);
    check(value, 32'h9, "CAPABILITIES");
    bus.read(EXT_VERSION, value);
    check(value, 32'h100, "EXT_VERSION");
    bus.read(DECIMATION, value);
    check(value, 32'd64, "DECIMATION reset value");
    bus.read(TUNE_STEP, value);
    check(value, 32'd0, "TUNE_STEP reset value");
    bus.read(WIDTH, value);
    check(value, 32'd0, "WIDTH reset value");
    bus.read(DEEMPH_ALPHA, value);
    check(value, 32'd3542, "DEEMPH_ALPHA reset value");
    bus.read(FRAME_SAMPLES, value);
    check(value, 32'd1920, "FRAME_SAMPLES reset value");
    bus.read(FRAME_BYTES, value);
    check(value, 32'd7712, "FRAME_BYTES reset value");
    bus.read(CHANNEL_POWER, value);
    check(value, 32'd0, "CHANNEL_POWER reset value");
    read64(FREQ_TOTAL, value64);
    check(value64, 64'd0, "FREQ_TOTAL reset value");
    bus.read(MEASUREMENTS, value);
    check(value, 32'd0, "MEASUREMENTS reset value");
    bus.read(SQUELCH_THRESHOLD, value);
    check(value, 32'd0, "SQUELCH_THRESHOLD reset value");
    bus.read(SQUELCH_HYSTERESIS, value);
    check(value, 32'd255, "SQUELCH_HYSTERESIS reset value");
    bus.read(SETTLING_HOLD, value);
    check(value, 32'd0, "SETTLING_HOLD reset value");
    bus.read(SWING_PEAK, value);
    check(value, 32'h7FFF8000, "SWING_PEAK reset value");
    bus.read(16'h138, value);
    check(value, 32'd0, "unused extension register");
    bus.read(STATUS, value);
    check(value, STATUS_IDLE, "STATUS after reset");

    check_selftest(SELFTEST_EXPECTED);

`include "cases.svh"

    check(beats_refused, 0, "input beats refused");
    read64(INPUT_BEATS_REG, value64);
    check(value64, INPUT_BEATS, "INPUT_BEATS");
    read64(FRAMES_OUT, value64);
    check(value64, frames_total, "FRAMES_OUT");
    read64(SATURATED_FRAMES, value64);
    if (value64 == 0) fail("SATURATED_FRAMES did not count");

    check_invalid(DECIMATION, 32'd4);
    check_invalid(DECIMATION, 32'd129);
    check_invalid(DECIMATION, 32'd261);
    check_invalid(WIDTH, 32'd1);
    check_invalid(FRAME_SAMPLES, 32'd44);
    check_invalid(FRAME_SAMPLES, 32'd2052);
    check_invalid(FRAME_SAMPLES, 32'd50);

    check(irq, 1'b0, "irq with IRQ_ENABLE at 0");
    $display("%0d frames, %0d audio words compared with the model", frames_total, words_checked);
    $display("PASS");
    $finish;
  end

endmodule
