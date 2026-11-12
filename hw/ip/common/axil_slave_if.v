/*
 * AXI4-Lite slave front end shared by the register blocks and the decoupler
 * Turns the five AXI channels into one write request and one read request,
 * each held until the user logic reports it done; every response is OKAY
 */

`timescale 1ns/100ps

module axil_slave_if #(
  parameter integer ADDR_WIDTH = 16
) (
  input                       clk,
  input                       resetn,

  input      [ADDR_WIDTH-1:0] s_axil_awaddr,
  input                       s_axil_awvalid,
  output                      s_axil_awready,
  input      [31:0]           s_axil_wdata,
  input      [ 3:0]           s_axil_wstrb,
  input                       s_axil_wvalid,
  output                      s_axil_wready,
  output     [ 1:0]           s_axil_bresp,
  output reg                  s_axil_bvalid,
  input                       s_axil_bready,
  input      [ADDR_WIDTH-1:0] s_axil_araddr,
  input                       s_axil_arvalid,
  output                      s_axil_arready,
  output reg [31:0]           s_axil_rdata,
  output     [ 1:0]           s_axil_rresp,
  output reg                  s_axil_rvalid,
  input                       s_axil_rready,

  output                      wr_req,
  output reg [ADDR_WIDTH-1:0] wr_addr,
  output reg [31:0]           wr_data,
  input                       wr_done,
  output                      rd_req,
  output reg [ADDR_WIDTH-1:0] rd_addr,
  input      [31:0]           rd_data,
  input                       rd_done
);

  reg aw_held;
  reg w_held;
  reg ar_held;

  // wstrb is ignored: only 32-bit word accesses are allowed
  wire unused = &{1'b0, s_axil_wstrb};

  // each channel is taken on its own: waiting for awvalid and wvalid together
  // deadlocks against a master that sends the address first
  assign s_axil_awready = !aw_held;
  assign s_axil_wready = !w_held;
  assign s_axil_arready = !ar_held;
  assign s_axil_bresp = 2'b00;
  assign s_axil_rresp = 2'b00;

  assign wr_req = aw_held && w_held && !s_axil_bvalid;
  assign rd_req = ar_held && !s_axil_rvalid;

  always @(posedge clk) begin
    if (!resetn) begin
      aw_held <= 1'b0;
      w_held <= 1'b0;
      ar_held <= 1'b0;
      wr_addr <= {ADDR_WIDTH{1'b0}};
      wr_data <= 32'd0;
      rd_addr <= {ADDR_WIDTH{1'b0}};
      s_axil_bvalid <= 1'b0;
      s_axil_rvalid <= 1'b0;
      s_axil_rdata <= 32'd0;
    end else begin
      if (s_axil_awvalid && s_axil_awready) begin
        aw_held <= 1'b1;
        wr_addr <= s_axil_awaddr;
      end
      if (s_axil_wvalid && s_axil_wready) begin
        w_held <= 1'b1;
        wr_data <= s_axil_wdata;
      end
      if (wr_req && wr_done) begin
        aw_held <= 1'b0;
        w_held <= 1'b0;
        s_axil_bvalid <= 1'b1;
      end else if (s_axil_bready) begin
        s_axil_bvalid <= 1'b0;
      end

      if (s_axil_arvalid && s_axil_arready) begin
        ar_held <= 1'b1;
        rd_addr <= s_axil_araddr;
      end
      if (rd_req && rd_done) begin
        ar_held <= 1'b0;
        s_axil_rvalid <= 1'b1;
        s_axil_rdata <= rd_data;
      end else if (s_axil_rready) begin
        s_axil_rvalid <= 1'b0;
      end
    end
  end

endmodule
