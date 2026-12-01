/*
 * Capture counters: count the beats the IIO capture DMA writes and the beats
 * it refuses, split by whether the memory side held it back or it had no
 * transfer to write into, and latch where the first refusal of an armed window
 * fell, so the recorder can place a gap exactly and name its cause
 * The counters run in the DMA's write clock; the service reads a snapshot of
 * all of them, carried to the register clock in one handshake
 * Port names avoid data, valid and overflow: ADI's interface definitions
 * claim ports with those words in a block design
 */

`timescale 1ns/100ps

/*
 * The counters, in the DMA's write clock.  A cmd_strobe applies cmd and, one
 * cycle later, latches every counter into snap_payload and pulses snap_strobe;
 * snap_payload then holds until the next command
 */
module capture_counters_core #(
  parameter integer SNAP_WIDTH = 7 * 64 + 4
) (
  input                       dma_clk,
  input                       dma_resetn,
  input                       beat_offered,
  input                       beat_refused,
  input                       dma_busy,
  input                       memory_backlog,
  input                       cmd_strobe,
  input      [1:0]            cmd,
  output reg                  snap_strobe,
  output reg [SNAP_WIDTH-1:0] snap_payload
);

  localparam [1:0] CMD_ARM = 2'd1;
  localparam [1:0] CMD_DISARM = 2'd2;

  reg        offered_d;
  reg        busy_d;
  reg        take_d;

  reg [63:0] accepted;
  reg [63:0] refused_idle;
  reg [63:0] refused_busy;
  reg        backlog_d;
  reg  [4:0] cause_cycles;
  wire       held_back = busy_d || backlog_d;
  reg        armed;
  reg        started;
  reg        gap_seen;
  reg        gap_busy;
  reg [63:0] win_accepted;
  reg [63:0] win_refused_idle;
  reg [63:0] win_refused_busy;
  reg [63:0] win_gap_at;

  // beat_refused is the DMA's registered overflow: it answers the beat offered one cycle before,
  // so the offer and the transfer state are delayed to line up with it
  wire accepted_beat = offered_d && !beat_refused;
  wire refused_beat = offered_d && beat_refused;

  // a refusal is the memory side's when a transfer was in progress or the burst memory was
  // full: across a transfer boundary a backed-up DMA drops its transfer flag while it waits
  always @(posedge dma_clk) begin
    if (!dma_resetn) begin
      offered_d <= 1'b0;
      busy_d <= 1'b0;
      backlog_d <= 1'b0;
    end else begin
      offered_d <= beat_offered;
      busy_d <= dma_busy;
      backlog_d <= memory_backlog;
    end
  end

  always @(posedge dma_clk) begin
    if (!dma_resetn) begin
      accepted <= 64'd0;
      refused_idle <= 64'd0;
      refused_busy <= 64'd0;
    end else begin
      if (accepted_beat) begin
        accepted <= accepted + 64'd1;
      end
      if (refused_beat && !held_back) begin
        refused_idle <= refused_idle + 64'd1;
      end
      if (refused_beat && held_back) begin
        refused_busy <= refused_busy + 64'd1;
      end
    end
  end

  // a window opens at ARM and starts at its first accepted beat: refusals before that are the
  // DMA waiting to begin, not a gap.  The backlog crosses two clocks and lags the first refusal
  // by a few cycles, so a gap's cause is taken over its first 16 cycles, not its first beat
  always @(posedge dma_clk) begin
    if (!dma_resetn) begin
      armed <= 1'b0;
      started <= 1'b0;
      gap_seen <= 1'b0;
      gap_busy <= 1'b0;
      cause_cycles <= 5'd0;
      win_accepted <= 64'd0;
      win_refused_idle <= 64'd0;
      win_refused_busy <= 64'd0;
      win_gap_at <= 64'd0;
    end else if (cmd_strobe && cmd == CMD_ARM) begin
      armed <= 1'b1;
      started <= 1'b0;
      gap_seen <= 1'b0;
      gap_busy <= 1'b0;
      cause_cycles <= 5'd0;
      win_accepted <= 64'd0;
      win_refused_idle <= 64'd0;
      win_refused_busy <= 64'd0;
      win_gap_at <= 64'd0;
    end else if (cmd_strobe && cmd == CMD_DISARM) begin
      armed <= 1'b0;
    end else if (armed) begin
      if (cause_cycles != 5'd0) begin
        cause_cycles <= cause_cycles - 5'd1;
        gap_busy <= gap_busy || held_back;
      end
      if (accepted_beat) begin
        win_accepted <= win_accepted + 64'd1;
        started <= 1'b1;
      end
      if (refused_beat && started) begin
        if (held_back) begin
          win_refused_busy <= win_refused_busy + 64'd1;
        end else begin
          win_refused_idle <= win_refused_idle + 64'd1;
        end
        if (!gap_seen) begin
          gap_seen <= 1'b1;
          gap_busy <= held_back;
          cause_cycles <= 5'd16;
          win_gap_at <= win_accepted;
        end
      end
    end
  end

  always @(posedge dma_clk) begin
    if (!dma_resetn) begin
      take_d <= 1'b0;
      snap_strobe <= 1'b0;
      snap_payload <= {SNAP_WIDTH{1'b0}};
    end else begin
      take_d <= cmd_strobe;
      snap_strobe <= take_d;
      if (take_d) begin
        snap_payload <= {gap_busy, gap_seen, started, armed, win_gap_at, win_refused_busy,
                         win_refused_idle, win_accepted, refused_busy, refused_idle, accepted};
      end
    end
  end

endmodule

/*
 * Register block around capture_counters_core.  A write to CONTROL sends one
 * command to the DMA clock and sets BUSY until its snapshot is back and the
 * command handshake has closed.  Every counter register reads that snapshot,
 * never the live counters.  dma_burst_level is the DMA's burst memory fill,
 * on the register clock, which is also the DMA's memory-side clock
 */
module capture_counters #(
  parameter integer BACKLOG_BURSTS = 8
) (
  (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 dma_clk CLK" *)
  (* X_INTERFACE_PARAMETER = "ASSOCIATED_RESET dma_resetn" *)
  input         dma_clk,
  input         dma_resetn,
  input         beat_offered,
  input         beat_refused,
  input         dma_busy,
  input  [ 7:0] dma_burst_level,

  (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 clk CLK" *)
  (* X_INTERFACE_PARAMETER = "ASSOCIATED_BUSIF s_axil, ASSOCIATED_RESET resetn" *)
  input         clk,
  input         resetn,
  input  [11:0] s_axil_awaddr,
  input         s_axil_awvalid,
  output        s_axil_awready,
  input  [31:0] s_axil_wdata,
  input  [ 3:0] s_axil_wstrb,
  input         s_axil_wvalid,
  output        s_axil_wready,
  output [ 1:0] s_axil_bresp,
  output        s_axil_bvalid,
  input         s_axil_bready,
  input  [11:0] s_axil_araddr,
  input         s_axil_arvalid,
  output        s_axil_arready,
  output [31:0] s_axil_rdata,
  output [ 1:0] s_axil_rresp,
  output        s_axil_rvalid,
  input         s_axil_rready
);

  localparam integer SNAP_WIDTH = 7 * 64 + 4;
  localparam [31:0] MAGIC = 32'h544E4350;
  localparam [31:0] VERSION = 32'h00000100;

  localparam [5:0] REG_MAGIC = 6'h00;
  localparam [5:0] REG_VERSION = 6'h01;
  localparam [5:0] REG_CONTROL = 6'h02;
  localparam [5:0] REG_STATUS = 6'h03;
  localparam [5:0] REG_ACCEPTED_LO = 6'h04;
  localparam [5:0] REG_ACCEPTED_HI = 6'h05;
  localparam [5:0] REG_REFUSED_IDLE_LO = 6'h06;
  localparam [5:0] REG_REFUSED_IDLE_HI = 6'h07;
  localparam [5:0] REG_REFUSED_BUSY_LO = 6'h08;
  localparam [5:0] REG_REFUSED_BUSY_HI = 6'h09;
  localparam [5:0] REG_WIN_ACCEPTED_LO = 6'h0A;
  localparam [5:0] REG_WIN_ACCEPTED_HI = 6'h0B;
  localparam [5:0] REG_WIN_REFUSED_IDLE_LO = 6'h0C;
  localparam [5:0] REG_WIN_REFUSED_IDLE_HI = 6'h0D;
  localparam [5:0] REG_WIN_REFUSED_BUSY_LO = 6'h0E;
  localparam [5:0] REG_WIN_REFUSED_BUSY_HI = 6'h0F;
  localparam [5:0] REG_WIN_GAP_AT_LO = 6'h10;
  localparam [5:0] REG_WIN_GAP_AT_HI = 6'h11;

  localparam [1:0] CMD_SNAPSHOT = 2'd0;
  localparam [1:0] CMD_ARM = 2'd1;
  localparam [1:0] CMD_DISARM = 2'd2;

  wire        wr_en;
  wire [11:0] wr_addr;
  wire [31:0] wr_data;
  wire        rd_en;
  wire [11:0] rd_addr;
  reg  [31:0] read_mux;

  reg         busy;
  reg         cmd_send;
  reg  [ 1:0] cmd_code;
  reg  [15:0] snap_count;
  reg  [SNAP_WIDTH-1:0] snap;
  wire        cmd_rcv;
  wire        snap_req;
  wire [SNAP_WIDTH-1:0] snap_out;

  wire        dma_cmd_strobe;
  wire [ 1:0] dma_cmd;
  reg         backlog;
  wire        dma_backlog;
  wire        dma_snap_strobe;
  wire [SNAP_WIDTH-1:0] dma_snap_payload;
  reg         snap_pending;
  reg         snap_send;
  reg  [SNAP_WIDTH-1:0] snap_hold;
  wire        snap_rcv;

  wire        write_control = wr_en && wr_addr[11:8] == 4'h0 && wr_addr[7:2] == REG_CONTROL;
  wire        command_written = |wr_data[2:0];
  wire        busy_any = busy || cmd_send || cmd_rcv;

  axil_slave_if #(
    .ADDR_WIDTH (12)
  ) i_axil (
    .clk (clk),
    .resetn (resetn),
    .s_axil_awaddr (s_axil_awaddr),
    .s_axil_awvalid (s_axil_awvalid),
    .s_axil_awready (s_axil_awready),
    .s_axil_wdata (s_axil_wdata),
    .s_axil_wstrb (s_axil_wstrb),
    .s_axil_wvalid (s_axil_wvalid),
    .s_axil_wready (s_axil_wready),
    .s_axil_bresp (s_axil_bresp),
    .s_axil_bvalid (s_axil_bvalid),
    .s_axil_bready (s_axil_bready),
    .s_axil_araddr (s_axil_araddr),
    .s_axil_arvalid (s_axil_arvalid),
    .s_axil_arready (s_axil_arready),
    .s_axil_rdata (s_axil_rdata),
    .s_axil_rresp (s_axil_rresp),
    .s_axil_rvalid (s_axil_rvalid),
    .s_axil_rready (s_axil_rready),
    .wr_req (wr_en),
    .wr_addr (wr_addr),
    .wr_data (wr_data),
    .wr_done (wr_en),
    .rd_req (rd_en),
    .rd_addr (rd_addr),
    .rd_data (read_mux),
    .rd_done (rd_en));

  // a command written while BUSY is dropped: a handshake source must not send again
  // before its acknowledge has fallen, so the service waits for BUSY to clear first
  always @(posedge clk) begin
    if (!resetn) begin
      busy <= 1'b0;
      cmd_send <= 1'b0;
      cmd_code <= CMD_SNAPSHOT;
      snap_count <= 16'd0;
      snap <= {SNAP_WIDTH{1'b0}};
    end else begin
      if (write_control && command_written && !busy_any) begin
        busy <= 1'b1;
        cmd_send <= 1'b1;
        cmd_code <= wr_data[1] ? CMD_ARM : wr_data[2] ? CMD_DISARM : CMD_SNAPSHOT;
      end else if (cmd_rcv) begin
        cmd_send <= 1'b0;
      end
      if (snap_req) begin
        snap <= snap_out;
        snap_count <= snap_count + 16'd1;
        busy <= 1'b0;
      end
    end
  end

  always @(*) begin
    read_mux = 32'd0;
    if (rd_addr[11:8] == 4'h0) begin
      case (rd_addr[7:2])
        REG_MAGIC: read_mux = MAGIC;
        REG_VERSION: read_mux = VERSION;
        REG_STATUS: read_mux = {snap_count, 4'd0, snap[SNAP_WIDTH-1 -: 4], 7'd0, busy_any};
        REG_ACCEPTED_LO: read_mux = snap[0*64 +: 32];
        REG_ACCEPTED_HI: read_mux = snap[0*64+32 +: 32];
        REG_REFUSED_IDLE_LO: read_mux = snap[1*64 +: 32];
        REG_REFUSED_IDLE_HI: read_mux = snap[1*64+32 +: 32];
        REG_REFUSED_BUSY_LO: read_mux = snap[2*64 +: 32];
        REG_REFUSED_BUSY_HI: read_mux = snap[2*64+32 +: 32];
        REG_WIN_ACCEPTED_LO: read_mux = snap[3*64 +: 32];
        REG_WIN_ACCEPTED_HI: read_mux = snap[3*64+32 +: 32];
        REG_WIN_REFUSED_IDLE_LO: read_mux = snap[4*64 +: 32];
        REG_WIN_REFUSED_IDLE_HI: read_mux = snap[4*64+32 +: 32];
        REG_WIN_REFUSED_BUSY_LO: read_mux = snap[5*64 +: 32];
        REG_WIN_REFUSED_BUSY_HI: read_mux = snap[5*64+32 +: 32];
        REG_WIN_GAP_AT_LO: read_mux = snap[6*64 +: 32];
        REG_WIN_GAP_AT_HI: read_mux = snap[6*64+32 +: 32];
        default: read_mux = 32'd0;
      endcase
    end
  end

  always @(posedge clk) begin
    if (!resetn) begin
      backlog <= 1'b0;
    end else begin
      backlog <= dma_burst_level >= BACKLOG_BURSTS;
    end
  end

  // a level that holds for as long as memory is slow, so a two-stage synchronizer is enough
  xpm_cdc_single #(
    .DEST_SYNC_FF (2),
    .INIT_SYNC_FF (0),
    .SIM_ASSERT_CHK (0),
    .SRC_INPUT_REG (0)
  ) i_backlog_cdc (
    .src_clk (clk),
    .src_in (backlog),
    .dest_clk (dma_clk),
    .dest_out (dma_backlog));

  xpm_cdc_handshake #(
    .DEST_EXT_HSK (0),
    .DEST_SYNC_FF (2),
    .INIT_SYNC_FF (0),
    .SIM_ASSERT_CHK (0),
    .SRC_SYNC_FF (2),
    .WIDTH (2)
  ) i_cmd_cdc (
    .src_clk (clk),
    .src_in (cmd_code),
    .src_send (cmd_send),
    .src_rcv (cmd_rcv),
    .dest_clk (dma_clk),
    .dest_req (dma_cmd_strobe),
    .dest_ack (1'b0),
    .dest_out (dma_cmd));

  capture_counters_core #(
    .SNAP_WIDTH (SNAP_WIDTH)
  ) i_core (
    .dma_clk (dma_clk),
    .dma_resetn (dma_resetn),
    .beat_offered (beat_offered),
    .beat_refused (beat_refused),
    .dma_busy (dma_busy),
    .memory_backlog (dma_backlog),
    .cmd_strobe (dma_cmd_strobe),
    .cmd (dma_cmd),
    .snap_strobe (dma_snap_strobe),
    .snap_payload (dma_snap_payload));

  // the register side can send its next command before this side has seen the last
  // snapshot's acknowledge, so a snapshot waits here until the handshake is free, and is
  // sent from its own copy, which holds still while src_send is high as the macro requires
  always @(posedge dma_clk) begin
    if (!dma_resetn) begin
      snap_pending <= 1'b0;
      snap_send <= 1'b0;
      snap_hold <= {SNAP_WIDTH{1'b0}};
    end else begin
      if (dma_snap_strobe) begin
        snap_pending <= 1'b1;
      end
      if (snap_send) begin
        if (snap_rcv) begin
          snap_send <= 1'b0;
        end
      end else if ((snap_pending || dma_snap_strobe) && !snap_rcv) begin
        snap_hold <= dma_snap_payload;
        snap_send <= 1'b1;
        snap_pending <= 1'b0;
      end
    end
  end

  xpm_cdc_handshake #(
    .DEST_EXT_HSK (0),
    .DEST_SYNC_FF (2),
    .INIT_SYNC_FF (0),
    .SIM_ASSERT_CHK (0),
    .SRC_SYNC_FF (2),
    .WIDTH (SNAP_WIDTH)
  ) i_snap_cdc (
    .src_clk (dma_clk),
    .src_in (snap_hold),
    .src_send (snap_send),
    .src_rcv (snap_rcv),
    .dest_clk (clk),
    .dest_req (snap_req),
    .dest_ack (1'b0),
    .dest_out (snap_out));

endmodule
