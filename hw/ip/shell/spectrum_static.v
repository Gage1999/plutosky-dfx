/*
 * The spectrum module as a fixed cell of the static design
 * Holds spectrum_v1 unchanged behind the port names and interface
 * attributes the block design needs; it is driven by a shell of its own
 */

`timescale 1ns/100ps

module spectrum_static #(
  parameter [31:0] BUILD_ID = 32'h00000000,
  parameter integer CLK_HZ = 100000000
) (
  // Vivado block design reads these: without them it treats the three bus
  // interfaces as clockless
  (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 rm_clk CLK" *)
  (* X_INTERFACE_PARAMETER = "ASSOCIATED_BUSIF s_axis:m_axis:s_axil, ASSOCIATED_RESET rm_resetn" *)
  input             rm_clk,
  input             rm_resetn,

  input      [63:0] s_axis_tdata,
  input      [63:0] s_axis_tuser,
  input             s_axis_tvalid,
  output            s_axis_tready,
  input             s_axis_tlast,

  output     [63:0] m_axis_tdata,
  output            m_axis_tvalid,
  input             m_axis_tready,
  output            m_axis_tlast,

  input      [15:0] s_axil_awaddr,
  input             s_axil_awvalid,
  output            s_axil_awready,
  input      [31:0] s_axil_wdata,
  input      [ 3:0] s_axil_wstrb,
  input             s_axil_wvalid,
  output            s_axil_wready,
  output     [ 1:0] s_axil_bresp,
  output            s_axil_bvalid,
  input             s_axil_bready,
  input      [15:0] s_axil_araddr,
  input             s_axil_arvalid,
  output            s_axil_arready,
  output     [31:0] s_axil_rdata,
  output     [ 1:0] s_axil_rresp,
  output            s_axil_rvalid,
  input             s_axil_rready,

  output            irq
);

  spectrum_v1 #(
    .BUILD_ID (BUILD_ID),
    .CLK_HZ (CLK_HZ)
  ) i_spectrum (
    .rm_clk (rm_clk),
    .rm_resetn (rm_resetn),
    .s_axis_tdata (s_axis_tdata),
    .s_axis_tuser (s_axis_tuser),
    .s_axis_tvalid (s_axis_tvalid),
    .s_axis_tready (s_axis_tready),
    .s_axis_tlast (s_axis_tlast),
    .m_axis_tdata (m_axis_tdata),
    .m_axis_tvalid (m_axis_tvalid),
    .m_axis_tready (m_axis_tready),
    .m_axis_tlast (m_axis_tlast),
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
    .irq (irq));

endmodule
