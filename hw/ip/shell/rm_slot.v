/*
 * Placeholder for the reconfigurable partition (RM ABI 1.0 ports)
 * The static design is synthesized around this empty module, and the DFX
 * flow replaces its cell with a real RM netlist before implementation
 */

`timescale 1ns/100ps

module rm_slot (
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

  // never implemented: the cell is emptied before any RM is read into it
  assign s_axis_tready = 'd0;
  assign m_axis_tdata = 'd0;
  assign m_axis_tvalid = 'd0;
  assign m_axis_tlast = 'd0;
  assign s_axil_awready = 'd0;
  assign s_axil_wready = 'd0;
  assign s_axil_bresp = 'd0;
  assign s_axil_bvalid = 'd0;
  assign s_axil_arready = 'd0;
  assign s_axil_rdata = 'd0;
  assign s_axil_rresp = 'd0;
  assign s_axil_rvalid = 'd0;
  assign irq = 'd0;

endmodule
