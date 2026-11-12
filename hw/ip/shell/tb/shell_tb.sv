/*
 * Self-checking testbench for the static shell around a real null_v1:
 * shell_ctrl, rm_decoupler, ingress_gate and egress_gate
 * Runs the service sequences from static-shell.md, injects framing errors,
 * a silent RM and a partition full of garbage, and prints PASS or stops
 */

`timescale 1ns/100ps

module shell_tb;

  localparam [15:0] SH_MAGIC = 16'h000;
  localparam [15:0] SH_VERSION = 16'h004;
  localparam [15:0] SH_RM_ABI = 16'h008;
  localparam [15:0] SH_SCRATCH = 16'h00C;
  localparam [15:0] SH_CONTROL = 16'h010;
  localparam [15:0] SH_STATUS = 16'h014;
  localparam [15:0] SH_EGRESS_FRAME_BYTES = 16'h018;
  localparam [15:0] SH_IRQ_STATUS = 16'h020;
  localparam [15:0] SH_IRQ_ENABLE = 16'h024;
  localparam [15:0] SH_INGRESS_BEATS = 16'h040;
  localparam [15:0] SH_INGRESS_DROPPED = 16'h048;
  localparam [15:0] SH_EGRESS_FRAMES = 16'h050;
  localparam [15:0] SH_DECOUPLED_ACCESSES = 16'h060;
  localparam [15:0] SH_EGRESS_FRAMING_ERRORS = 16'h064;
  localparam [15:0] SH_CDC_OVERFLOWS = 16'h068;

  localparam [31:0] CTL_INGRESS_OPEN = 32'h01;
  localparam [31:0] CTL_EGRESS_OPEN = 32'h02;
  localparam [31:0] CTL_RM_RESET = 32'h04;
  localparam [31:0] CTL_BOTH_CHANNELS = 32'h30;

  localparam [31:0] ST_INGRESS_ACTIVE = 32'h01;
  localparam [31:0] ST_EGRESS_ACTIVE = 32'h02;
  localparam [31:0] ST_DECOUPLED = 32'h04;
  localparam [31:0] ST_BRIDGE_DECOUPLED = 32'h08;
  localparam [31:0] ST_RM_IN_RESET = 32'h10;
  localparam [31:0] ST_EGRESS_FAULT = 32'h20;
  localparam [31:0] ST_EGRESS_MID_FRAME = 32'h40;
  localparam [31:0] ST_EGRESS_BAD_SIZE = 32'h80;
  localparam [31:0] ST_RM_TIMEOUT = 32'h100;

  localparam [31:0] SH_IRQ_FRAMING = 32'h1;
  localparam [31:0] SH_IRQ_DROPPED = 32'h2;
  localparam [31:0] SH_IRQ_DECOUPLED = 32'h4;
  localparam [31:0] SH_IRQ_OVERFLOW = 32'h8;
  localparam [31:0] SH_IRQ_RM_TIMEOUT = 32'h10;

  localparam [15:0] RM_MAGIC = 16'h000;
  localparam [15:0] RM_SCRATCH = 16'h01C;
  localparam [15:0] RM_CONTROL = 16'h020;
  localparam [15:0] RM_STATUS = 16'h024;
  localparam [15:0] RM_FRAME_BYTES = 16'h028;
  localparam [15:0] RM_INPUT_BEATS = 16'h040;
  localparam [15:0] RM_IRQ_STATUS = 16'h080;
  localparam [15:0] RM_IRQ_ENABLE = 16'h084;
  localparam [15:0] RM_FRAME_PERIOD_US = 16'h104;
  localparam [15:0] RM_PAYLOAD_WORDS = 16'h108;

  localparam [31:0] RM_MAGIC_VALUE = 32'h594B5350;
  localparam [31:0] ALL_ONES = 32'hFFFFFFFF;

  reg         clk = 1'b0;
  reg         resetn = 1'b0;

  wire [15:0] sh_awaddr, sh_araddr, rmw_awaddr, rmw_araddr;
  wire [11:0] br_awaddr, br_araddr;
  wire [31:0] sh_wdata, sh_rdata, br_wdata, br_rdata, rmw_wdata, rmw_rdata;
  wire [ 1:0] sh_bresp, sh_rresp, br_bresp, br_rresp, rmw_bresp, rmw_rresp;
  wire        sh_awvalid, sh_awready, sh_wvalid, sh_wready, sh_bvalid, sh_bready;
  wire        sh_arvalid, sh_arready, sh_rvalid, sh_rready;
  wire        br_awvalid, br_awready, br_wvalid, br_wready, br_bvalid, br_bready;
  wire        br_arvalid, br_arready, br_rvalid, br_rready;
  wire        rmw_awvalid, rmw_awready, rmw_wvalid, rmw_wready, rmw_bvalid, rmw_bready;
  wire        rmw_arvalid, rmw_arready, rmw_rvalid, rmw_rready;

  // decoupler to RM
  wire [15:0] rm_awaddr, rm_araddr;
  wire [31:0] rm_wdata;
  wire [ 3:0] rm_wstrb;
  wire        rm_awvalid, rm_wvalid, rm_bready, rm_arvalid, rm_rready;

  // raw RM outputs, and what the shell sees after fault injection
  wire        raw_awready, raw_wready, raw_bvalid, raw_arready, raw_rvalid, raw_irq;
  wire [31:0] raw_rdata;
  wire [ 1:0] raw_bresp, raw_rresp;
  wire        raw_s_tready, raw_m_tvalid, raw_m_tlast;
  wire [63:0] raw_m_tdata;
  reg  [31:0] noise = 32'd0;
  reg         garbage = 1'b0;
  reg         axil_silent = 1'b0;
  reg         inject_early_tlast = 1'b0;
  reg         inject_missing_tlast = 1'b0;
  integer     rm_beat = 0;

  wire        tlast_injected = (inject_early_tlast && rm_beat == 5) ? 1'b1 :
                               (inject_missing_tlast && raw_m_tlast) ? 1'b0 : raw_m_tlast;
  wire        see_awready = garbage ? noise[0] : raw_awready;
  wire        see_wready = garbage ? noise[1] : raw_wready;
  wire        see_bvalid = garbage ? noise[2] : (raw_bvalid && !axil_silent);
  wire        see_arready = garbage ? noise[3] : raw_arready;
  wire        see_rvalid = garbage ? noise[4] : (raw_rvalid && !axil_silent);
  wire [31:0] see_rdata = garbage ? {noise[15:0], noise[31:16]} : raw_rdata;
  wire        see_irq = garbage ? noise[5] : raw_irq;
  wire        see_s_tready = garbage ? noise[6] : raw_s_tready;
  wire        see_m_tvalid = garbage ? noise[7] : raw_m_tvalid;
  wire        see_m_tlast = garbage ? noise[8] : tlast_injected;
  wire [63:0] see_m_tdata = garbage ? {noise, noise} : raw_m_tdata;

  wire        rm_resetn, decouple, decoupled, decoupled_write, decoupled_read, rm_timeout;
  wire        sh_irq, rm_irq_out;
  wire        ingress_open, ingress_active, ingress_delivered, ingress_dropped, ingress_overflow;
  wire [ 1:0] ingress_channel_enable;
  wire        egress_open, egress_active, egress_mid_frame, egress_fault, egress_bad_size;
  wire        egress_clear_open, egress_frame_done, egress_framing_error;
  wire [16:0] egress_frame_bytes;

  reg  [63:0] src_tdata = 64'd0;
  reg         src_tvalid = 1'b0;
  reg         src_overflow = 1'b0;
  integer     src_interval = 3;
  integer     src_phase = 0;
  reg  [31:0] instant = 32'd0;

  wire [63:0] in_tdata, in_tuser;
  wire        in_tvalid, in_tlast;
  wire        out_s_tready;
  wire [63:0] dma_tdata;
  wire        dma_tvalid, dma_tlast;
  reg         dma_tready = 1'b0;

  // input monitor state
  reg         mon_started = 1'b0;
  reg  [31:0] mon_base = 32'd0;
  reg         mon_prev_refused = 1'b0;
  reg         mon_overflow = 1'b0;
  reg  [ 1:0] expected_channels = 2'b11;
  integer     offers_accepted = 0;
  integer     offers_refused = 0;

  // DMA sink state: 0 = always ready, 1 = random, 2 = stalled
  integer     sink_mode = 0;
  integer     sink_beat = 0;
  integer     expected_beats = 0;
  integer     frames_seen = 0;
  reg  [63:0] frame_first = 64'd0;
  reg  [63:0] frame_last = 64'd0;

  time        resetn_fall = 0;
  time        resetn_rise = 0;
  reg         rm_resetn_d = 1'b0;
  reg         decoupled_d = 1'b1;
  reg         decouple_d = 1'b1;

  reg  [31:0] value;
  reg  [31:0] value2;
  integer     count;
  integer     i;

  axil_master_bfm #(.ADDR_WIDTH (16)) shell_bus (
    .clk (clk),
    .awaddr (sh_awaddr), .awvalid (sh_awvalid), .awready (sh_awready),
    .wdata (sh_wdata), .wvalid (sh_wvalid), .wready (sh_wready),
    .bresp (sh_bresp), .bvalid (sh_bvalid), .bready (sh_bready),
    .araddr (sh_araddr), .arvalid (sh_arvalid), .arready (sh_arready),
    .rdata (sh_rdata), .rresp (sh_rresp), .rvalid (sh_rvalid), .rready (sh_rready));

  axil_master_bfm #(.ADDR_WIDTH (12)) bridge_bus (
    .clk (clk),
    .awaddr (br_awaddr), .awvalid (br_awvalid), .awready (br_awready),
    .wdata (br_wdata), .wvalid (br_wvalid), .wready (br_wready),
    .bresp (br_bresp), .bvalid (br_bvalid), .bready (br_bready),
    .araddr (br_araddr), .arvalid (br_arvalid), .arready (br_arready),
    .rdata (br_rdata), .rresp (br_rresp), .rvalid (br_rvalid), .rready (br_rready));

  axil_master_bfm #(.ADDR_WIDTH (16)) rm_bus (
    .clk (clk),
    .awaddr (rmw_awaddr), .awvalid (rmw_awvalid), .awready (rmw_awready),
    .wdata (rmw_wdata), .wvalid (rmw_wvalid), .wready (rmw_wready),
    .bresp (rmw_bresp), .bvalid (rmw_bvalid), .bready (rmw_bready),
    .araddr (rmw_araddr), .arvalid (rmw_arvalid), .arready (rmw_arready),
    .rdata (rmw_rdata), .rresp (rmw_rresp), .rvalid (rmw_rvalid), .rready (rmw_rready));

  shell_ctrl i_ctrl (
    .clk (clk),
    .resetn (resetn),
    .s_axil_awaddr (sh_awaddr), .s_axil_awvalid (sh_awvalid), .s_axil_awready (sh_awready),
    .s_axil_wdata (sh_wdata), .s_axil_wstrb (4'hF), .s_axil_wvalid (sh_wvalid),
    .s_axil_wready (sh_wready), .s_axil_bresp (sh_bresp), .s_axil_bvalid (sh_bvalid),
    .s_axil_bready (sh_bready), .s_axil_araddr (sh_araddr), .s_axil_arvalid (sh_arvalid),
    .s_axil_arready (sh_arready), .s_axil_rdata (sh_rdata), .s_axil_rresp (sh_rresp),
    .s_axil_rvalid (sh_rvalid), .s_axil_rready (sh_rready),
    .s_axil_bridge_awaddr (br_awaddr), .s_axil_bridge_awvalid (br_awvalid),
    .s_axil_bridge_awready (br_awready), .s_axil_bridge_wdata (br_wdata),
    .s_axil_bridge_wstrb (4'hF), .s_axil_bridge_wvalid (br_wvalid),
    .s_axil_bridge_wready (br_wready), .s_axil_bridge_bresp (br_bresp),
    .s_axil_bridge_bvalid (br_bvalid), .s_axil_bridge_bready (br_bready),
    .s_axil_bridge_araddr (br_araddr), .s_axil_bridge_arvalid (br_arvalid),
    .s_axil_bridge_arready (br_arready), .s_axil_bridge_rdata (br_rdata),
    .s_axil_bridge_rresp (br_rresp), .s_axil_bridge_rvalid (br_rvalid),
    .s_axil_bridge_rready (br_rready),
    .irq (sh_irq),
    .rm_resetn (rm_resetn),
    .decouple (decouple),
    .decoupled (decoupled),
    .decoupled_write (decoupled_write),
    .decoupled_read (decoupled_read),
    .rm_timeout (rm_timeout),
    .ingress_open (ingress_open),
    .ingress_channel_enable (ingress_channel_enable),
    .ingress_active (ingress_active),
    .ingress_beat_delivered (ingress_delivered),
    .ingress_beat_dropped (ingress_dropped),
    .ingress_overflow (ingress_overflow),
    .egress_open (egress_open),
    .egress_frame_bytes (egress_frame_bytes),
    .egress_active (egress_active),
    .egress_mid_frame (egress_mid_frame),
    .egress_fault (egress_fault),
    .egress_bad_size (egress_bad_size),
    .egress_clear_open (egress_clear_open),
    .egress_frame_done (egress_frame_done),
    .egress_framing_error (egress_framing_error));

  rm_decoupler i_decoupler (
    .clk (clk),
    .resetn (resetn),
    .s_axil_awaddr (rmw_awaddr), .s_axil_awvalid (rmw_awvalid), .s_axil_awready (rmw_awready),
    .s_axil_wdata (rmw_wdata), .s_axil_wstrb (4'hF), .s_axil_wvalid (rmw_wvalid),
    .s_axil_wready (rmw_wready), .s_axil_bresp (rmw_bresp), .s_axil_bvalid (rmw_bvalid),
    .s_axil_bready (rmw_bready), .s_axil_araddr (rmw_araddr), .s_axil_arvalid (rmw_arvalid),
    .s_axil_arready (rmw_arready), .s_axil_rdata (rmw_rdata), .s_axil_rresp (rmw_rresp),
    .s_axil_rvalid (rmw_rvalid), .s_axil_rready (rmw_rready),
    .m_axil_awaddr (rm_awaddr), .m_axil_awvalid (rm_awvalid), .m_axil_awready (see_awready),
    .m_axil_wdata (rm_wdata), .m_axil_wstrb (rm_wstrb), .m_axil_wvalid (rm_wvalid),
    .m_axil_wready (see_wready), .m_axil_bresp (raw_bresp), .m_axil_bvalid (see_bvalid),
    .m_axil_bready (rm_bready), .m_axil_araddr (rm_araddr), .m_axil_arvalid (rm_arvalid),
    .m_axil_arready (see_arready), .m_axil_rdata (see_rdata), .m_axil_rresp (raw_rresp),
    .m_axil_rvalid (see_rvalid), .m_axil_rready (rm_rready),
    .rm_irq (see_irq),
    .irq (rm_irq_out),
    .decouple (decouple),
    .decoupled (decoupled),
    .decoupled_write (decoupled_write),
    .decoupled_read (decoupled_read),
    .timed_out (rm_timeout));

  ingress_gate i_ingress (
    .clk (clk),
    .resetn (resetn),
    .s_axis_tdata (src_tdata),
    .s_axis_tvalid (src_tvalid),
    .s_overflow (src_overflow),
    .m_axis_tdata (in_tdata),
    .m_axis_tuser (in_tuser),
    .m_axis_tvalid (in_tvalid),
    .m_axis_tready (see_s_tready),
    .m_axis_tlast (in_tlast),
    .open (ingress_open),
    .channel_enable (ingress_channel_enable),
    .active (ingress_active),
    .beat_delivered (ingress_delivered),
    .beat_dropped (ingress_dropped),
    .overflow (ingress_overflow));

  egress_gate i_egress (
    .clk (clk),
    .resetn (resetn),
    .s_axis_tdata (see_m_tdata),
    .s_axis_tvalid (see_m_tvalid),
    .s_axis_tready (out_s_tready),
    .s_axis_tlast (see_m_tlast),
    .m_axis_tdata (dma_tdata),
    .m_axis_tvalid (dma_tvalid),
    .m_axis_tready (dma_tready),
    .m_axis_tlast (dma_tlast),
    .open (egress_open),
    .frame_bytes (egress_frame_bytes),
    .force_close (decouple),
    .active (egress_active),
    .mid_frame (egress_mid_frame),
    .fault (egress_fault),
    .bad_size (egress_bad_size),
    .clear_open (egress_clear_open),
    .frame_done (egress_frame_done),
    .framing_error (egress_framing_error));

  null_v1 i_rm (
    .rm_clk (clk),
    .rm_resetn (rm_resetn),
    .s_axis_tdata (in_tdata),
    .s_axis_tuser (in_tuser),
    .s_axis_tvalid (in_tvalid),
    .s_axis_tready (raw_s_tready),
    .s_axis_tlast (in_tlast),
    .m_axis_tdata (raw_m_tdata),
    .m_axis_tvalid (raw_m_tvalid),
    .m_axis_tready (out_s_tready),
    .m_axis_tlast (raw_m_tlast),
    .s_axil_awaddr (rm_awaddr), .s_axil_awvalid (rm_awvalid), .s_axil_awready (raw_awready),
    .s_axil_wdata (rm_wdata), .s_axil_wstrb (rm_wstrb), .s_axil_wvalid (rm_wvalid),
    .s_axil_wready (raw_wready), .s_axil_bresp (raw_bresp), .s_axil_bvalid (raw_bvalid),
    .s_axil_bready (rm_bready), .s_axil_araddr (rm_araddr), .s_axil_arvalid (rm_arvalid),
    .s_axil_arready (raw_arready), .s_axil_rdata (raw_rdata), .s_axil_rresp (raw_rresp),
    .s_axil_rvalid (raw_rvalid), .s_axil_rready (rm_rready),
    .irq (raw_irq));

  always #5 clk = ~clk;

  initial begin
    #400000000;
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

  task expect_shell(input [15:0] addr, input [31:0] want, input [511:0] message);
    reg [31:0] got;
    begin
      shell_bus.read(addr, got);
      check(got, want, message);
    end
  endtask

  task expect_rm(input [15:0] addr, input [31:0] want, input [511:0] message);
    reg [31:0] got;
    begin
      rm_bus.read(addr, got);
      check(got, want, message);
    end
  endtask

  task expect_status(input [31:0] mask, input [31:0] want, input [511:0] message);
    reg [31:0] got;
    begin
      shell_bus.read(SH_STATUS, got);
      check(got & mask, want, message);
    end
  endtask

  task wait_shell_status(input [31:0] mask, input [31:0] want);
    integer    polls;
    reg [31:0] got;
    begin
      polls = 0;
      shell_bus.read(SH_STATUS, got);
      while ((got & mask) !== want) begin
        polls = polls + 1;
        if (polls > 20000) fail("shell status wait timed out");
        shell_bus.read(SH_STATUS, got);
      end
    end
  endtask

  task wait_rm_idle;
    integer    polls;
    reg [31:0] got;
    begin
      polls = 0;
      rm_bus.read(RM_STATUS, got);
      while ((got & 32'h1) !== 32'h1) begin
        polls = polls + 1;
        if (polls > 20000) fail("RM idle wait timed out");
        rm_bus.read(RM_STATUS, got);
      end
    end
  endtask

  task wait_frames(input integer target);
    begin
      while (frames_seen < target) @(posedge clk);
    end
  endtask

  /* Service start sequence, steps 2 to 4: release reset, wait coupled, identify. */
  task release_rm;
    begin
      shell_bus.write(SH_CONTROL, 32'd0);
      wait_shell_status(ST_DECOUPLED | ST_RM_IN_RESET, 32'd0);
      expect_rm(RM_MAGIC, RM_MAGIC_VALUE, "RM MAGIC after release");
    end
  endtask

  /* Service start sequence, steps 5 and 6: size the gate, open egress, run, open ingress. */
  task start_streams(input [31:0] period_us, input [31:0] words);
    reg [31:0] bytes;
    begin
      rm_bus.write(RM_FRAME_PERIOD_US, period_us);
      rm_bus.write(RM_PAYLOAD_WORDS, words);
      rm_bus.read(RM_FRAME_BYTES, bytes);
      shell_bus.write(SH_EGRESS_FRAME_BYTES, bytes);
      expected_beats = bytes / 8;
      sink_beat = 0;
      frames_seen = 0;
      shell_bus.write(SH_CONTROL, CTL_BOTH_CHANNELS | CTL_EGRESS_OPEN);
      rm_bus.write(RM_CONTROL, 32'h1);
      shell_bus.write(SH_CONTROL, CTL_BOTH_CHANNELS | CTL_EGRESS_OPEN | CTL_INGRESS_OPEN);
    end
  endtask

  /* Switch sequence, steps 1 to 3: close ingress, quiesce, close egress. */
  task stop_streams;
    begin
      shell_bus.write(SH_CONTROL, CTL_BOTH_CHANNELS | CTL_EGRESS_OPEN);
      rm_bus.write(RM_CONTROL, 32'h0);
      wait_rm_idle;
      shell_bus.write(SH_CONTROL, CTL_BOTH_CHANNELS);
      wait_shell_status(ST_EGRESS_ACTIVE | ST_INGRESS_ACTIVE, 32'd0);
    end
  endtask

  task check_counters(input [511:0] message);
    reg [31:0] delivered;
    reg [31:0] dropped;
    begin
      repeat (4) @(posedge clk);
      shell_bus.read(SH_INGRESS_BEATS, delivered);
      shell_bus.read(SH_INGRESS_DROPPED, dropped);
      if (delivered !== offers_accepted || dropped !== offers_refused) begin
        $display("delivered %0d/%0d dropped %0d/%0d", delivered, offers_accepted, dropped,
                 offers_refused);
        fail(message);
      end
    end
  endtask

  always @(posedge clk) begin
    noise <= $random;
    src_tvalid <= 1'b0;
    if (src_phase >= src_interval - 1) begin
      src_phase <= 0;
      src_tvalid <= 1'b1;
      src_tdata <= {instant, instant};
      instant <= instant + 32'd1;
    end else begin
      src_phase <= src_phase + 1;
    end
  end

  always @(posedge clk) begin
    case (sink_mode)
      0: dma_tready <= 1'b1;
      1: dma_tready <= ($random & 3) != 0;
      default: dma_tready <= 1'b0;
    endcase
  end

  always @(posedge clk) begin
    if (resetn && raw_m_tvalid && out_s_tready && !garbage) begin
      rm_beat <= raw_m_tlast ? 0 : rm_beat + 1;
      if (inject_early_tlast && rm_beat == 5) inject_early_tlast <= 1'b0;
      if (inject_missing_tlast && raw_m_tlast) inject_missing_tlast <= 1'b0;
    end
    if (!rm_resetn) rm_beat <= 0;
  end

  // input stream as the RM sees it
  always @(posedge clk) begin
    if (src_overflow) mon_overflow <= 1'b1;
    if (!ingress_active && !in_tvalid) begin
      mon_started <= 1'b0;
      mon_prev_refused <= 1'b0;
      mon_overflow <= src_overflow;
    end
    if (in_tvalid) begin
      if (in_tlast) fail("s_axis_tlast set");
      if (in_tuser[63:51] !== 13'd0) fail("tuser reserved bits set");
      if (in_tuser[50:49] !== expected_channels) fail("channel_valid wrong");
      if (!expected_channels[1] && in_tdata[63:32] !== 32'd0) fail("disabled RX2 lanes not zero");
      if (!expected_channels[0] && in_tdata[31:0] !== 32'd0) fail("disabled RX1 lanes not zero");
      value2 = expected_channels[0] ? in_tdata[31:0] : in_tdata[63:32];
      if (!mon_started) begin
        if (in_tuser[47:0] !== 48'd0) fail("sample_index does not start at 0");
        if (!in_tuser[48]) fail("first beat lacks discontinuity");
        mon_base <= value2;
        mon_started <= 1'b1;
      end else begin
        if (value2 - in_tuser[31:0] !== mon_base) fail("sample_index does not track the input");
        if (in_tuser[48] !== (mon_prev_refused || mon_overflow)) fail("discontinuity flag wrong");
      end
      mon_overflow <= src_overflow;
      mon_prev_refused <= !see_s_tready;
      if (see_s_tready) offers_accepted <= offers_accepted + 1;
      else offers_refused <= offers_refused + 1;
    end
  end

  // DMA side: every frame must be exactly the latched size
  always @(posedge clk) begin
    if (dma_tvalid && dma_tready) begin
      if (sink_beat == 0) frame_first <= dma_tdata;
      if (dma_tlast !== (sink_beat == expected_beats - 1)) fail("DMA tlast off the frame boundary");
      if (dma_tlast) begin
        sink_beat <= 0;
        frames_seen <= frames_seen + 1;
        frame_last <= dma_tdata;
      end else begin
        sink_beat <= sink_beat + 1;
      end
    end
  end

  // isolation and reset ordering
  always @(posedge clk) begin
    rm_resetn_d <= rm_resetn;
    decoupled_d <= decoupled;
    decouple_d <= decouple;
    if (rm_resetn_d && !rm_resetn) resetn_fall = $time;
    if (!rm_resetn_d && rm_resetn) begin
      resetn_rise = $time;
      if ($time - resetn_fall < 160) fail("rm_resetn low for under 16 cycles");
    end
    if (decoupled_d && !decoupled) begin
      if (!rm_resetn) fail("coupled while the RM is in reset");
      if ($time - resetn_rise < 160) fail("coupled under 16 cycles after reset release");
    end
    if (resetn && !rm_resetn && !decoupled) fail("RM in reset but still coupled");
    if (resetn && decoupled) begin
      if (rm_awvalid || rm_wvalid || rm_arvalid || rm_bready || rm_rready) begin
        fail("AXI activity toward a decoupled RM");
      end
      if (rm_irq_out) fail("RM interrupt passed while decoupled");
    end
    // the offer registered in the cycle before the request is still on the wire
    if (resetn && decouple && decouple_d) begin
      if (in_tvalid || ingress_active) fail("ingress active while decoupled");
    end
    if (resetn && decouple && out_s_tready) fail("egress accepting while decoupled");
  end

  initial begin
    repeat (4) @(posedge clk);
    resetn <= 1'b1;
    repeat (2) @(posedge clk);

    $display("reset state");
    expect_shell(SH_MAGIC, 32'h4C485350, "MAGIC");
    expect_shell(SH_VERSION, 32'h00000100, "VERSION");
    expect_shell(SH_RM_ABI, 32'h00000100, "RM_ABI");
    expect_shell(SH_CONTROL, CTL_RM_RESET, "CONTROL reset");
    expect_shell(SH_STATUS, ST_DECOUPLED | ST_RM_IN_RESET, "STATUS reset");
    expect_shell(SH_EGRESS_FRAME_BYTES, 32'd0, "EGRESS_FRAME_BYTES reset");
    for (i = 16'h01C; i < 16'h100; i = i + 4) begin
      if (i == 16'h01C || (i >= 16'h028 && i <= 16'h03C) || i == 16'h058 || i == 16'h05C ||
          i >= 16'h06C) begin
        shell_bus.write(i, ALL_ONES);
        expect_shell(i, 32'd0, "reserved shell register");
      end
    end
    shell_bus.write(16'h100C, ALL_ONES);
    expect_shell(16'h1000, 32'd0, "upper offset aliases MAGIC");
    expect_shell(SH_SCRATCH, 32'd0, "SCRATCH untouched by an upper write");
    shell_bus.write(SH_SCRATCH, 32'hA5A51234);
    expect_shell(SH_SCRATCH, 32'hA5A51234, "SCRATCH");

    $display("decoupled answers while the RM is in reset");
    expect_rm(RM_MAGIC, ALL_ONES, "decoupled read");
    rm_bus.write(RM_SCRATCH, 32'h11111111);
    expect_rm(16'hFFFC, ALL_ONES, "decoupled read at the top of the window");
    expect_shell(SH_DECOUPLED_ACCESSES, 32'd3, "DECOUPLED_ACCESSES");
    expect_shell(SH_IRQ_STATUS, SH_IRQ_DECOUPLED, "IRQ_STATUS.DECOUPLED_ACCESS");
    shell_bus.write(SH_IRQ_ENABLE, ALL_ONES);
    expect_shell(SH_IRQ_ENABLE, 32'h0000001F, "IRQ_ENABLE reserved bits");
    repeat (2) @(posedge clk);
    if (!sh_irq) fail("shell irq low with an enabled cause");
    shell_bus.write(SH_IRQ_STATUS, SH_IRQ_DECOUPLED);
    repeat (2) @(posedge clk);
    if (sh_irq) fail("shell irq high after the cause was cleared");
    shell_bus.write(SH_IRQ_ENABLE, 32'd0);

    $display("gates refuse to open while decoupled");
    shell_bus.write(SH_CONTROL, CTL_RM_RESET | CTL_EGRESS_OPEN | CTL_INGRESS_OPEN);
    expect_shell(SH_CONTROL, CTL_RM_RESET, "open bits while decoupled");
    shell_bus.write(SH_CONTROL, CTL_EGRESS_OPEN | CTL_INGRESS_OPEN);
    expect_shell(SH_CONTROL, 32'd0, "open bits in the releasing write");

    $display("release: reset first, coupling after");
    release_rm;
    rm_bus.write(RM_SCRATCH, 32'h600DF00D);
    expect_rm(RM_SCRATCH, 32'h600DF00D, "RM SCRATCH through the decoupler");
    expect_rm(16'h1000, 32'd0, "RM upper offset through the decoupler");
    expect_shell(SH_DECOUPLED_ACCESSES, 32'd3, "DECOUPLED_ACCESSES unchanged when coupled");

    $display("bridge register contract");
    bridge_bus.read(12'h000, value);
    check(value, 32'd0, "bridge reads 0 when coupled");
    bridge_bus.write(12'h004, 32'h1);
    bridge_bus.read(12'h004, value);
    check(value, 32'd0, "bridge page beyond offset 0");
    expect_status(ST_BRIDGE_DECOUPLED | ST_DECOUPLED, 32'd0, "write beyond offset 0 ignored");

    $display("egress size checks");
    shell_bus.write(SH_EGRESS_FRAME_BYTES, 32'd0);
    shell_bus.write(SH_CONTROL, CTL_EGRESS_OPEN);
    repeat (3) @(posedge clk);
    expect_status(ST_EGRESS_BAD_SIZE | ST_EGRESS_ACTIVE, ST_EGRESS_BAD_SIZE, "size 0 refused");
    expect_shell(SH_CONTROL, 32'd0, "EGRESS_OPEN cleared after a bad size");
    shell_bus.write(SH_EGRESS_FRAME_BYTES, 32'd32);
    shell_bus.write(SH_CONTROL, CTL_EGRESS_OPEN);
    repeat (3) @(posedge clk);
    expect_status(ST_EGRESS_BAD_SIZE | ST_EGRESS_ACTIVE, ST_EGRESS_BAD_SIZE, "size 32 refused");
    shell_bus.write(SH_EGRESS_FRAME_BYTES, 32'd44);
    shell_bus.write(SH_CONTROL, CTL_EGRESS_OPEN);
    repeat (3) @(posedge clk);
    expect_status(ST_EGRESS_BAD_SIZE | ST_EGRESS_ACTIVE, ST_EGRESS_BAD_SIZE, "size 44 refused");
    shell_bus.write(SH_EGRESS_FRAME_BYTES, 32'd65544);
    shell_bus.write(SH_CONTROL, CTL_EGRESS_OPEN);
    repeat (3) @(posedge clk);
    expect_status(ST_EGRESS_BAD_SIZE | ST_EGRESS_ACTIVE, ST_EGRESS_BAD_SIZE, "size 65544 refused");
    shell_bus.write(SH_EGRESS_FRAME_BYTES, 32'd40);
    shell_bus.write(SH_CONTROL, CTL_EGRESS_OPEN);
    repeat (3) @(posedge clk);
    expect_status(ST_EGRESS_BAD_SIZE | ST_EGRESS_ACTIVE, ST_EGRESS_ACTIVE, "size 40 accepted");
    shell_bus.write(SH_CONTROL, 32'd0);
    wait_shell_status(ST_EGRESS_ACTIVE, 32'd0);

    $display("normal run: start sequence, frames, counters");
    sink_mode = 1;
    start_streams(32'd20, 32'd8);
    wait_frames(20);
    check(frame_first[31:0], RM_MAGIC_VALUE, "frame header magic at the DMA");
    if (frame_last[31:0] !== 32'd7) fail("last payload word at the DMA");
    stop_streams;
    check_counters("ingress counters after a clean run");
    if (offers_refused != 0) fail("beats dropped in a clean run");
    expect_shell(SH_EGRESS_FRAMES, frames_seen, "EGRESS_FRAMES");
    expect_rm(RM_INPUT_BEATS, offers_accepted, "RM INPUT_BEATS equals INGRESS_BEATS");
    expect_shell(SH_EGRESS_FRAMING_ERRORS, 32'd0, "no framing errors");
    expect_status(ST_EGRESS_FAULT | ST_EGRESS_MID_FRAME, 32'd0, "no fault after a clean run");

    $display("fast input: one beat every cycle");
    src_interval = 1;
    start_streams(32'd20, 32'd8);
    wait_frames(5);
    stop_streams;
    src_interval = 3;
    check_counters("ingress counters at one beat per cycle");
    if (offers_refused != 0) fail("beats dropped at one beat per cycle");

    $display("single channel: disabled lanes are zero");
    expected_channels = 2'b01;
    shell_bus.write(SH_CONTROL, 32'h10 | CTL_INGRESS_OPEN);
    repeat (40) @(posedge clk);
    shell_bus.write(SH_CONTROL, 32'd0);
    repeat (4) @(posedge clk);
    expected_channels = 2'b10;
    shell_bus.write(SH_CONTROL, 32'h20 | CTL_INGRESS_OPEN);
    repeat (40) @(posedge clk);
    shell_bus.write(SH_CONTROL, 32'd0);
    repeat (4) @(posedge clk);
    expected_channels = 2'b11;
    count = offers_refused;
    if (count == 0) fail("beats to an idle RM were not dropped");
    check_counters("ingress counters after refused beats");
    expect_shell(SH_IRQ_STATUS, SH_IRQ_DROPPED, "IRQ_STATUS.INGRESS_DROPPED");
    shell_bus.write(SH_IRQ_STATUS, ALL_ONES);

    $display("RM stops accepting mid-stream: drops, then discontinuity");
    start_streams(32'd20, 32'd8);
    wait_frames(3);
    rm_bus.write(RM_CONTROL, 32'h0);
    repeat (100) @(posedge clk);
    rm_bus.write(RM_CONTROL, 32'h1);
    repeat (200) @(posedge clk);
    stop_streams;
    if (offers_refused == count) fail("no drops while the RM was stopped");
    check_counters("ingress counters across an RM stop");
    count = offers_refused;
    src_interval = 1;
    start_streams(32'd20, 32'd8);
    wait_frames(3);
    rm_bus.write(RM_CONTROL, 32'h0);
    repeat (100) @(posedge clk);
    rm_bus.write(RM_CONTROL, 32'h1);
    repeat (200) @(posedge clk);
    stop_streams;
    src_interval = 3;
    if (offers_refused == count) fail("no drops at one beat per cycle");
    check_counters("ingress counters across an RM stop at one beat per cycle");

    $display("CDC overflow");
    start_streams(32'd20, 32'd8);
    wait_frames(2);
    // 31 cycles apart with a beat every 3: hits each phase against the sample stream
    for (i = 0; i < 3; i = i + 1) begin
      @(posedge clk);
      src_overflow <= 1'b1;
      @(posedge clk);
      src_overflow <= 1'b0;
      repeat (29) @(posedge clk);
    end
    stop_streams;
    expect_shell(SH_CDC_OVERFLOWS, 32'd3, "CDC_OVERFLOWS");
    shell_bus.read(SH_IRQ_STATUS, value);
    if ((value & SH_IRQ_OVERFLOW) == 0) fail("IRQ_STATUS.CDC_OVERFLOW not set");
    shell_bus.write(SH_IRQ_STATUS, ALL_ONES);

    $display("RM interrupt passes when coupled");
    rm_bus.write(RM_IRQ_STATUS, ALL_ONES);
    rm_bus.write(RM_IRQ_ENABLE, 32'h1);
    start_streams(32'd20, 32'd8);
    wait_frames(2);
    if (rm_irq_out) fail("RM irq high before quiesce");
    stop_streams;
    repeat (3) @(posedge clk);
    if (!rm_irq_out) fail("RM irq did not reach the shell output");

    $display("egress close inside a frame finishes the frame");
    sink_mode = 1;
    start_streams(32'd1000, 32'd300);
    while (sink_beat < 100) @(posedge clk);
    count = frames_seen;
    shell_bus.write(SH_CONTROL, CTL_BOTH_CHANNELS | CTL_INGRESS_OPEN);
    expect_status(ST_EGRESS_ACTIVE | ST_EGRESS_MID_FRAME, ST_EGRESS_ACTIVE | ST_EGRESS_MID_FRAME,
                  "egress stays active to the frame end");
    wait_shell_status(ST_EGRESS_ACTIVE, 32'd0);
    if (frames_seen != count + 1) fail("frame in progress did not complete");
    if (frame_last[31:0] !== 32'd299) fail("gracefully closed frame was padded");
    repeat (3000) @(posedge clk);
    if (frames_seen != count + 1) fail("frame passed a closed egress gate");
    rm_bus.write(RM_CONTROL, 32'h0);
    shell_bus.write(SH_CONTROL, CTL_RM_RESET);

    $display("forced close inside a frame pads it, with no fault");
    release_rm;
    sink_mode = 1;
    start_streams(32'd1000, 32'd300);
    while (sink_beat < 100) @(posedge clk);
    count = frames_seen;
    shell_bus.write(SH_CONTROL, CTL_RM_RESET);
    expect_shell(SH_CONTROL, CTL_RM_RESET, "open bits cleared by RM_RESET");
    wait_shell_status(ST_EGRESS_ACTIVE, 32'd0);
    if (frames_seen != count + 1) fail("forced close did not end the DMA frame");
    if (frame_last !== 64'd0) fail("forced close did not pad with zeros");
    check(frame_first[31:0], RM_MAGIC_VALUE, "padded frame keeps its header");
    expect_status(ST_EGRESS_FAULT, 32'd0, "forced close is not a fault");
    expect_shell(SH_EGRESS_FRAMING_ERRORS, 32'd0, "forced close is not a framing error");

    $display("kernel load: bridge decouples, RM_RESET latches, garbage stays inside");
    release_rm;
    sink_mode = 0;
    start_streams(32'd20, 32'd8);
    wait_frames(3);
    shell_bus.read(SH_DECOUPLED_ACCESSES, value);
    bridge_bus.write(12'h000, 32'h1);
    bridge_bus.read(12'h000, value2);
    check(value2, 32'd1, "bridge reads 1 when decoupled");
    expect_shell(SH_CONTROL, CTL_BOTH_CHANNELS | CTL_RM_RESET, "bridge latched RM_RESET, closed gates");
    expect_status(ST_BRIDGE_DECOUPLED | ST_DECOUPLED | ST_RM_IN_RESET,
                  ST_BRIDGE_DECOUPLED | ST_DECOUPLED | ST_RM_IN_RESET, "STATUS under the bridge");
    wait_shell_status(ST_EGRESS_ACTIVE, 32'd0);
    shell_bus.write(SH_CONTROL, 32'd0);
    expect_shell(SH_CONTROL, CTL_RM_RESET, "RM_RESET cannot clear under the bridge");
    count = frames_seen;
    garbage = 1'b1;
    repeat (500) @(posedge clk);
    expect_rm(RM_MAGIC, ALL_ONES, "read during the load");
    rm_bus.write(RM_CONTROL, 32'h1);
    repeat (500) @(posedge clk);
    garbage = 1'b0;
    bridge_bus.write(12'h000, 32'h0);
    bridge_bus.read(12'h000, value2);
    check(value2, 32'd0, "bridge reads 0 after coupling");
    repeat (100) @(posedge clk);
    expect_status(ST_BRIDGE_DECOUPLED | ST_DECOUPLED | ST_RM_IN_RESET,
                  ST_DECOUPLED | ST_RM_IN_RESET, "still held after the kernel couples");
    expect_rm(RM_MAGIC, ALL_ONES, "read before the service releases");
    expect_shell(SH_DECOUPLED_ACCESSES, value + 32'd3, "stray accesses counted");
    if (frames_seen != count || sink_beat != 0) fail("data reached the DMA during the load");
    release_rm;
    expect_rm(RM_SCRATCH, 32'd0, "RM came back from reset");
    start_streams(32'd20, 32'd8);
    wait_frames(3);
    stop_streams;

    $display("framing error: early tlast");
    shell_bus.write(SH_IRQ_STATUS, ALL_ONES);
    sink_mode = 1;
    start_streams(32'd20, 32'd8);
    wait_frames(2);
    while (sink_beat != 0 || rm_beat != 0) @(posedge clk);
    count = frames_seen;
    inject_early_tlast = 1'b1;
    wait_frames(count + 1);
    repeat (5) @(posedge clk);
    if (frame_last !== 64'd0) fail("broken frame was not padded with zeros");
    expect_status(ST_EGRESS_FAULT | ST_EGRESS_ACTIVE, ST_EGRESS_FAULT, "fault after an early tlast");
    expect_shell(SH_CONTROL, CTL_BOTH_CHANNELS | CTL_INGRESS_OPEN, "EGRESS_OPEN cleared by the fault");
    expect_shell(SH_EGRESS_FRAMING_ERRORS, 32'd1, "EGRESS_FRAMING_ERRORS");
    expect_shell(SH_IRQ_STATUS, SH_IRQ_FRAMING, "IRQ_STATUS.EGRESS_FRAMING_ERROR");
    repeat (5000) @(posedge clk);
    if (frames_seen != count + 1) fail("frames passed a faulted egress gate");
    shell_bus.write(SH_CONTROL, CTL_RM_RESET);
    release_rm;
    start_streams(32'd20, 32'd8);
    expect_status(ST_EGRESS_FAULT, 32'd0, "fault cleared by reopening");
    wait_frames(3);
    stop_streams;

    $display("framing error: missing tlast");
    start_streams(32'd20, 32'd8);
    wait_frames(2);
    while (sink_beat != 0 || rm_beat != 0) @(posedge clk);
    count = frames_seen;
    inject_missing_tlast = 1'b1;
    wait_frames(count + 1);
    repeat (5) @(posedge clk);
    if (frame_last[31:0] !== 32'd7) fail("full-length frame should not be padded");
    expect_status(ST_EGRESS_FAULT | ST_EGRESS_ACTIVE, ST_EGRESS_FAULT, "fault after a missing tlast");
    expect_shell(SH_EGRESS_FRAMING_ERRORS, 32'd2, "EGRESS_FRAMING_ERRORS after two errors");
    shell_bus.write(SH_CONTROL, CTL_RM_RESET);

    $display("RM stops answering: reset completes the access");
    release_rm;
    shell_bus.read(SH_DECOUPLED_ACCESSES, value);
    axil_silent = 1'b1;
    rm_bus.max_cycles = 400;
    fork
      rm_bus.read(RM_MAGIC, value2);
      begin
        repeat (100) @(posedge clk);
        shell_bus.write(SH_CONTROL, CTL_RM_RESET);
      end
    join
    check(value2, ALL_ONES, "read caught in flight");
    axil_silent = 1'b0;
    release_rm;
    axil_silent = 1'b1;
    fork
      rm_bus.write(RM_SCRATCH, 32'h22222222);
      begin
        repeat (100) @(posedge clk);
        shell_bus.write(SH_CONTROL, CTL_RM_RESET);
      end
    join
    axil_silent = 1'b0;
    rm_bus.max_cycles = 16;
    expect_shell(SH_DECOUPLED_ACCESSES, value + 32'd2, "in-flight accesses counted");
    release_rm;
    expect_rm(RM_SCRATCH, 32'd0, "aborted write did not land");

    $display("RM never answers and is not reset: the decoupler times out");
    shell_bus.write(SH_IRQ_STATUS, ALL_ONES);
    shell_bus.read(SH_DECOUPLED_ACCESSES, value);
    axil_silent = 1'b1;
    rm_bus.max_cycles = 270;
    count = $time;
    rm_bus.read(RM_MAGIC, value2);
    check(value2, ALL_ONES, "timed-out read");
    if ($time - count < 2560) fail("read timed out before 256 cycles");
    rm_bus.max_cycles = 16;
    expect_status(ST_RM_TIMEOUT | ST_DECOUPLED | ST_RM_IN_RESET, ST_RM_TIMEOUT | ST_DECOUPLED,
                  "STATUS after a timeout");
    expect_shell(SH_IRQ_STATUS, SH_IRQ_RM_TIMEOUT | SH_IRQ_DECOUPLED, "IRQ_STATUS.RM_TIMEOUT");
    axil_silent = 1'b0;
    repeat (20) @(posedge clk);
    expect_rm(RM_MAGIC, ALL_ONES, "still decoupled after the RM recovers");
    rm_bus.write(RM_SCRATCH, 32'h33333333);
    expect_shell(SH_DECOUPLED_ACCESSES, value + 32'd3, "timed-out and later accesses counted");
    shell_bus.write(SH_CONTROL, CTL_RM_RESET);
    release_rm;
    expect_status(ST_RM_TIMEOUT, 32'd0, "timeout cleared by RM_RESET");
    expect_rm(RM_SCRATCH, 32'd0, "RM answers again after reset");
    axil_silent = 1'b1;
    rm_bus.max_cycles = 270;
    rm_bus.write(RM_SCRATCH, 32'h44444444);
    rm_bus.max_cycles = 16;
    axil_silent = 1'b0;
    expect_status(ST_RM_TIMEOUT | ST_DECOUPLED, ST_RM_TIMEOUT | ST_DECOUPLED,
                  "STATUS after a write timeout");
    shell_bus.write(SH_CONTROL, CTL_RM_RESET);
    release_rm;

    $display("stalled DMA: a new open abandons the padding");
    sink_mode = 0;
    start_streams(32'd1000, 32'd300);
    while (sink_beat < 100) @(posedge clk);
    sink_mode = 2;
    repeat (4) @(posedge clk);
    shell_bus.write(SH_CONTROL, CTL_RM_RESET);
    repeat (500) @(posedge clk);
    expect_status(ST_EGRESS_ACTIVE, ST_EGRESS_ACTIVE, "padding waits on the stalled DMA");
    release_rm;
    start_streams(32'd20, 32'd8);
    sink_mode = 0;
    wait_frames(3);
    check(frame_first[31:0], RM_MAGIC_VALUE, "frames realigned after the abandoned padding");
    stop_streams;
    check_counters("ingress counters at the end");

    $display("PASS");
    $finish;
  end

endmodule
