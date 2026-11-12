/*
 * AXI4-Lite master for test benches: blocking read and write tasks that
 * check for an OKAY response within max_cycles
 */

`timescale 1ns/100ps

module axil_master_bfm #(
  parameter integer ADDR_WIDTH = 16
) (
  input                       clk,
  output reg [ADDR_WIDTH-1:0] awaddr = {ADDR_WIDTH{1'b0}},
  output reg                  awvalid = 1'b0,
  input                       awready,
  output reg [31:0]           wdata = 32'd0,
  output reg                  wvalid = 1'b0,
  input                       wready,
  input      [ 1:0]           bresp,
  input                       bvalid,
  output reg                  bready = 1'b0,
  output reg [ADDR_WIDTH-1:0] araddr = {ADDR_WIDTH{1'b0}},
  output reg                  arvalid = 1'b0,
  input                       arready,
  input      [31:0]           rdata,
  input      [ 1:0]           rresp,
  input                       rvalid,
  output reg                  rready = 1'b0
);

  integer max_cycles = 16;

  task write(input [ADDR_WIDTH-1:0] addr, input [31:0] data);
    integer cycles;
    reg     done;
    begin
      awaddr <= addr;
      awvalid <= 1'b1;
      wdata <= data;
      wvalid <= 1'b1;
      bready <= 1'b1;
      cycles = 0;
      done = 1'b0;
      while (!done) begin
        @(posedge clk);
        cycles = cycles + 1;
        if (awvalid && awready) awvalid <= 1'b0;
        if (wvalid && wready) wvalid <= 1'b0;
        if (bvalid && bready) begin
          done = 1'b1;
          bready <= 1'b0;
          if (bresp !== 2'b00) begin
            $display("FAIL at %0t: write response not OKAY", $time);
            $fatal(1);
          end
        end
        if (cycles > max_cycles) begin
          $display("FAIL at %0t: write to %h not answered in %0d cycles", $time, addr, max_cycles);
          $fatal(1);
        end
      end
    end
  endtask

  task read(input [ADDR_WIDTH-1:0] addr, output [31:0] data);
    integer cycles;
    reg     done;
    begin
      araddr <= addr;
      arvalid <= 1'b1;
      rready <= 1'b1;
      cycles = 0;
      done = 1'b0;
      while (!done) begin
        @(posedge clk);
        cycles = cycles + 1;
        if (arvalid && arready) arvalid <= 1'b0;
        if (rvalid && rready) begin
          done = 1'b1;
          rready <= 1'b0;
          data = rdata;
          if (rresp !== 2'b00) begin
            $display("FAIL at %0t: read response not OKAY", $time);
            $fatal(1);
          end
        end
        if (cycles > max_cycles) begin
          $display("FAIL at %0t: read of %h not answered in %0d cycles", $time, addr, max_cycles);
          $fatal(1);
        end
      end
    end
  endtask

endmodule
