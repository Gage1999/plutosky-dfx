/*
 * Static shell around the reconfigurable partition: shell_ctrl, the
 * decoupler and both stream gates wired together as one block
 * Every signal that reaches the partition leaves through this module, so
 * its RM-facing ports are the complete partition boundary
 */

`timescale 1ns/100ps

module shell_top (
  // Vivado block design reads these: without them it treats rm_resetn as
  // asynchronous and the RM-facing interfaces as clockless
  (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 clk CLK" *)
  (* X_INTERFACE_PARAMETER = "ASSOCIATED_BUSIF s_axil_shell:s_axil_bridge:s_axil_window:m_axil_rm:m_axis_rm:s_axis_rm:m_axis_dma:s_axis_adc, ASSOCIATED_RESET resetn:rm_resetn" *)
  input             clk,
  input             resetn,

  input      [15:0] s_axil_shell_awaddr,
  input             s_axil_shell_awvalid,
  output            s_axil_shell_awready,
  input      [31:0] s_axil_shell_wdata,
  input      [ 3:0] s_axil_shell_wstrb,
  input             s_axil_shell_wvalid,
  output            s_axil_shell_wready,
  output     [ 1:0] s_axil_shell_bresp,
  output            s_axil_shell_bvalid,
  input             s_axil_shell_bready,
  input      [15:0] s_axil_shell_araddr,
  input             s_axil_shell_arvalid,
  output            s_axil_shell_arready,
  output     [31:0] s_axil_shell_rdata,
  output     [ 1:0] s_axil_shell_rresp,
  output            s_axil_shell_rvalid,
  input             s_axil_shell_rready,

  input      [11:0] s_axil_bridge_awaddr,
  input             s_axil_bridge_awvalid,
  output            s_axil_bridge_awready,
  input      [31:0] s_axil_bridge_wdata,
  input      [ 3:0] s_axil_bridge_wstrb,
  input             s_axil_bridge_wvalid,
  output            s_axil_bridge_wready,
  output     [ 1:0] s_axil_bridge_bresp,
  output            s_axil_bridge_bvalid,
  input             s_axil_bridge_bready,
  input      [11:0] s_axil_bridge_araddr,
  input             s_axil_bridge_arvalid,
  output            s_axil_bridge_arready,
  output     [31:0] s_axil_bridge_rdata,
  output     [ 1:0] s_axil_bridge_rresp,
  output            s_axil_bridge_rvalid,
  input             s_axil_bridge_rready,

  input      [15:0] s_axil_window_awaddr,
  input             s_axil_window_awvalid,
  output            s_axil_window_awready,
  input      [31:0] s_axil_window_wdata,
  input      [ 3:0] s_axil_window_wstrb,
  input             s_axil_window_wvalid,
  output            s_axil_window_wready,
  output     [ 1:0] s_axil_window_bresp,
  output            s_axil_window_bvalid,
  input             s_axil_window_bready,
  input      [15:0] s_axil_window_araddr,
  input             s_axil_window_arvalid,
  output            s_axil_window_arready,
  output     [31:0] s_axil_window_rdata,
  output     [ 1:0] s_axil_window_rresp,
  output            s_axil_window_rvalid,
  input             s_axil_window_rready,

  output            irq_shell,
  output            irq_rm,

  input      [63:0] s_axis_adc_tdata,
  input             s_axis_adc_tvalid,
  input             adc_lost,

  output     [63:0] m_axis_dma_tdata,
  output            m_axis_dma_tvalid,
  input             m_axis_dma_tready,
  output            m_axis_dma_tlast,

  output            rm_resetn,

  output     [15:0] m_axil_rm_awaddr,
  output            m_axil_rm_awvalid,
  input             m_axil_rm_awready,
  output     [31:0] m_axil_rm_wdata,
  output     [ 3:0] m_axil_rm_wstrb,
  output            m_axil_rm_wvalid,
  input             m_axil_rm_wready,
  input      [ 1:0] m_axil_rm_bresp,
  input             m_axil_rm_bvalid,
  output            m_axil_rm_bready,
  output     [15:0] m_axil_rm_araddr,
  output            m_axil_rm_arvalid,
  input             m_axil_rm_arready,
  input      [31:0] m_axil_rm_rdata,
  input      [ 1:0] m_axil_rm_rresp,
  input             m_axil_rm_rvalid,
  output            m_axil_rm_rready,

  input             rm_irq,

  output     [63:0] m_axis_rm_tdata,
  output     [63:0] m_axis_rm_tuser,
  output            m_axis_rm_tvalid,
  input             m_axis_rm_tready,
  output            m_axis_rm_tlast,

  input      [63:0] s_axis_rm_tdata,
  input             s_axis_rm_tvalid,
  output            s_axis_rm_tready,
  input             s_axis_rm_tlast
);

  wire        decouple;
  wire        decoupled;
  wire        decoupled_write;
  wire        decoupled_read;
  wire        rm_timeout;

  wire        ingress_open;
  wire [ 1:0] ingress_channel_enable;
  wire        ingress_active;
  wire        ingress_beat_delivered;
  wire        ingress_beat_dropped;
  wire        ingress_overflow;

  wire        egress_open;
  wire [16:0] egress_frame_bytes;
  wire        egress_active;
  wire        egress_mid_frame;
  wire        egress_fault;
  wire        egress_bad_size;
  wire        egress_clear_open;
  wire        egress_frame_done;
  wire        egress_framing_error;

  shell_ctrl i_ctrl (
    .clk (clk),
    .resetn (resetn),
    .s_axil_awaddr (s_axil_shell_awaddr),
    .s_axil_awvalid (s_axil_shell_awvalid),
    .s_axil_awready (s_axil_shell_awready),
    .s_axil_wdata (s_axil_shell_wdata),
    .s_axil_wstrb (s_axil_shell_wstrb),
    .s_axil_wvalid (s_axil_shell_wvalid),
    .s_axil_wready (s_axil_shell_wready),
    .s_axil_bresp (s_axil_shell_bresp),
    .s_axil_bvalid (s_axil_shell_bvalid),
    .s_axil_bready (s_axil_shell_bready),
    .s_axil_araddr (s_axil_shell_araddr),
    .s_axil_arvalid (s_axil_shell_arvalid),
    .s_axil_arready (s_axil_shell_arready),
    .s_axil_rdata (s_axil_shell_rdata),
    .s_axil_rresp (s_axil_shell_rresp),
    .s_axil_rvalid (s_axil_shell_rvalid),
    .s_axil_rready (s_axil_shell_rready),
    .s_axil_bridge_awaddr (s_axil_bridge_awaddr),
    .s_axil_bridge_awvalid (s_axil_bridge_awvalid),
    .s_axil_bridge_awready (s_axil_bridge_awready),
    .s_axil_bridge_wdata (s_axil_bridge_wdata),
    .s_axil_bridge_wstrb (s_axil_bridge_wstrb),
    .s_axil_bridge_wvalid (s_axil_bridge_wvalid),
    .s_axil_bridge_wready (s_axil_bridge_wready),
    .s_axil_bridge_bresp (s_axil_bridge_bresp),
    .s_axil_bridge_bvalid (s_axil_bridge_bvalid),
    .s_axil_bridge_bready (s_axil_bridge_bready),
    .s_axil_bridge_araddr (s_axil_bridge_araddr),
    .s_axil_bridge_arvalid (s_axil_bridge_arvalid),
    .s_axil_bridge_arready (s_axil_bridge_arready),
    .s_axil_bridge_rdata (s_axil_bridge_rdata),
    .s_axil_bridge_rresp (s_axil_bridge_rresp),
    .s_axil_bridge_rvalid (s_axil_bridge_rvalid),
    .s_axil_bridge_rready (s_axil_bridge_rready),
    .irq (irq_shell),
    .rm_resetn (rm_resetn),
    .decouple (decouple),
    .decoupled (decoupled),
    .decoupled_write (decoupled_write),
    .decoupled_read (decoupled_read),
    .rm_timeout (rm_timeout),
    .ingress_open (ingress_open),
    .ingress_channel_enable (ingress_channel_enable),
    .ingress_active (ingress_active),
    .ingress_beat_delivered (ingress_beat_delivered),
    .ingress_beat_dropped (ingress_beat_dropped),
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
    .s_axil_awaddr (s_axil_window_awaddr),
    .s_axil_awvalid (s_axil_window_awvalid),
    .s_axil_awready (s_axil_window_awready),
    .s_axil_wdata (s_axil_window_wdata),
    .s_axil_wstrb (s_axil_window_wstrb),
    .s_axil_wvalid (s_axil_window_wvalid),
    .s_axil_wready (s_axil_window_wready),
    .s_axil_bresp (s_axil_window_bresp),
    .s_axil_bvalid (s_axil_window_bvalid),
    .s_axil_bready (s_axil_window_bready),
    .s_axil_araddr (s_axil_window_araddr),
    .s_axil_arvalid (s_axil_window_arvalid),
    .s_axil_arready (s_axil_window_arready),
    .s_axil_rdata (s_axil_window_rdata),
    .s_axil_rresp (s_axil_window_rresp),
    .s_axil_rvalid (s_axil_window_rvalid),
    .s_axil_rready (s_axil_window_rready),
    .m_axil_awaddr (m_axil_rm_awaddr),
    .m_axil_awvalid (m_axil_rm_awvalid),
    .m_axil_awready (m_axil_rm_awready),
    .m_axil_wdata (m_axil_rm_wdata),
    .m_axil_wstrb (m_axil_rm_wstrb),
    .m_axil_wvalid (m_axil_rm_wvalid),
    .m_axil_wready (m_axil_rm_wready),
    .m_axil_bresp (m_axil_rm_bresp),
    .m_axil_bvalid (m_axil_rm_bvalid),
    .m_axil_bready (m_axil_rm_bready),
    .m_axil_araddr (m_axil_rm_araddr),
    .m_axil_arvalid (m_axil_rm_arvalid),
    .m_axil_arready (m_axil_rm_arready),
    .m_axil_rdata (m_axil_rm_rdata),
    .m_axil_rresp (m_axil_rm_rresp),
    .m_axil_rvalid (m_axil_rm_rvalid),
    .m_axil_rready (m_axil_rm_rready),
    .rm_irq (rm_irq),
    .irq (irq_rm),
    .decouple (decouple),
    .decoupled (decoupled),
    .decoupled_write (decoupled_write),
    .decoupled_read (decoupled_read),
    .timed_out (rm_timeout));

  ingress_gate i_ingress (
    .clk (clk),
    .resetn (resetn),
    .s_axis_tdata (s_axis_adc_tdata),
    .s_axis_tvalid (s_axis_adc_tvalid),
    .s_overflow (adc_lost),
    .m_axis_tdata (m_axis_rm_tdata),
    .m_axis_tuser (m_axis_rm_tuser),
    .m_axis_tvalid (m_axis_rm_tvalid),
    .m_axis_tready (m_axis_rm_tready),
    .m_axis_tlast (m_axis_rm_tlast),
    .open (ingress_open),
    .channel_enable (ingress_channel_enable),
    .active (ingress_active),
    .beat_delivered (ingress_beat_delivered),
    .beat_dropped (ingress_beat_dropped),
    .overflow (ingress_overflow));

  egress_gate i_egress (
    .clk (clk),
    .resetn (resetn),
    .s_axis_tdata (s_axis_rm_tdata),
    .s_axis_tvalid (s_axis_rm_tvalid),
    .s_axis_tready (s_axis_rm_tready),
    .s_axis_tlast (s_axis_rm_tlast),
    .m_axis_tdata (m_axis_dma_tdata),
    .m_axis_tvalid (m_axis_dma_tvalid),
    .m_axis_tready (m_axis_dma_tready),
    .m_axis_tlast (m_axis_dma_tlast),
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

endmodule
