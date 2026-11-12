/*
 * Ingress gate: static side of the RM input stream (RM-01)
 * Adds the per-beat sideband, offers each sample instant to the RM for one
 * cycle and drops it if the RM is not ready, so the ADC path never stalls
 */

`timescale 1ns/100ps

module ingress_gate (
  input             clk,
  input             resetn,

  input      [63:0] s_axis_tdata,
  input             s_axis_tvalid,
  input             s_overflow,

  output reg [63:0] m_axis_tdata,
  output reg [63:0] m_axis_tuser,
  output reg        m_axis_tvalid,
  input             m_axis_tready,
  output            m_axis_tlast,

  input             open,
  input      [ 1:0] channel_enable,

  output reg        active,
  output reg        beat_delivered,
  output reg        beat_dropped,
  output reg        overflow
);

  reg  [47:0] sample_index;
  reg  [ 1:0] channels;
  reg         discontinuity_pending;

  wire        offer_refused = m_axis_tvalid && !m_axis_tready;
  wire [ 1:0] offer_channels = active ? channels : channel_enable;
  wire [47:0] offer_index = active ? sample_index : 48'd0;
  wire        offer_discontinuity = !active || discontinuity_pending || offer_refused || s_overflow;

  assign m_axis_tlast = 1'b0;

  always @(posedge clk) begin
    if (!resetn) begin
      m_axis_tdata <= 64'd0;
      m_axis_tuser <= 64'd0;
      m_axis_tvalid <= 1'b0;
      active <= 1'b0;
      beat_delivered <= 1'b0;
      beat_dropped <= 1'b0;
      overflow <= 1'b0;
      sample_index <= 48'd0;
      channels <= 2'b00;
      discontinuity_pending <= 1'b0;
    end else begin
      beat_delivered <= m_axis_tvalid && m_axis_tready;
      beat_dropped <= offer_refused;
      overflow <= s_overflow;

      // an offer lasts one cycle: holding it would back up the sample stream
      m_axis_tvalid <= 1'b0;

      if (offer_refused || s_overflow) begin
        discontinuity_pending <= 1'b1;
      end

      if (!open) begin
        active <= 1'b0;
        discontinuity_pending <= 1'b0;
      end else if (s_axis_tvalid) begin
        active <= 1'b1;
        channels <= offer_channels;
        sample_index <= offer_index + 48'd1;
        discontinuity_pending <= 1'b0;
        m_axis_tvalid <= 1'b1;
        m_axis_tdata <= {offer_channels[1] ? s_axis_tdata[63:32] : 32'd0,
                         offer_channels[0] ? s_axis_tdata[31:0] : 32'd0};
        m_axis_tuser <= {13'd0, offer_channels, offer_discontinuity, offer_index};
      end
    end
  end

endmodule
