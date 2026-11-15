/*
 * Simple dual-port RAM for block RAM inference: one write port, one
 * registered read port, one clock
 * A read of an address written in the same cycle returns the old contents
 */

`timescale 1ns/100ps

// keep_hierarchy: flattened, synthesis moves the read register into a
// neighbouring DSP block and then builds the memory from LUTs
(* keep_hierarchy = "yes" *)
module sdp_ram #(
  parameter integer WIDTH = 32,
  parameter integer ADDR_WIDTH = 10
) (
  input                       clk,
  input                       we,
  input      [ADDR_WIDTH-1:0] waddr,
  input      [WIDTH-1:0]      wdata,
  input      [ADDR_WIDTH-1:0] raddr,
  output reg [WIDTH-1:0]      rdata
);

  (* ram_style = "block" *)
  reg [WIDTH-1:0] mem [0:(1 << ADDR_WIDTH)-1];

  always @(posedge clk) begin
    rdata <= mem[raddr];
    if (we) begin
      mem[waddr] <= wdata;
    end
  end

endmodule
