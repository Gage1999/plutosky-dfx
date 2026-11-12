/*
 * Clock crossing for the RM input tee: moves each ADC sample instant from
 * the sample clock to the fixed shell clock through a Xilinx XPM FIFO
 * Never stalls the ADC side: an instant that finds the FIFO full is lost,
 * and the next instant that does get through carries the lost mark
 * Port names avoid data, valid and overflow: ADI's interface definitions
 * claim ports with those words in a block design
 */

`timescale 1ns/100ps

module ingress_cdc (
  input             adc_clk,
  input             adc_rst,
  input             adc_strobe,
  input      [15:0] adc_i0,
  input      [15:0] adc_q0,
  input      [15:0] adc_i1,
  input      [15:0] adc_q1,

  input             clk,
  output     [63:0] m_axis_tdata,
  output            m_axis_tvalid,
  output            m_lost
);

  wire        full;
  wire        wr_rst_busy;
  wire        empty;
  wire        rd_rst_busy;
  wire [64:0] dout;

  reg         lost_pending = 1'b0;

  wire        wr_en = adc_strobe && !full && !wr_rst_busy;

  always @(posedge adc_clk) begin
    if (adc_rst) begin
      lost_pending <= 1'b0;
    end else if (wr_en) begin
      lost_pending <= 1'b0;
    end else if (adc_strobe && full) begin
      lost_pending <= 1'b1;
    end
  end

  assign m_axis_tvalid = !empty && !rd_rst_busy;
  assign m_axis_tdata = dout[63:0];
  assign m_lost = m_axis_tvalid && dout[64];

  // rst must be synchronous to wr_clk: the macro's reset sequencer samples it there
  xpm_fifo_async #(
    .FIFO_MEMORY_TYPE ("distributed"),
    .FIFO_WRITE_DEPTH (16),
    .WRITE_DATA_WIDTH (65),
    .READ_DATA_WIDTH (65),
    .READ_MODE ("fwft"),
    .FIFO_READ_LATENCY (0),
    .CDC_SYNC_STAGES (2),
    .RELATED_CLOCKS (0),
    .USE_ADV_FEATURES ("0000"),
    .DOUT_RESET_VALUE ("0")
  ) i_fifo (
    .sleep (1'b0),
    .rst (adc_rst),
    .wr_clk (adc_clk),
    .wr_en (wr_en),
    .din ({lost_pending, adc_q1, adc_i1, adc_q0, adc_i0}),
    .full (full),
    .prog_full (),
    .wr_data_count (),
    .overflow (),
    .wr_rst_busy (wr_rst_busy),
    .almost_full (),
    .wr_ack (),
    .rd_clk (clk),
    .rd_en (m_axis_tvalid),
    .dout (dout),
    .empty (empty),
    .prog_empty (),
    .rd_data_count (),
    .underflow (),
    .rd_rst_busy (rd_rst_busy),
    .almost_empty (),
    .data_valid (),
    .injectsbiterr (1'b0),
    .injectdbiterr (1'b0),
    .sbiterr (),
    .dbiterr ());

endmodule
