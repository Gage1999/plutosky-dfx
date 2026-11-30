/*
 * Self-checking testbench for the spectrum in the static design
 * Two shells read one sample stream: one feeds spectrum_static, the other
 * stands for the partition; every row is compared bit for bit with the
 * integer model while the partition's stream is checked beat for beat
 * Reads input.hex and expected.hex from the working directory; the model
 * writes them with cases.svh and sizes.svh; prints PASS or stops at the first failure
 */

`timescale 1ns/100ps

module spectrum_static_tb;

  localparam [15:0] SH_VERSION = 16'h004;
  localparam [15:0] SH_CONTROL = 16'h010;
  localparam [15:0] SH_STATUS = 16'h014;
  localparam [15:0] SH_EGRESS_FRAME_BYTES = 16'h018;
  localparam [15:0] SH_INGRESS_BEATS = 16'h040;
  localparam [15:0] SH_INGRESS_DROPPED = 16'h048;
  localparam [15:0] SH_EGRESS_FRAMES = 16'h050;
  localparam [15:0] SH_EGRESS_FRAMING_ERRORS = 16'h064;

  localparam [31:0] CTL_INGRESS_OPEN = 32'h01;
  localparam [31:0] CTL_EGRESS_OPEN = 32'h02;
  localparam [31:0] CTL_RM_RESET = 32'h04;
  localparam [31:0] CTL_RX1 = 32'h10;
  localparam [31:0] CTL_BOTH_CHANNELS = 32'h30;

  localparam [31:0] ST_INGRESS_ACTIVE = 32'h01;
  localparam [31:0] ST_DECOUPLED = 32'h04;
  localparam [31:0] ST_RM_IN_RESET = 32'h10;
  localparam [31:0] ST_EGRESS_FAULT = 32'h20;

  localparam [15:0] MAGIC = 16'h000;
  localparam [15:0] MODULE_ID = 16'h008;
  localparam [15:0] CONTROL = 16'h020;
  localparam [15:0] STATUS = 16'h024;
  localparam [15:0] FRAME_BYTES = 16'h028;
  localparam [15:0] SELFTEST_SIGNATURE = 16'h030;
  localparam [15:0] FRAMES_OUT = 16'h048;
  localparam [15:0] FFT_LOG2 = 16'h104;
  localparam [15:0] AVG_LOG2 = 16'h108;
  localparam [15:0] AVG_COUNT = 16'h118;
  localparam [15:0] ROW_PERIOD_US = 16'h10C;
  localparam [15:0] SAMPLES_USED = 16'h110;

  localparam [31:0] STATUS_IDLE = 32'h01;
  localparam [31:0] STATUS_SELFTEST_BUSY = 32'h02;
  localparam [31:0] STATUS_SELFTEST_PASS = 32'h04;

  localparam [31:0] TEST_BUILD_ID = 32'h55BC08D0;
  // 10 cycles per microsecond: a 1000 us row period is 10000 cycles, longer than any frame
  localparam integer TEST_CLK_HZ = 10000000;
  localparam integer ROW_PERIOD = 1000;
  localparam integer ROW_PERIOD_CYCLES = 10000;
  localparam integer SELFTEST_MAX_CYCLES = 1000000;
  // cycles per paced sample instant: more than the engine needs per sample at every N, so it is never behind
  localparam integer PACED_SPACING = 8;
  // cycles from the release of RM_RESET until the shell couples the module
  localparam integer COUPLE_CYCLES = 40;

  reg         clk = 1'b0;
  reg         resetn = 1'b0;

  reg  [63:0] adc_tdata = 64'd0;
  reg         adc_tvalid = 1'b0;
  reg  [63:0] adc_tdata_d = 64'd0;
  reg         adc_tvalid_d = 1'b0;

  wire [15:0] ss_awaddr;
  wire ss_awvalid;
  wire ss_awready;
  wire [31:0] ss_wdata;
  wire ss_wvalid;
  wire ss_wready;
  wire [ 1:0] ss_bresp;
  wire ss_bvalid;
  wire ss_bready;
  wire [15:0] ss_araddr;
  wire ss_arvalid;
  wire ss_arready;
  wire [31:0] ss_rdata;
  wire [ 1:0] ss_rresp;
  wire ss_rvalid;
  wire ss_rready;

  wire [15:0] sw_awaddr;
  wire sw_awvalid;
  wire sw_awready;
  wire [31:0] sw_wdata;
  wire sw_wvalid;
  wire sw_wready;
  wire [ 1:0] sw_bresp;
  wire sw_bvalid;
  wire sw_bready;
  wire [15:0] sw_araddr;
  wire sw_arvalid;
  wire sw_arready;
  wire [31:0] sw_rdata;
  wire [ 1:0] sw_rresp;
  wire sw_rvalid;
  wire sw_rready;

  wire [15:0] ps_awaddr;
  wire ps_awvalid;
  wire ps_awready;
  wire [31:0] ps_wdata;
  wire ps_wvalid;
  wire ps_wready;
  wire [ 1:0] ps_bresp;
  wire ps_bvalid;
  wire ps_bready;
  wire [15:0] ps_araddr;
  wire ps_arvalid;
  wire ps_arready;
  wire [31:0] ps_rdata;
  wire [ 1:0] ps_rresp;
  wire ps_rvalid;
  wire ps_rready;

  wire [15:0] sm_awaddr;
  wire sm_awvalid;
  wire sm_awready;
  wire [31:0] sm_wdata;
  wire sm_wvalid;
  wire sm_wready;
  wire [ 1:0] sm_bresp;
  wire sm_bvalid;
  wire sm_bready;
  wire [15:0] sm_araddr;
  wire sm_arvalid;
  wire sm_arready;
  wire [31:0] sm_rdata;
  wire [ 1:0] sm_rresp;
  wire sm_rvalid;
  wire sm_rready;
  wire [ 3:0] sm_wstrb;

  wire        spec_resetn;
  wire        spec_irq;
  wire [63:0] spec_in_tdata;
  wire [63:0] spec_in_tuser;
  wire        spec_in_tvalid;
  wire        spec_in_tready;
  wire        spec_in_tlast;
  wire [63:0] spec_out_tdata;
  wire        spec_out_tvalid;
  wire        spec_out_tready;
  wire        spec_out_tlast;

  wire [63:0] m_tdata;
  wire        m_tvalid;
  reg         m_tready = 1'b0;
  wire        m_tlast;

  wire [63:0] part_tdata;
  wire [63:0] part_tuser;
  wire        part_tvalid;

`include "sizes.svh"

  reg  [23:0] input_mem [0:INPUT_BEATS_TOTAL-1];
  reg  [63:0] expected_mem [0:EXPECTED_WORDS_TOTAL-1];

  // counts beats since the spectrum's ingress gate last opened, as the gate does
  reg  [47:0] sample_index = 48'd0;

  // output side: 0 = always ready, 1 = random, 2 = stalled
  integer     sink_mode = 0;
  integer     beat = 0;
  integer     frames_seen = 0;
  reg  [63:0] header [0:3];
  reg  [63:0] payload [0:2047];
  integer     frame_beats = 0;

  // the partition's stream: every sample instant must arrive, in order, one cycle later
  reg         part_checking = 1'b0;
  reg  [47:0] part_index = 48'd0;
  integer     part_beats = 0;
  integer     adc_beats = 0;

  reg  [31:0] value;
  reg  [63:0] wide;
  integer     i;

  // the spectrum's own shell
  shell_top i_spectrum_shell (
    .clk (clk),
    .resetn (resetn),
    .s_axil_shell_awaddr (ss_awaddr),
    .s_axil_shell_awvalid (ss_awvalid),
    .s_axil_shell_awready (ss_awready),
    .s_axil_shell_wdata (ss_wdata),
    .s_axil_shell_wstrb (4'hF),
    .s_axil_shell_wvalid (ss_wvalid),
    .s_axil_shell_wready (ss_wready),
    .s_axil_shell_bresp (ss_bresp),
    .s_axil_shell_bvalid (ss_bvalid),
    .s_axil_shell_bready (ss_bready),
    .s_axil_shell_araddr (ss_araddr),
    .s_axil_shell_arvalid (ss_arvalid),
    .s_axil_shell_arready (ss_arready),
    .s_axil_shell_rdata (ss_rdata),
    .s_axil_shell_rresp (ss_rresp),
    .s_axil_shell_rvalid (ss_rvalid),
    .s_axil_shell_rready (ss_rready),
    .s_axil_bridge_awaddr (12'd0),
    .s_axil_bridge_awvalid (1'b0),
    .s_axil_bridge_awready (),
    .s_axil_bridge_wdata (32'd0),
    .s_axil_bridge_wstrb (4'hF),
    .s_axil_bridge_wvalid (1'b0),
    .s_axil_bridge_wready (),
    .s_axil_bridge_bresp (),
    .s_axil_bridge_bvalid (),
    .s_axil_bridge_bready (1'b1),
    .s_axil_bridge_araddr (12'd0),
    .s_axil_bridge_arvalid (1'b0),
    .s_axil_bridge_arready (),
    .s_axil_bridge_rdata (),
    .s_axil_bridge_rresp (),
    .s_axil_bridge_rvalid (),
    .s_axil_bridge_rready (1'b1),
    .s_axil_window_awaddr (sw_awaddr),
    .s_axil_window_awvalid (sw_awvalid),
    .s_axil_window_awready (sw_awready),
    .s_axil_window_wdata (sw_wdata),
    .s_axil_window_wstrb (4'hF),
    .s_axil_window_wvalid (sw_wvalid),
    .s_axil_window_wready (sw_wready),
    .s_axil_window_bresp (sw_bresp),
    .s_axil_window_bvalid (sw_bvalid),
    .s_axil_window_bready (sw_bready),
    .s_axil_window_araddr (sw_araddr),
    .s_axil_window_arvalid (sw_arvalid),
    .s_axil_window_arready (sw_arready),
    .s_axil_window_rdata (sw_rdata),
    .s_axil_window_rresp (sw_rresp),
    .s_axil_window_rvalid (sw_rvalid),
    .s_axil_window_rready (sw_rready),
    .irq_shell (),
    .irq_rm (),
    .s_axis_adc_tdata (adc_tdata),
    .s_axis_adc_tvalid (adc_tvalid),
    .adc_lost (1'b0),
    .m_axis_dma_tdata (m_tdata),
    .m_axis_dma_tvalid (m_tvalid),
    .m_axis_dma_tready (m_tready),
    .m_axis_dma_tlast (m_tlast),
    .rm_resetn (spec_resetn),
    .m_axil_rm_awaddr (sm_awaddr),
    .m_axil_rm_awvalid (sm_awvalid),
    .m_axil_rm_awready (sm_awready),
    .m_axil_rm_wdata (sm_wdata),
    .m_axil_rm_wstrb (sm_wstrb),
    .m_axil_rm_wvalid (sm_wvalid),
    .m_axil_rm_wready (sm_wready),
    .m_axil_rm_bresp (sm_bresp),
    .m_axil_rm_bvalid (sm_bvalid),
    .m_axil_rm_bready (sm_bready),
    .m_axil_rm_araddr (sm_araddr),
    .m_axil_rm_arvalid (sm_arvalid),
    .m_axil_rm_arready (sm_arready),
    .m_axil_rm_rdata (sm_rdata),
    .m_axil_rm_rresp (sm_rresp),
    .m_axil_rm_rvalid (sm_rvalid),
    .m_axil_rm_rready (sm_rready),
    .rm_irq (spec_irq),
    .m_axis_rm_tdata (spec_in_tdata),
    .m_axis_rm_tuser (spec_in_tuser),
    .m_axis_rm_tvalid (spec_in_tvalid),
    .m_axis_rm_tready (spec_in_tready),
    .m_axis_rm_tlast (spec_in_tlast),
    .s_axis_rm_tdata (spec_out_tdata),
    .s_axis_rm_tvalid (spec_out_tvalid),
    .s_axis_rm_tready (spec_out_tready),
    .s_axis_rm_tlast (spec_out_tlast));

  spectrum_static #(
    .BUILD_ID (TEST_BUILD_ID),
    .CLK_HZ (TEST_CLK_HZ)
  ) i_spectrum (
    .rm_clk (clk),
    .rm_resetn (spec_resetn),
    .s_axis_tdata (spec_in_tdata),
    .s_axis_tuser (spec_in_tuser),
    .s_axis_tvalid (spec_in_tvalid),
    .s_axis_tready (spec_in_tready),
    .s_axis_tlast (spec_in_tlast),
    .m_axis_tdata (spec_out_tdata),
    .m_axis_tvalid (spec_out_tvalid),
    .m_axis_tready (spec_out_tready),
    .m_axis_tlast (spec_out_tlast),
    .s_axil_awaddr (sm_awaddr),
    .s_axil_awvalid (sm_awvalid),
    .s_axil_awready (sm_awready),
    .s_axil_wdata (sm_wdata),
    .s_axil_wstrb (sm_wstrb),
    .s_axil_wvalid (sm_wvalid),
    .s_axil_wready (sm_wready),
    .s_axil_bresp (sm_bresp),
    .s_axil_bvalid (sm_bvalid),
    .s_axil_bready (sm_bready),
    .s_axil_araddr (sm_araddr),
    .s_axil_arvalid (sm_arvalid),
    .s_axil_arready (sm_arready),
    .s_axil_rdata (sm_rdata),
    .s_axil_rresp (sm_rresp),
    .s_axil_rvalid (sm_rvalid),
    .s_axil_rready (sm_rready),
    .irq (spec_irq));

  // the partition's shell, with a module that takes every beat and sends nothing
  shell_top i_partition_shell (
    .clk (clk),
    .resetn (resetn),
    .s_axil_shell_awaddr (ps_awaddr),
    .s_axil_shell_awvalid (ps_awvalid),
    .s_axil_shell_awready (ps_awready),
    .s_axil_shell_wdata (ps_wdata),
    .s_axil_shell_wstrb (4'hF),
    .s_axil_shell_wvalid (ps_wvalid),
    .s_axil_shell_wready (ps_wready),
    .s_axil_shell_bresp (ps_bresp),
    .s_axil_shell_bvalid (ps_bvalid),
    .s_axil_shell_bready (ps_bready),
    .s_axil_shell_araddr (ps_araddr),
    .s_axil_shell_arvalid (ps_arvalid),
    .s_axil_shell_arready (ps_arready),
    .s_axil_shell_rdata (ps_rdata),
    .s_axil_shell_rresp (ps_rresp),
    .s_axil_shell_rvalid (ps_rvalid),
    .s_axil_shell_rready (ps_rready),
    .s_axil_bridge_awaddr (12'd0),
    .s_axil_bridge_awvalid (1'b0),
    .s_axil_bridge_awready (),
    .s_axil_bridge_wdata (32'd0),
    .s_axil_bridge_wstrb (4'hF),
    .s_axil_bridge_wvalid (1'b0),
    .s_axil_bridge_wready (),
    .s_axil_bridge_bresp (),
    .s_axil_bridge_bvalid (),
    .s_axil_bridge_bready (1'b1),
    .s_axil_bridge_araddr (12'd0),
    .s_axil_bridge_arvalid (1'b0),
    .s_axil_bridge_arready (),
    .s_axil_bridge_rdata (),
    .s_axil_bridge_rresp (),
    .s_axil_bridge_rvalid (),
    .s_axil_bridge_rready (1'b1),
    .s_axil_window_awaddr (16'd0),
    .s_axil_window_awvalid (1'b0),
    .s_axil_window_awready (),
    .s_axil_window_wdata (32'd0),
    .s_axil_window_wstrb (4'hF),
    .s_axil_window_wvalid (1'b0),
    .s_axil_window_wready (),
    .s_axil_window_bresp (),
    .s_axil_window_bvalid (),
    .s_axil_window_bready (1'b1),
    .s_axil_window_araddr (16'd0),
    .s_axil_window_arvalid (1'b0),
    .s_axil_window_arready (),
    .s_axil_window_rdata (),
    .s_axil_window_rresp (),
    .s_axil_window_rvalid (),
    .s_axil_window_rready (1'b1),
    .irq_shell (),
    .irq_rm (),
    .s_axis_adc_tdata (adc_tdata),
    .s_axis_adc_tvalid (adc_tvalid),
    .adc_lost (1'b0),
    .m_axis_dma_tdata (),
    .m_axis_dma_tvalid (),
    .m_axis_dma_tready (1'b1),
    .m_axis_dma_tlast (),
    .rm_resetn (),
    .m_axil_rm_awaddr (),
    .m_axil_rm_awvalid (),
    .m_axil_rm_awready (1'b0),
    .m_axil_rm_wdata (),
    .m_axil_rm_wstrb (),
    .m_axil_rm_wvalid (),
    .m_axil_rm_wready (1'b0),
    .m_axil_rm_bresp (2'b00),
    .m_axil_rm_bvalid (1'b0),
    .m_axil_rm_bready (),
    .m_axil_rm_araddr (),
    .m_axil_rm_arvalid (),
    .m_axil_rm_arready (1'b0),
    .m_axil_rm_rdata (32'd0),
    .m_axil_rm_rresp (2'b00),
    .m_axil_rm_rvalid (1'b0),
    .m_axil_rm_rready (),
    .rm_irq (1'b0),
    .m_axis_rm_tdata (part_tdata),
    .m_axis_rm_tuser (part_tuser),
    .m_axis_rm_tvalid (part_tvalid),
    .m_axis_rm_tready (1'b1),
    .m_axis_rm_tlast (),
    .s_axis_rm_tdata (64'd0),
    .s_axis_rm_tvalid (1'b0),
    .s_axis_rm_tready (),
    .s_axis_rm_tlast (1'b0));

  axil_master_bfm #(.ADDR_WIDTH (16)) spec_shell (
    .clk (clk),
    .awaddr (ss_awaddr), .awvalid (ss_awvalid), .awready (ss_awready),
    .wdata (ss_wdata), .wvalid (ss_wvalid), .wready (ss_wready),
    .bresp (ss_bresp), .bvalid (ss_bvalid), .bready (ss_bready),
    .araddr (ss_araddr), .arvalid (ss_arvalid), .arready (ss_arready),
    .rdata (ss_rdata), .rresp (ss_rresp), .rvalid (ss_rvalid), .rready (ss_rready));

  axil_master_bfm #(.ADDR_WIDTH (16)) window (
    .clk (clk),
    .awaddr (sw_awaddr), .awvalid (sw_awvalid), .awready (sw_awready),
    .wdata (sw_wdata), .wvalid (sw_wvalid), .wready (sw_wready),
    .bresp (sw_bresp), .bvalid (sw_bvalid), .bready (sw_bready),
    .araddr (sw_araddr), .arvalid (sw_arvalid), .arready (sw_arready),
    .rdata (sw_rdata), .rresp (sw_rresp), .rvalid (sw_rvalid), .rready (sw_rready));

  axil_master_bfm #(.ADDR_WIDTH (16)) part_shell (
    .clk (clk),
    .awaddr (ps_awaddr), .awvalid (ps_awvalid), .awready (ps_awready),
    .wdata (ps_wdata), .wvalid (ps_wvalid), .wready (ps_wready),
    .bresp (ps_bresp), .bvalid (ps_bvalid), .bready (ps_bready),
    .araddr (ps_araddr), .arvalid (ps_arvalid), .arready (ps_arready),
    .rdata (ps_rdata), .rresp (ps_rresp), .rvalid (ps_rvalid), .rready (ps_rready));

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
  end

  always @(posedge clk) begin
    adc_tdata_d <= adc_tdata;
    adc_tvalid_d <= adc_tvalid;
    if (adc_tvalid) begin
      adc_beats <= adc_beats + 1;
    end
    if (part_checking) begin
      if (part_tvalid !== adc_tvalid_d) fail("the partition missed or gained a beat");
      if (part_tvalid) begin
        if (part_tdata !== adc_tdata_d) fail("the partition received changed data");
        if (part_tuser[47:0] !== part_index) fail("the partition's sample index skipped");
        if (part_tuser[50:49] !== 2'b11) fail("the partition's channel flags changed");
        if (part_tuser[48] !== (part_index == 48'd0)) fail("the partition saw a discontinuity");
        part_index <= part_index + 48'd1;
        part_beats <= part_beats + 1;
      end
    end
  end

  /* Offer count sample instants from input_mem, starting at offset; gap > 0 leaves random idle cycles between them. */
  task send_block(input integer offset, input integer count, input integer gap);
    integer k;
    reg [23:0] sample;
    begin
      for (k = 0; k < count; k = k + 1) begin
        sample = input_mem[offset + k];
        adc_tdata <= {16'hDEAD, 16'hBEEF, {4{sample[23]}}, sample[23:12], {4{sample[11]}}, sample[11:0]};
        adc_tvalid <= 1'b1;
        sample_index <= sample_index + 48'd1;
        @(posedge clk);
        if (gap > 0) begin
          adc_tvalid <= 1'b0;
          wait_cycles($urandom % (gap + 1));
        end
      end
      adc_tvalid <= 1'b0;
    end
  endtask

  /* Offer count sample instants from input_mem at offset, one every spacing cycles plus up to jitter more. */
  task send_paced(input integer offset, input integer count, input integer spacing, input integer jitter);
    integer k;
    reg [23:0] sample;
    begin
      for (k = 0; k < count; k = k + 1) begin
        sample = input_mem[offset + k];
        adc_tdata <= {16'hDEAD, 16'hBEEF, {4{sample[23]}}, sample[23:12], {4{sample[11]}}, sample[11:0]};
        adc_tvalid <= 1'b1;
        sample_index <= sample_index + 48'd1;
        @(posedge clk);
        adc_tvalid <= 1'b0;
        wait_cycles(spacing - 1 + ((jitter > 0) ? $urandom % (jitter + 1) : 0));
      end
    end
  endtask

  /* Offer count sample instants of noise that the spectrum must ignore. */
  task send_junk(input integer count);
    integer k;
    begin
      for (k = 0; k < count; k = k + 1) begin
        adc_tdata <= {$urandom, $urandom};
        adc_tvalid <= 1'b1;
        sample_index <= sample_index + 48'd1;
        @(posedge clk);
      end
      adc_tvalid <= 1'b0;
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
      window.read(STATUS, value);
      while ((value & STATUS_IDLE) == 0) begin
        cycles = cycles + 8;
        if (cycles > max_cycles) fail("the spectrum did not go idle");
        window.read(STATUS, value);
      end
    end
  endtask

  task read64_window(input [15:0] addr, output [63:0] data);
    reg [31:0] low;
    reg [31:0] high;
    begin
      window.read(addr, low);
      window.read(addr + 16'd4, high);
      data = {high, low};
    end
  endtask

  task read64_shell(input [15:0] addr, output [63:0] data);
    reg [31:0] low;
    reg [31:0] high;
    begin
      spec_shell.read(addr, low);
      spec_shell.read(addr + 16'd4, high);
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
                    input discontinuity);
    begin
      check(header[0][31:0], 64'h594B5350, "frame magic");
      check(header[0][55:32], 64'h200101, "ABI version and header size");
      check(header[0][63:56], {58'd1, 3'b000, discontinuity}, "frame flags");
      check(header[1][15:0], 64'h0003, "module ID in the frame");
      check(header[1][31:16], 64'h0005, "payload format");
      check(header[1][63:32], frame_number, "frame sequence");
      check(header[2], first_index, "first sample index");
      check(header[3][31:0], 4 << log2n, "payload bytes");
      check(frame_beats, 4 + (1 << (log2n - 1)), "frame length in beats");
    end
  endtask

  /*
   * One configuration against the model, driven as the service drives the static spectrum:
   * rows frames of avg_count blocks each, or 2^avg_log2 when avg_count is 0, every sample instant of
   * a row offered back to back at the paced rate from input_mem at input_offset, rows expected at
   * expected_offset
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
    reg [63:0] used_before;
    reg [63:0] frames_out_before;
    reg [63:0] beats_before;
    reg [63:0] dropped_before;
    reg [63:0] egress_before;
    integer sent_before;
    begin
      size = 1 << log2n;
      row_words = size / 2;
      per_row = (avg_count != 0) ? avg_count : 1 << avg_log2;
      row_beats = size * per_row;
      offset = input_offset;
      sink_mode = ((avg_log2 + avg_count) % 2 == 0) ? 0 : 1;
      window.write(FFT_LOG2, log2n);
      window.write(AVG_LOG2, avg_log2);
      window.write(AVG_COUNT, avg_count);
      window.write(ROW_PERIOD_US, ROW_PERIOD);
      window.read(FRAME_BYTES, value);
      check(value, 32 + 4 * size, "FRAME_BYTES");
      read64_window(FRAMES_OUT, frames_out_before);
      read64_window(SAMPLES_USED, used_before);
      read64_shell(SH_INGRESS_BEATS, beats_before);
      read64_shell(SH_INGRESS_DROPPED, dropped_before);
      read64_shell(SH_EGRESS_FRAMES, egress_before);
      frames_before = frames_seen;
      spec_shell.write(SH_EGRESS_FRAME_BYTES, 32 + 4 * size);
      spec_shell.write(SH_CONTROL, CTL_RX1 | CTL_EGRESS_OPEN);
      window.write(CONTROL, 32'h1);
      spec_shell.write(SH_CONTROL, CTL_RX1 | CTL_EGRESS_OPEN | CTL_INGRESS_OPEN);
      wait_cycles(4);
      sample_index <= 48'd0;
      sent_before = adc_beats;
      @(posedge clk);
      for (row = 0; row < rows; row = row + 1) begin
        first_index = sample_index;
        send_paced(offset, row_beats, PACED_SPACING, (log2n % 2 == 0) ? 0 : 3);
        offset = offset + row_beats;
        wait_frame(frames_before + row, 2 * compute_cycles(log2n) + 8 * size);
        check_header(log2n, row, first_index, row == 0);
        for (word = 0; word < row_words; word = word + 1) begin
          if (payload[word] !== expected_mem[expected_offset + row * row_words + word]) begin
            $display("FAIL at %0t: N=%0d avg=%0d row %0d word %0d: got %016x, want %016x", $time, size,
                     per_row, row, word, payload[word],
                     expected_mem[expected_offset + row * row_words + word]);
            $fatal(1);
          end
        end
        // by now the next row period has started and the spectrum waits for samples
        wait_cycles(ROW_PERIOD_CYCLES + 200);
      end
      window.write(CONTROL, 32'h0);
      wait_idle(400);
      spec_shell.write(SH_CONTROL, CTL_RX1);
      wait_cycles(4);
      check(frames_seen - frames_before, rows, "frames in the case");
      read64_window(FRAMES_OUT, wide);
      check(wide, frames_out_before + rows, "FRAMES_OUT");
      read64_shell(SH_INGRESS_BEATS, wide);
      check(wide - beats_before, adc_beats - sent_before, "beats the spectrum's gate delivered");
      read64_shell(SH_INGRESS_DROPPED, wide);
      check(wide, dropped_before, "beats the spectrum's gate dropped while running");
      read64_shell(SH_EGRESS_FRAMES, wide);
      check(wide - egress_before, rows, "frames through the spectrum's egress gate");
      read64_window(SAMPLES_USED, wide);
      check(wide - used_before, rows * row_beats, "SAMPLES_USED: every paced sample instant is used");
      spec_shell.read(SH_EGRESS_FRAMING_ERRORS, value);
      check(value, 0, "framing errors");
      $display("case N=%0d avg=%0d rows=%0d: ok", size, per_row, rows);
    end
  endtask

  task check_selftest(input [31:0] signature);
    integer cycles;
    begin
      window.write(CONTROL, 32'h2);
      cycles = 0;
      window.read(STATUS, value);
      while ((value & STATUS_SELFTEST_BUSY) != 0) begin
        wait_cycles(100);
        cycles = cycles + 100;
        if (cycles > SELFTEST_MAX_CYCLES) fail("self-test longer than 10 ms");
        window.read(STATUS, value);
      end
      check(value & (STATUS_SELFTEST_PASS | STATUS_IDLE), STATUS_SELFTEST_PASS | STATUS_IDLE, "self-test result");
      window.read(SELFTEST_SIGNATURE, value);
      check(value, signature, "self-test signature");
      $display("self-test through the shell: ok, signature %08x", value);
    end
  endtask

  initial begin
    $readmemh("input.hex", input_mem);
    $readmemh("expected.hex", expected_mem);
    wait_cycles(4);
    resetn = 1'b1;
    wait_cycles(2);
    // through a shell every access takes a few cycles more
    window.max_cycles = 64;

    // held in reset: the shell answers for the spectrum, so an access cannot hang
    spec_shell.read(SH_STATUS, value);
    check(value & (ST_DECOUPLED | ST_RM_IN_RESET), ST_DECOUPLED | ST_RM_IN_RESET, "spectrum shell STATUS after reset");
    window.read(MAGIC, value);
    check(value, 32'hFFFFFFFF, "read of the spectrum while it is in reset");

    // the partition's stream runs for the whole test
    part_shell.write(SH_CONTROL, CTL_BOTH_CHANNELS);
    wait_cycles(COUPLE_CYCLES);
    part_shell.write(SH_CONTROL, CTL_BOTH_CHANNELS | CTL_INGRESS_OPEN);
    wait_cycles(2);
    part_checking <= 1'b1;

    spec_shell.write(SH_CONTROL, CTL_RX1);
    wait_cycles(COUPLE_CYCLES);
    spec_shell.read(SH_STATUS, value);
    check(value & (ST_DECOUPLED | ST_RM_IN_RESET), 0, "spectrum shell STATUS after release");
    window.read(MAGIC, value);
    check(value, 32'h594B5350, "MAGIC");
    window.read(MODULE_ID, value);
    check(value, 32'h3, "MODULE_ID");
    window.read(STATUS, value);
    check(value, STATUS_IDLE, "spectrum STATUS after release");

`include "cases.svh"

    // gate open onto an idle spectrum: its gate drops, the partition still gets every beat
    read64_shell(SH_INGRESS_DROPPED, wide);
    check(wide, 0, "dropped beats before the idle test");
    spec_shell.write(SH_CONTROL, CTL_RX1 | CTL_INGRESS_OPEN);
    wait_cycles(4);
    send_junk(100);
    wait_cycles(4);
    read64_shell(SH_INGRESS_DROPPED, wide);
    check(wide, 100, "beats dropped for an idle spectrum");
    spec_shell.write(SH_CONTROL, CTL_RX1);

    // reset in the middle of a frame: the shell ends the frame for the DMA and answers for the spectrum
    sink_mode = 0;
    window.write(FFT_LOG2, 32'd8);
    window.write(AVG_LOG2, 32'd0);
    window.write(AVG_COUNT, 32'd0);
    window.write(ROW_PERIOD_US, ROW_PERIOD);
    spec_shell.write(SH_EGRESS_FRAME_BYTES, 32'd1056);
    spec_shell.write(SH_CONTROL, CTL_RX1 | CTL_EGRESS_OPEN);
    window.write(CONTROL, 32'h1);
    spec_shell.write(SH_CONTROL, CTL_RX1 | CTL_EGRESS_OPEN | CTL_INGRESS_OPEN);
    wait_cycles(4);
    i = frames_seen;
    send_block(0, 256, 0);
    while (!m_tvalid) @(posedge clk);
    wait_cycles(10);
    spec_shell.write(SH_CONTROL, CTL_RX1 | CTL_RM_RESET);
    wait_frame(i, 400);
    check(frame_beats, 132, "length of the frame the shell completed after a reset");
    window.read(MAGIC, value);
    check(value, 32'hFFFFFFFF, "read of the spectrum during a later reset");
    spec_shell.read(SH_STATUS, value);
    check(value & ST_INGRESS_ACTIVE, 0, "spectrum gate after a reset");
    spec_shell.write(SH_CONTROL, CTL_RX1);
    wait_cycles(COUPLE_CYCLES);
    window.read(FFT_LOG2, value);
    check(value, 32'd10, "FFT_LOG2 after a reset");

    // and the spectrum works again
    run_case(8, 0, 0, 2, 0, 0);

    wait_cycles(4);
    part_checking <= 1'b0;
    @(posedge clk);
    check(part_beats, adc_beats, "beats the partition received against sample instants sent");
    part_shell.read(SH_INGRESS_DROPPED, value);
    check(value, 0, "beats the partition's gate dropped");
    part_shell.read(SH_VERSION, value);
    check(value, 32'h100, "shell VERSION");
    $display("partition stream: %0d beats, none lost or changed", part_beats);
    $display("PASS");
    $finish;
  end

endmodule
