/*
 * Self-checking testbench for spectrum_v1
 * Compares every output row bit for bit with the integer model in
 * spectrum_model.py, and checks the registers, the frame header, quiesce,
 * a stalled output and the self-test; prints PASS or stops at the first failure
 * Reads input.hex and expected.hex from the working directory; the model
 * writes them with cases.svh and sizes.svh
 */

`timescale 1ns/100ps

module spectrum_v1_tb;

  localparam [15:0] MAGIC = 16'h000;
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
  reg  [63:0] payload [0:1023];
  integer     frame_beats = 0;

  reg  [31:0] value;
  reg  [31:0] sequence_expected;
  integer     i;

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
      end else if (beat < 1028) begin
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

  /* Offer count beats of noise that the module must ignore. */
  task send_junk(input integer count);
    integer k;
    begin
      for (k = 0; k < count; k = k + 1) begin
        s_tdata <= {$urandom, $urandom};
        s_tuser <= {13'd0, 2'b11, 1'b0, sample_index};
        s_tvalid <= 1'b1;
        sample_index <= sample_index + 48'd1;
        @(posedge clk);
      end
      s_tvalid <= 1'b0;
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

  /* Upper bound in cycles for one FFT and its power pass. */
  function integer compute_cycles(input integer log2n);
    begin
      compute_cycles = (1 << log2n) * (log2n + 1) + 21 * (log2n + 3) + 100;
    end
  endfunction

  task check_header(input integer log2n, input [31:0] frame_number, input [47:0] first_index,
                    input discontinuity, input dropped);
    begin
      check(header[0][31:0], 64'h594B5350, "frame magic");
      check(header[0][55:32], 64'h200001, "ABI version and header size");
      check(header[0][63:56], {58'd1, 2'b00, dropped, discontinuity}, "frame flags");
      check(header[1][15:0], 64'h0003, "module ID in the frame");
      check(header[1][31:16], 64'h0003, "payload format");
      check(header[1][63:32], frame_number, "frame sequence");
      check(header[2], first_index, "first sample index");
      check(header[3][31:0], 2 << log2n, "payload bytes");
      check(header[3][63:32], 64'd0, "input samples per frame");
      check(frame_beats, 4 + (1 << (log2n - 2)), "frame length in beats");
    end
  endtask

  /*
   * One configuration against the model: rows frames of 2^avg_log2 blocks each,
   * input beats from input_mem at input_offset, rows expected at expected_offset
   */
  task run_case(input integer log2n, input integer avg_log2, input integer rows,
                input integer input_offset, input integer expected_offset);
    integer row;
    integer block;
    integer word;
    integer size;
    integer offset;
    integer frames_before;
    integer gap;
    reg [47:0] first_index;
    reg [63:0] counter;
    begin
      size = 1 << log2n;
      offset = input_offset;
      gap = (log2n % 2 == 0) ? 0 : 2;
      sink_mode = (avg_log2 % 2 == 0) ? 0 : 1;
      beats_refused = 0;
      bus.write(FFT_LOG2, log2n);
      bus.write(AVG_LOG2, avg_log2);
      bus.write(ROW_PERIOD_US, ROW_PERIOD);
      bus.read(FRAME_BYTES, value);
      check(value, 32 + 2 * size, "FRAME_BYTES");
      read64(FRAMES_OUT, counter);
      frames_before = frames_seen;
      mark_discontinuity <= 1'b1;
      bus.write(CONTROL, 32'h1);
      wait_cycles(4);
      for (row = 0; row < rows; row = row + 1) begin
        first_index = sample_index;
        for (block = 0; block < (1 << avg_log2); block = block + 1) begin
          send_block(offset, size, gap);
          offset = offset + size;
          if (block < (1 << avg_log2) - 1) begin
            // beats during the FFT are accepted and not used
            send_junk(size * log2n - 16);
            wait_cycles(compute_cycles(log2n) - (size * log2n - 16));
          end
        end
        wait_frame(frames_before + row, 2 * compute_cycles(log2n) + 8 * size);
        check_header(log2n, row, first_index, row == 0, 1'b0);
        for (word = 0; word < size / 4; word = word + 1) begin
          if (payload[word] !== expected_mem[expected_offset + row * (size / 4) + word]) begin
            $display("FAIL at %0t: N=%0d avg=%0d row %0d word %0d: got %016x, want %016x", $time, size,
                     1 << avg_log2, row, word, payload[word],
                     expected_mem[expected_offset + row * (size / 4) + word]);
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
      $display("case N=%0d avg=%0d rows=%0d: ok", size, 1 << avg_log2, rows);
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
      bus.write(CONTROL, 32'h0);
    end
  endtask

  initial begin
    $readmemh("input.hex", input_mem);
    $readmemh("expected.hex", expected_mem);
    reset_dut;

    bus.read(MAGIC, value);
    check(value, 32'h594B5350, "MAGIC");
    bus.read(MODULE_ID, value);
    check(value, 32'h3, "MODULE_ID");
    bus.read(CAPABILITIES, value);
    check(value, 32'h9, "CAPABILITIES");
    bus.read(EXT_VERSION, value);
    check(value, 32'h100, "EXT_VERSION");
    bus.read(FFT_LOG2, value);
    check(value, 32'd10, "FFT_LOG2 reset value");
    bus.read(AVG_LOG2, value);
    check(value, 32'd4, "AVG_LOG2 reset value");
    bus.read(ROW_PERIOD_US, value);
    check(value, 32'd100000, "ROW_PERIOD_US reset value");
    bus.read(FRAME_BYTES, value);
    check(value, 32'd2080, "FRAME_BYTES reset value");
    bus.read(16'h110, value);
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
    bus.write(CONTROL, 32'h0);
    wait_idle(60);
    check(frames_seen, 0, "frames after a quiesce inside the FFT");
    check(s_tready, 1'b0, "tready after quiesce");

`include "cases.svh"

    // quiesce while a frame is leaving: the frame is completed
    sink_mode = 0;
    bus.write(FFT_LOG2, 32'd8);
    bus.write(AVG_LOG2, 32'd0);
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
    check(frame_beats, 68, "length of the frame completed after quiesce");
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
    check_invalid(AVG_LOG2, 32'd11);
    check_invalid(ROW_PERIOD_US, 32'd999);

    check(irq, 1'b0, "irq with IRQ_ENABLE at 0");
    $display("PASS");
    $finish;
  end

endmodule
