/*
 * null-v1 reconfigurable module (RM ABI 1.0, module ID 0x0001)
 * Health and transport test with no RF processing: counts input beats,
 * discards their data and emits TEST_U64 frames on a timer
 * Serves as the boot-time module and the rollback target
 */

`timescale 1ns/100ps

module null_v1 #(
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

  output reg [63:0] m_axis_tdata,
  output reg        m_axis_tvalid,
  input             m_axis_tready,
  output reg        m_axis_tlast,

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

  localparam [31:0] MAGIC = 32'h594B5350;
  localparam [ 7:0] ABI_MAJOR = 8'd1;
  localparam [ 7:0] ABI_MINOR = 8'd0;
  localparam [ 7:0] HEADER_BYTES = 8'd32;
  localparam [15:0] MODULE_ID = 16'h0001;
  localparam [23:0] MODULE_VERSION = 24'h010000;
  localparam [15:0] PAYLOAD_FORMAT_TEST_U64 = 16'h0001;
  // channels_supported = 3, TIMER_FLUSH, EXTENSION
  localparam [31:0] CAPABILITIES = 32'h0000000F;
  localparam [15:0] ERROR_INVALID_CONFIG = 16'h0001;

  localparam [31:0] EXT_VERSION = 32'h00000100;
  localparam [ 9:0] REG_EXT_VERSION = 10'h040;
  localparam [ 9:0] REG_FRAME_PERIOD_US = 10'h041;
  localparam [ 9:0] REG_PAYLOAD_WORDS = 10'h042;
  localparam [31:0] DEFAULT_FRAME_PERIOD_US = 32'd100000;
  localparam [15:0] DEFAULT_PAYLOAD_WORDS = 16'd508;
  // 32-byte header plus 8188 words is the 65536-byte FRAME_BYTES limit
  localparam [15:0] MAX_PAYLOAD_WORDS = 16'd8188;

  localparam integer CYCLES_PER_US = CLK_HZ / 1000000;
  localparam integer PRESCALE_WIDTH = (CYCLES_PER_US > 1) ? $clog2(CYCLES_PER_US) : 1;
  localparam integer PRESCALE_LAST_CYCLE = CYCLES_PER_US - 1;
  localparam [PRESCALE_WIDTH-1:0] PRESCALE_LAST = PRESCALE_LAST_CYCLE[PRESCALE_WIDTH-1:0];

  localparam [31:0] SELFTEST_SEQUENCE = 32'hA5A55A5A;
  localparam [ 8:0] SELFTEST_WORDS = 9'd256;
  localparam [31:0] SELFTEST_SEED = 32'hFFFFFFFF;
  localparam [31:0] SELFTEST_POLYNOMIAL = 32'h04C11DB7;
  localparam [31:0] SELFTEST_EXPECTED = 32'hD8E44FA1;

  localparam [2:0] GEN_IDLE = 3'd0;
  localparam [2:0] GEN_HEADER0 = 3'd1;
  localparam [2:0] GEN_HEADER1 = 3'd2;
  localparam [2:0] GEN_HEADER2 = 3'd3;
  localparam [2:0] GEN_HEADER3 = 3'd4;
  localparam [2:0] GEN_PAYLOAD = 3'd5;

  wire        run;
  wire        selftest_start;
  wire [11:0] ext_waddr;
  wire [31:0] ext_wdata;
  wire        ext_wen;
  wire [11:0] ext_raddr;
  reg  [31:0] ext_rdata;

  reg  [31:0] reg_frame_period_us;
  reg  [15:0] reg_payload_words;

  reg         running;
  reg         start_armed;
  reg         error_valid;
  reg  [31:0] frame_period_us;
  reg  [15:0] payload_words;
  reg  [PRESCALE_WIDTH-1:0] prescale;
  reg  [31:0] period_count;
  reg         frame_dropped;

  reg  [ 2:0] gen_state;
  reg  [31:0] frame_sequence;
  reg  [15:0] word_index;
  reg  [47:0] last_sample_index;
  reg         discontinuity_pending;
  reg         dropped_pending;
  reg  [47:0] header_sample_index;
  reg         header_discontinuity;
  reg         header_dropped;

  reg         selftest_active;
  reg  [ 8:0] selftest_index;
  reg  [31:0] selftest_signature;
  reg         selftest_done;
  reg         selftest_pass;

  wire        unused = &{1'b0, s_axis_tdata, s_axis_tuser[63:49], s_axis_tlast, ext_waddr[1:0],
                         ext_raddr[1:0], ext_wdata[31:16]};

  wire        config_valid = (reg_frame_period_us != 32'd0) && (reg_payload_words != 16'd0) &&
                             (reg_payload_words <= MAX_PAYLOAD_WORDS);
  wire [31:0] frame_bytes = {13'd0, reg_payload_words, 3'd0} + 32'd32;
  wire        gen_busy = (gen_state != GEN_IDLE) || m_axis_tvalid;
  wire        idle = !running && !gen_busy;
  wire        input_beat = s_axis_tvalid && s_axis_tready;
  wire        frame_out = m_axis_tvalid && m_axis_tready && m_axis_tlast;
  wire        us_tick = (prescale == PRESCALE_LAST);
  wire        frame_tick = us_tick && (period_count == frame_period_us - 32'd1);
  wire        last_word = (word_index == payload_words - 16'd1);
  wire [63:0] selftest_word = test_word(SELFTEST_SEQUENCE, {7'd0, selftest_index});
  wire [ 7:0] header_flags = {6'd0, header_dropped, header_discontinuity};

  // must follow run combinationally: quiesce requires tready to drop at once
  assign s_axis_tready = running && run;

  /* TEST_U64 payload word k of frame `seq`; shared by the output and the self-test. */
  function [63:0] test_word(input [31:0] seq, input [15:0] k);
    begin
      test_word = {seq, 16'd0, k};
    end
  endfunction

  rm_ctrl #(
    .MODULE_ID (MODULE_ID),
    .MODULE_VERSION (MODULE_VERSION),
    .BUILD_ID (BUILD_ID),
    .CAPABILITIES (CAPABILITIES)
  ) i_ctrl (
    .clk (rm_clk),
    .resetn (rm_resetn),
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
    .irq (irq),
    .run (run),
    .selftest_start (selftest_start),
    .idle (idle),
    .selftest_done (selftest_done),
    .selftest_pass (selftest_pass),
    .selftest_signature (selftest_signature),
    .frame_bytes (frame_bytes),
    .error_valid (error_valid),
    .error_code (ERROR_INVALID_CONFIG),
    .input_beat (input_beat),
    .frame_out (frame_out),
    .frame_dropped (frame_dropped),
    .frame_saturated (1'b0),
    .irq_module (16'd0),
    .ext_waddr (ext_waddr),
    .ext_wdata (ext_wdata),
    .ext_wen (ext_wen),
    .ext_raddr (ext_raddr),
    .ext_rdata (ext_rdata));

  always @(*) begin
    case (ext_raddr[11:2])
      REG_EXT_VERSION: ext_rdata = EXT_VERSION;
      REG_FRAME_PERIOD_US: ext_rdata = reg_frame_period_us;
      REG_PAYLOAD_WORDS: ext_rdata = {16'd0, reg_payload_words};
      default: ext_rdata = 32'd0;
    endcase
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      reg_frame_period_us <= DEFAULT_FRAME_PERIOD_US;
      reg_payload_words <= DEFAULT_PAYLOAD_WORDS;
    end else if (ext_wen) begin
      case (ext_waddr[11:2])
        REG_FRAME_PERIOD_US: reg_frame_period_us <= ext_wdata;
        REG_PAYLOAD_WORDS: reg_payload_words <= ext_wdata[15:0];
        default: ;
      endcase
    end
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      running <= 1'b0;
      start_armed <= 1'b1;
      error_valid <= 1'b0;
      frame_period_us <= DEFAULT_FRAME_PERIOD_US;
      payload_words <= DEFAULT_PAYLOAD_WORDS;
      prescale <= {PRESCALE_WIDTH{1'b0}};
      period_count <= 32'd0;
      frame_dropped <= 1'b0;
      gen_state <= GEN_IDLE;
      frame_sequence <= 32'd0;
      word_index <= 16'd0;
      last_sample_index <= 48'd0;
      discontinuity_pending <= 1'b0;
      dropped_pending <= 1'b0;
      header_sample_index <= 48'd0;
      header_discontinuity <= 1'b0;
      header_dropped <= 1'b0;
      m_axis_tdata <= 64'd0;
      m_axis_tvalid <= 1'b0;
      m_axis_tlast <= 1'b0;
    end else begin
      error_valid <= 1'b0;
      frame_dropped <= 1'b0;

      if (!m_axis_tvalid || m_axis_tready) begin
        m_axis_tvalid <= 1'b0;
        m_axis_tlast <= 1'b0;
        case (gen_state)
          GEN_HEADER0: begin
            m_axis_tdata <= {header_flags, HEADER_BYTES, ABI_MINOR, ABI_MAJOR, MAGIC};
            m_axis_tvalid <= 1'b1;
            gen_state <= GEN_HEADER1;
          end
          GEN_HEADER1: begin
            m_axis_tdata <= {frame_sequence, PAYLOAD_FORMAT_TEST_U64, MODULE_ID};
            m_axis_tvalid <= 1'b1;
            gen_state <= GEN_HEADER2;
          end
          GEN_HEADER2: begin
            m_axis_tdata <= {16'd0, header_sample_index};
            m_axis_tvalid <= 1'b1;
            gen_state <= GEN_HEADER3;
          end
          GEN_HEADER3: begin
            m_axis_tdata <= {32'd0, 13'd0, payload_words, 3'd0};
            m_axis_tvalid <= 1'b1;
            word_index <= 16'd0;
            gen_state <= GEN_PAYLOAD;
          end
          GEN_PAYLOAD: begin
            m_axis_tdata <= test_word(frame_sequence, word_index);
            m_axis_tvalid <= 1'b1;
            m_axis_tlast <= last_word;
            word_index <= word_index + 16'd1;
            if (last_word) begin
              frame_sequence <= frame_sequence + 32'd1;
              gen_state <= GEN_IDLE;
            end
          end
          default: ;
        endcase
      end

      if (!run) begin
        running <= 1'b0;
        start_armed <= 1'b1;
      end else if (running) begin
        if (us_tick) begin
          prescale <= {PRESCALE_WIDTH{1'b0}};
          period_count <= frame_tick ? 32'd0 : period_count + 32'd1;
        end else begin
          prescale <= prescale + 1'b1;
        end
        if (frame_tick) begin
          if (gen_busy) begin
            frame_dropped <= 1'b1;
            dropped_pending <= 1'b1;
          end else begin
            gen_state <= GEN_HEADER0;
            header_sample_index <= last_sample_index;
            header_discontinuity <= discontinuity_pending;
            header_dropped <= dropped_pending;
            discontinuity_pending <= 1'b0;
            dropped_pending <= 1'b0;
          end
        end
      end else if (start_armed && !gen_busy) begin
        start_armed <= 1'b0;
        if (config_valid) begin
          running <= 1'b1;
          frame_period_us <= reg_frame_period_us;
          payload_words <= reg_payload_words;
          prescale <= {PRESCALE_WIDTH{1'b0}};
          period_count <= 32'd0;
          frame_sequence <= 32'd0;
          last_sample_index <= 48'd0;
          discontinuity_pending <= 1'b0;
          dropped_pending <= 1'b0;
          gen_state <= GEN_HEADER0;
          header_sample_index <= 48'd0;
          header_discontinuity <= 1'b0;
          header_dropped <= 1'b0;
        end else begin
          error_valid <= 1'b1;
        end
      end

      // after the frame-start clear above: a beat landing in that cycle marks the next frame
      if (input_beat) begin
        last_sample_index <= s_axis_tuser[47:0];
        if (s_axis_tuser[48]) begin
          discontinuity_pending <= 1'b1;
        end
      end
    end
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      selftest_active <= 1'b0;
      selftest_index <= 9'd0;
      selftest_signature <= 32'd0;
      selftest_done <= 1'b0;
      selftest_pass <= 1'b0;
    end else begin
      selftest_done <= 1'b0;
      if (selftest_start) begin
        selftest_active <= 1'b1;
        selftest_index <= 9'd0;
        selftest_signature <= SELFTEST_SEED;
      end else if (selftest_active) begin
        if (selftest_index == SELFTEST_WORDS) begin
          selftest_active <= 1'b0;
          selftest_done <= 1'b1;
          selftest_pass <= (selftest_signature == SELFTEST_EXPECTED);
        end else begin
          selftest_index <= selftest_index + 9'd1;
          selftest_signature <= {selftest_signature[30:0], 1'b0} ^
            (selftest_signature[31] ? SELFTEST_POLYNOMIAL : 32'd0) ^
            selftest_word[63:32] ^ selftest_word[31:0];
        end
      end
    end
  end

endmodule
