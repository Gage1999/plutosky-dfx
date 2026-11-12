/*
 * Egress gate: static side of the RM output stream (RM-02)
 * Passes frames of exactly the latched size to the DMA and drives tlast
 * itself; a framing error or a forced close pads the frame with zero beats
 */

`timescale 1ns/100ps

module egress_gate (
  input             clk,
  input             resetn,

  input      [63:0] s_axis_tdata,
  input             s_axis_tvalid,
  output            s_axis_tready,
  input             s_axis_tlast,

  output reg [63:0] m_axis_tdata,
  output reg        m_axis_tvalid,
  input             m_axis_tready,
  output reg        m_axis_tlast,

  input             open,
  input      [16:0] frame_bytes,
  input             force_close,

  output            active,
  output            mid_frame,
  output reg        fault,
  output reg        bad_size,
  output reg        clear_open,
  output reg        frame_done,
  output reg        framing_error
);

  localparam [16:0] MIN_FRAME_BYTES = 17'd40;
  localparam [16:0] MAX_FRAME_BYTES = 17'd65536;

  localparam [1:0] CLOSED = 2'd0;
  localparam [1:0] PASSING = 2'd1;
  localparam [1:0] PADDING = 2'd2;

  reg  [ 1:0] state;
  reg         open_d;
  reg  [13:0] frame_beats;
  reg  [13:0] beat_index;

  wire        open_rise = open && !open_d;
  wire        size_valid = (frame_bytes[2:0] == 3'd0) && (frame_bytes >= MIN_FRAME_BYTES) &&
                           (frame_bytes <= MAX_FRAME_BYTES);
  wire        output_free = !m_axis_tvalid || m_axis_tready;
  wire        last_beat = (beat_index == frame_beats - 14'd1);

  assign mid_frame = (beat_index != 14'd0);
  assign active = (state != CLOSED) || m_axis_tvalid;

  // signals from the RM are meaningless while force_close is high
  assign s_axis_tready = (state == PASSING) && output_free && !force_close && (open || mid_frame);

  always @(posedge clk) begin
    if (!resetn) begin
      state <= CLOSED;
      open_d <= 1'b0;
      frame_beats <= 14'd0;
      beat_index <= 14'd0;
      m_axis_tdata <= 64'd0;
      m_axis_tvalid <= 1'b0;
      m_axis_tlast <= 1'b0;
      fault <= 1'b0;
      bad_size <= 1'b0;
      clear_open <= 1'b0;
      frame_done <= 1'b0;
      framing_error <= 1'b0;
    end else begin
      open_d <= open;
      clear_open <= 1'b0;
      frame_done <= 1'b0;
      framing_error <= 1'b0;

      if (output_free) begin
        m_axis_tvalid <= 1'b0;
      end

      if (state == PASSING) begin
        if (force_close) begin
          state <= mid_frame ? PADDING : CLOSED;
        end else if (s_axis_tvalid && s_axis_tready) begin
          m_axis_tdata <= s_axis_tdata;
          m_axis_tvalid <= 1'b1;
          m_axis_tlast <= last_beat;
          beat_index <= last_beat ? 14'd0 : beat_index + 14'd1;
          if (s_axis_tlast != last_beat) begin
            framing_error <= 1'b1;
            fault <= 1'b1;
            clear_open <= 1'b1;
            state <= last_beat ? CLOSED : PADDING;
          end else if (last_beat) begin
            frame_done <= 1'b1;
          end
        end else if (!open && !mid_frame) begin
          state <= CLOSED;
        end
      end else if (open_rise && !force_close) begin
        // a new open abandons unfinished padding and any beat still on offer:
        // with the DMA stopped they would never drain and the gate would stay shut
        m_axis_tvalid <= 1'b0;
        beat_index <= 14'd0;
        if (size_valid) begin
          frame_beats <= frame_bytes[16:3];
          fault <= 1'b0;
          bad_size <= 1'b0;
          state <= PASSING;
        end else begin
          bad_size <= 1'b1;
          clear_open <= 1'b1;
          state <= CLOSED;
        end
      end else if (state == PADDING && output_free) begin
        m_axis_tdata <= 64'd0;
        m_axis_tvalid <= 1'b1;
        m_axis_tlast <= last_beat;
        beat_index <= last_beat ? 14'd0 : beat_index + 14'd1;
        if (last_beat) begin
          state <= CLOSED;
        end
      end
    end
  end

endmodule
