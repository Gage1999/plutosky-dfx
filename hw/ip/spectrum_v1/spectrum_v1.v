/*
 * spectrum-v1 reconfigurable module (RM ABI 1.0, module ID 0x0003)
 * Power spectrum of RX1: Hann window, FFT of 256 to 4096 points, power,
 * average over a power-of-two count of FFTs, log2, one SPEC_U16 frame per row
 * One butterfly unit works in place on one RAM, two clock cycles per butterfly
 */

`timescale 1ns/100ps

module spectrum_v1 #(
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
  localparam [15:0] MODULE_ID = 16'h0003;
  localparam [23:0] MODULE_VERSION = 24'h010000;
  localparam [15:0] PAYLOAD_FORMAT_SPEC_U16 = 16'h0003;
  // channels_supported = 1 (RX1), EXTENSION
  localparam [31:0] CAPABILITIES = 32'h00000009;
  localparam [ 1:0] PAYLOAD_CHANNELS = 2'b01;
  localparam [15:0] ERROR_INVALID_CONFIG = 16'h0001;

  localparam [31:0] EXT_VERSION = 32'h00000100;
  localparam [ 9:0] REG_EXT_VERSION = 10'h040;
  localparam [ 9:0] REG_FFT_LOG2 = 10'h041;
  localparam [ 9:0] REG_AVG_LOG2 = 10'h042;
  localparam [ 9:0] REG_ROW_PERIOD_US = 10'h043;
  localparam [ 3:0] DEFAULT_FFT_LOG2 = 4'd10;
  localparam [ 3:0] DEFAULT_AVG_LOG2 = 4'd4;
  localparam [31:0] DEFAULT_ROW_PERIOD_US = 32'd100000;
  localparam [ 3:0] MIN_FFT_LOG2 = 4'd8;
  localparam [ 3:0] MAX_FFT_LOG2 = 4'd12;
  localparam [ 3:0] MAX_AVG_LOG2 = 4'd10;
  localparam [31:0] MIN_ROW_PERIOD_US = 32'd1000;

  localparam integer CYCLES_PER_US = CLK_HZ / 1000000;
  localparam integer PRESCALE_WIDTH = (CYCLES_PER_US > 1) ? $clog2(CYCLES_PER_US) : 1;
  localparam integer PRESCALE_LAST_CYCLE = CYCLES_PER_US - 1;
  localparam [PRESCALE_WIDTH-1:0] PRESCALE_LAST = PRESCALE_LAST_CYCLE[PRESCALE_WIDTH-1:0];

  localparam signed [19:0] WINDOW_ONE = 20'sd131071;
  localparam signed [43:0] TWIDDLE_ROUND = 44'sd65536;

  localparam [31:0] SELFTEST_LFSR_SEED = 32'hACE1ACE1;
  localparam [31:0] SELFTEST_LFSR_TAPS = 32'hEDB88320;
  localparam [31:0] SELFTEST_SEED = 32'hFFFFFFFF;
  localparam [31:0] SELFTEST_POLYNOMIAL = 32'h04C11DB7;
  localparam [31:0] SELFTEST_EXPECTED = 32'h110AD392;

  // longer than every pipeline behind the RAM write ports
  localparam [4:0] DRAIN_CYCLES = 5'd20;

  localparam [3:0] ST_IDLE = 4'd0;
  localparam [3:0] ST_WAIT = 4'd1;
  localparam [3:0] ST_COLLECT = 4'd2;
  localparam [3:0] ST_COLLECT_DRAIN = 4'd3;
  localparam [3:0] ST_FFT = 4'd4;
  localparam [3:0] ST_FFT_DRAIN = 4'd5;
  localparam [3:0] ST_ACC = 4'd6;
  localparam [3:0] ST_ACC_DRAIN = 4'd7;
  localparam [3:0] ST_EMIT = 4'd8;
  localparam [3:0] ST_SIGN = 4'd9;
  localparam [3:0] ST_SIGN_DONE = 4'd10;
  localparam [3:0] ST_ABORT = 4'd11;

  localparam [2:0] EMIT_HEADER0 = 3'd0;
  localparam [2:0] EMIT_HEADER1 = 3'd1;
  localparam [2:0] EMIT_HEADER2 = 3'd2;
  localparam [2:0] EMIT_HEADER3 = 3'd3;
  localparam [2:0] EMIT_LOAD = 3'd4;
  localparam [2:0] EMIT_READ = 3'd5;

  wire        run;
  wire        selftest_start;
  wire [11:0] ext_waddr;
  wire [31:0] ext_wdata;
  wire        ext_wen;
  wire [11:0] ext_raddr;
  reg  [31:0] ext_rdata;

  reg  [ 3:0] reg_fft_log2;
  reg  [ 3:0] reg_avg_log2;
  reg  [31:0] reg_row_period_us;

  reg  [ 3:0] state;
  reg         running;
  reg         start_armed;
  reg         error_valid;
  reg  [ 3:0] log2n;
  reg  [ 3:0] avg_log2;
  reg  [31:0] row_period_us;
  reg  [PRESCALE_WIDTH-1:0] prescale;
  reg  [31:0] period_count;
  reg         row_due;
  reg         frame_dropped;
  reg  [ 4:0] drain;
  reg  [10:0] fft_count;
  reg  [12:0] collect_index;
  reg  [ 3:0] stage;
  reg  [11:0] butterfly_index;
  reg         butterfly_phase;
  reg  [12:0] acc_index;

  reg  [31:0] frame_sequence;
  reg  [47:0] row_sample_index;
  reg         discontinuity_pending;
  reg         dropped_pending;
  reg  [47:0] header_sample_index;
  reg         header_discontinuity;
  reg         header_dropped;
  reg  [ 2:0] emit_state;
  reg  [ 9:0] emit_index;

  reg         selftest_active;
  reg  [31:0] selftest_lfsr;
  reg  [31:0] selftest_signature;
  reg         selftest_done;
  reg         selftest_pass;
  reg  [10:0] sign_index;
  reg         sign_valid;

  // 4096 complex points of 25 bits each; both the FFT and the samples being collected live here
  reg  [11:0] data_raddr;
  wire [49:0] data_dout;
  reg         data_we;
  reg  [11:0] data_waddr;
  reg  [49:0] data_wdata;

  reg  [11:0] acc_raddr;
  wire [59:0] acc_dout;
  reg         acc_we;
  reg  [11:0] acc_waddr;
  reg  [59:0] acc_wdata;

  wire [63:0] row_dout;
  reg         row_we;
  reg  [ 9:0] row_waddr;
  reg  [63:0] row_wdata;

  reg  [10:0] twiddle_index;
  wire [17:0] twiddle_cos;
  wire [17:0] twiddle_sin;
  wire [ 7:0] log_data;

  // window pipeline
  reg                c1_valid;
  reg  signed [11:0] c1_i;
  reg  signed [11:0] c1_q;
  reg                c1_negate;
  reg         [11:0] c1_addr;
  reg                cx_valid;
  reg  signed [11:0] cx_i;
  reg  signed [11:0] cx_q;
  reg                cx_negate;
  reg         [11:0] cx_addr;
  reg                c2_valid;
  reg  signed [11:0] c2_i;
  reg  signed [11:0] c2_q;
  reg  signed [19:0] c2_weight;
  reg         [11:0] c2_addr;
  reg                c3_valid;
  reg  signed [31:0] c3_i;
  reg  signed [31:0] c3_q;
  reg         [11:0] c3_addr;

  // butterfly pipeline
  reg                b1_valid;
  reg                b1_is_b;
  reg         [11:0] b1_addr_a;
  reg         [11:0] b1_addr_b;
  reg                b2_valid;
  reg                b2_is_b;
  reg         [11:0] b2_addr_a;
  reg         [11:0] b2_addr_b;
  reg         [49:0] a_hold;
  reg  signed [17:0] cos_hold;
  reg  signed [17:0] sin_hold;
  reg                m_valid;
  reg  signed [24:0] m_br;
  reg  signed [24:0] m_bi;
  reg  signed [17:0] m_cos;
  reg  signed [17:0] m_sin;
  reg         [49:0] m_a;
  reg         [11:0] m_addr_a;
  reg         [11:0] m_addr_b;
  reg                p_valid;
  reg  signed [42:0] p_rc;
  reg  signed [42:0] p_is;
  reg  signed [42:0] p_ic;
  reg  signed [42:0] p_rs;
  reg         [49:0] p_a;
  reg         [11:0] p_addr_a;
  reg         [11:0] p_addr_b;
  reg                t_valid;
  reg  signed [26:0] t_real;
  reg  signed [26:0] t_imag;
  reg         [49:0] t_a;
  reg         [11:0] t_addr_a;
  reg         [11:0] t_addr_b;
  reg                o_valid;
  reg         [49:0] o_a;
  reg         [49:0] o_b;
  reg         [11:0] o_addr_a;
  reg         [11:0] o_addr_b;
  reg                w_b_valid;
  reg         [49:0] w_b;
  reg         [11:0] w_addr_b;

  // power, average and log2 pipeline; index n holds what is valid n cycles after the read was issued
  reg         [12:1] q_valid;
  reg         [11:0] q_index [1:12];
  reg                q_first;
  reg                q_final;
  reg  signed [24:0] sq_real;
  reg  signed [24:0] sq_imag;
  reg         [59:0] old3;
  reg         [59:0] old4;
  reg         [59:0] old5;
  reg         [59:0] old6;
  reg         [49:0] pr1;
  reg         [49:0] pi1;
  reg         [49:0] pr2;
  reg         [49:0] pi2;
  reg         [50:0] power_sum;
  reg         [59:0] acc_new;
  reg         [49:0] average;
  reg         [ 5:0] exponent9;
  reg                zero9;
  reg         [49:0] average9;
  reg         [ 5:0] exponent10;
  reg                zero10;
  reg         [ 9:0] mantissa;
  reg         [ 5:0] exponent11;
  reg                zero11;
  reg         [15:0] log_value;
  reg         [47:0] lanes;

  integer n;

  wire        unused = &{1'b0, s_axis_tdata[63:28], s_axis_tdata[15:12], s_axis_tuser[63:49], s_axis_tlast,
                         ext_waddr[1:0], ext_raddr[1:0], power_sum[50]};

  wire [12:0] fft_size = 13'd1 << log2n;
  wire [ 3:0] size_shift = MAX_FFT_LOG2 - log2n;
  wire        config_valid = (reg_fft_log2 >= MIN_FFT_LOG2) && (reg_fft_log2 <= MAX_FFT_LOG2) &&
                             (reg_avg_log2 <= MAX_AVG_LOG2) && (reg_row_period_us >= MIN_ROW_PERIOD_US);
  wire [31:0] frame_bytes = (32'd2 << reg_fft_log2) + 32'd32;
  wire        idle = !running && !m_axis_tvalid && ((state == ST_IDLE) || selftest_active);
  wire        input_beat = s_axis_tvalid && s_axis_tready;
  wire        frame_out = m_axis_tvalid && m_axis_tready && m_axis_tlast;
  wire        us_tick = (prescale == PRESCALE_LAST);
  wire        row_tick = us_tick && (period_count == row_period_us - 32'd1);
  wire [10:0] last_fft = (11'd1 << avg_log2) - 11'd1;
  wire [ 9:0] last_word = fft_size[11:2] - 10'd1;

  wire        sample_valid = (state == ST_COLLECT) && (selftest_active || input_beat);
  wire signed [11:0] sample_i = selftest_active ? selftest_lfsr[11:0] : s_axis_tdata[11:0];
  wire signed [11:0] sample_q = selftest_active ? selftest_lfsr[27:16] : s_axis_tdata[27:16];
  wire [11:0] window_position = collect_index[11:0] << size_shift;
  wire [11:0] sample_addr = bit_reverse(collect_index[11:0]) >> size_shift;

  wire [11:0] half_mask = (12'd1 << stage) - 12'd1;
  wire [11:0] butterfly_j = butterfly_index & half_mask;
  wire [11:0] butterfly_a = {butterfly_index[10:0] & ~half_mask[10:0], 1'b0} | butterfly_j;
  wire [11:0] butterfly_b = butterfly_a | (12'd1 << stage);
  wire [11:0] butterfly_k = butterfly_j << (4'd11 - stage);
  wire [11:0] last_butterfly = fft_size[12:1] - 12'd1;

  wire signed [24:0] t_a_real = t_a[24:0];
  wire signed [24:0] t_a_imag = t_a[49:25];
  wire signed [43:0] t_real_sum = p_rc + p_is + TWIDDLE_ROUND;
  wire signed [43:0] t_imag_sum = p_ic - p_rs + TWIDDLE_ROUND;
  wire signed [27:0] a_real_wide = {{3{t_a_real[24]}}, t_a_real};
  wire signed [27:0] a_imag_wide = {{3{t_a_imag[24]}}, t_a_imag};
  wire signed [27:0] t_real_wide = {t_real[26], t_real};
  wire signed [27:0] t_imag_wide = {t_imag[26], t_imag};
  wire signed [27:0] sum_real = a_real_wide + t_real_wide + 28'sd1;
  wire signed [27:0] sum_imag = a_imag_wide + t_imag_wide + 28'sd1;
  wire signed [27:0] diff_real = a_real_wide - t_real_wide + 28'sd1;
  wire signed [27:0] diff_imag = a_imag_wide - t_imag_wide + 28'sd1;
  wire signed [19:0] cos_wide = {{2{twiddle_cos[17]}}, twiddle_cos};
  wire signed [31:0] c3_i_round = c3_i + 32'sd32;
  wire signed [31:0] c3_q_round = c3_q + 32'sd32;
  wire signed [24:0] data_real = data_dout[24:0];
  wire signed [24:0] data_imag = data_dout[49:25];
  wire [59:0] acc_shifted = acc_new >> avg_log2;
  wire [49:0] normalized = average9 << (6'd49 - exponent9);
  wire        unused_pipeline = &{1'b0, acc_shifted[59:50], normalized[49], normalized[38:0],
                                  sum_real[27:26], sum_real[0], sum_imag[27:26], sum_imag[0],
                                  diff_real[27:26], diff_real[0], diff_imag[27:26], diff_imag[0],
                                  c3_i_round[31], c3_i_round[5:0], c3_q_round[31], c3_q_round[5:0],
                                  t_real_sum[16:0], t_imag_sum[16:0], window_position[11], butterfly_k[11]};

  // must follow run combinationally: quiesce requires tready to drop at once
  assign s_axis_tready = running && run;

  /* Reverse the order of 12 address bits */
  function [11:0] bit_reverse(input [11:0] value);
    integer i;
    begin
      for (i = 0; i < 12; i = i + 1) begin
        bit_reverse[i] = value[11 - i];
      end
    end
  endfunction

  /* Position of the highest set bit of a 50-bit value; 0 when none is set */
  function [5:0] leading_one(input [49:0] value);
    integer i;
    begin
      leading_one = 6'd0;
      for (i = 0; i < 50; i = i + 1) begin
        if (value[i]) begin
          leading_one = i[5:0];
        end
      end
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

  spectrum_v1_rom i_rom (
    .clk (rm_clk),
    .twiddle_addr (twiddle_index),
    .twiddle_cos (twiddle_cos),
    .twiddle_sin (twiddle_sin),
    .log_addr (mantissa),
    .log_data (log_data));

  always @(*) begin
    case (ext_raddr[11:2])
      REG_EXT_VERSION: ext_rdata = EXT_VERSION;
      REG_FFT_LOG2: ext_rdata = {28'd0, reg_fft_log2};
      REG_AVG_LOG2: ext_rdata = {28'd0, reg_avg_log2};
      REG_ROW_PERIOD_US: ext_rdata = reg_row_period_us;
      default: ext_rdata = 32'd0;
    endcase
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      reg_fft_log2 <= DEFAULT_FFT_LOG2;
      reg_avg_log2 <= DEFAULT_AVG_LOG2;
      reg_row_period_us <= DEFAULT_ROW_PERIOD_US;
    end else if (ext_wen) begin
      case (ext_waddr[11:2])
        REG_FFT_LOG2: reg_fft_log2 <= ext_wdata[3:0];
        REG_AVG_LOG2: reg_avg_log2 <= ext_wdata[3:0];
        REG_ROW_PERIOD_US: reg_row_period_us <= ext_wdata;
        default: ;
      endcase
    end
  end

  sdp_ram #(.WIDTH (50), .ADDR_WIDTH (12)) i_data_ram (
    .clk (rm_clk),
    .we (data_we),
    .waddr (data_waddr),
    .wdata (data_wdata),
    .raddr (data_raddr),
    .rdata (data_dout));

  sdp_ram #(.WIDTH (60), .ADDR_WIDTH (12)) i_acc_ram (
    .clk (rm_clk),
    .we (acc_we),
    .waddr (acc_waddr),
    .wdata (acc_wdata),
    .raddr (acc_raddr),
    .rdata (acc_dout));

  sdp_ram #(.WIDTH (64), .ADDR_WIDTH (10)) i_row_ram (
    .clk (rm_clk),
    .we (row_we),
    .waddr (row_waddr),
    .wdata (row_wdata),
    .raddr ((state == ST_SIGN) ? sign_index[9:0] : emit_index),
    .rdata (row_dout));

  // datapath pipelines: no reset needed beyond the valid bits
  always @(posedge rm_clk) begin
    c1_i <= sample_i;
    c1_q <= sample_q;
    c1_negate <= window_position[11];
    c1_addr <= sample_addr;
    // one stage of delay while the ROM looks up the cosine for this sample
    cx_i <= c1_i;
    cx_q <= c1_q;
    cx_negate <= c1_negate;
    cx_addr <= c1_addr;
    c2_i <= cx_i;
    c2_q <= cx_q;
    c2_weight <= cx_negate ? WINDOW_ONE + cos_wide : WINDOW_ONE - cos_wide;
    c2_addr <= cx_addr;
    c3_i <= c2_i * c2_weight;
    c3_q <= c2_q * c2_weight;
    c3_addr <= c2_addr;

    b2_is_b <= b1_is_b;
    b2_addr_a <= b1_addr_a;
    b2_addr_b <= b1_addr_b;
    if (b2_valid && !b2_is_b) begin
      a_hold <= data_dout;
      cos_hold <= twiddle_cos;
      sin_hold <= twiddle_sin;
    end
    m_br <= data_real;
    m_bi <= data_imag;
    m_cos <= cos_hold;
    m_sin <= sin_hold;
    m_a <= a_hold;
    m_addr_a <= b2_addr_a;
    m_addr_b <= b2_addr_b;
    p_rc <= m_br * m_cos;
    p_is <= m_bi * m_sin;
    p_ic <= m_bi * m_cos;
    p_rs <= m_br * m_sin;
    p_a <= m_a;
    p_addr_a <= m_addr_a;
    p_addr_b <= m_addr_b;
    t_real <= t_real_sum[43:17];
    t_imag <= t_imag_sum[43:17];
    t_a <= p_a;
    t_addr_a <= p_addr_a;
    t_addr_b <= p_addr_b;
    o_a <= {sum_imag[25:1], sum_real[25:1]};
    o_b <= {diff_imag[25:1], diff_real[25:1]};
    o_addr_a <= t_addr_a;
    o_addr_b <= t_addr_b;
    w_b <= o_b;
    w_addr_b <= o_addr_b;

    for (n = 2; n <= 12; n = n + 1) begin
      q_index[n] <= q_index[n - 1];
    end
    sq_real <= data_real;
    sq_imag <= data_imag;
    old3 <= q_first ? 60'd0 : acc_dout;
    old4 <= old3;
    old5 <= old4;
    old6 <= old5;
    pr1 <= sq_real * sq_real;
    pi1 <= sq_imag * sq_imag;
    pr2 <= pr1;
    pi2 <= pi1;
    power_sum <= {1'b0, pr2} + {1'b0, pi2};
    acc_new <= old6 + {9'd0, power_sum};
    average <= acc_shifted[49:0];
    exponent9 <= leading_one(average);
    zero9 <= (average == 50'd0);
    average9 <= average;
    exponent10 <= exponent9;
    zero10 <= zero9;
    mantissa <= normalized[48:39];
    exponent11 <= exponent10;
    zero11 <= zero10;
    log_value <= zero11 ? 16'd0 : {2'd0, exponent11, 8'd0} + {8'd0, log_data};
    lanes <= {log_value, lanes[47:16]};
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      state <= ST_IDLE;
      running <= 1'b0;
      start_armed <= 1'b1;
      error_valid <= 1'b0;
      log2n <= DEFAULT_FFT_LOG2;
      avg_log2 <= DEFAULT_AVG_LOG2;
      row_period_us <= DEFAULT_ROW_PERIOD_US;
      prescale <= {PRESCALE_WIDTH{1'b0}};
      period_count <= 32'd0;
      row_due <= 1'b0;
      frame_dropped <= 1'b0;
      drain <= 5'd0;
      fft_count <= 11'd0;
      collect_index <= 13'd0;
      stage <= 4'd0;
      butterfly_index <= 12'd0;
      butterfly_phase <= 1'b0;
      acc_index <= 13'd0;
      frame_sequence <= 32'd0;
      row_sample_index <= 48'd0;
      discontinuity_pending <= 1'b0;
      dropped_pending <= 1'b0;
      header_sample_index <= 48'd0;
      header_discontinuity <= 1'b0;
      header_dropped <= 1'b0;
      emit_state <= EMIT_HEADER0;
      emit_index <= 10'd0;
      m_axis_tdata <= 64'd0;
      m_axis_tvalid <= 1'b0;
      m_axis_tlast <= 1'b0;
      selftest_active <= 1'b0;
      selftest_lfsr <= SELFTEST_LFSR_SEED;
      selftest_signature <= 32'd0;
      selftest_done <= 1'b0;
      selftest_pass <= 1'b0;
      sign_index <= 11'd0;
      sign_valid <= 1'b0;
      data_raddr <= 12'd0;
      data_we <= 1'b0;
      data_waddr <= 12'd0;
      data_wdata <= 50'd0;
      acc_raddr <= 12'd0;
      acc_we <= 1'b0;
      acc_waddr <= 12'd0;
      acc_wdata <= 60'd0;
      row_we <= 1'b0;
      row_waddr <= 10'd0;
      row_wdata <= 64'd0;
      twiddle_index <= 11'd0;
      c1_valid <= 1'b0;
      cx_valid <= 1'b0;
      c2_valid <= 1'b0;
      c3_valid <= 1'b0;
      b1_valid <= 1'b0;
      b1_is_b <= 1'b0;
      b1_addr_a <= 12'd0;
      b1_addr_b <= 12'd0;
      b2_valid <= 1'b0;
      m_valid <= 1'b0;
      p_valid <= 1'b0;
      t_valid <= 1'b0;
      o_valid <= 1'b0;
      w_b_valid <= 1'b0;
      q_valid <= 12'd0;
      q_index[1] <= 12'd0;
      q_first <= 1'b0;
      q_final <= 1'b0;
    end else begin
      error_valid <= 1'b0;
      frame_dropped <= 1'b0;
      selftest_done <= 1'b0;

      // window pipeline into the data RAM
      c1_valid <= sample_valid;
      cx_valid <= c1_valid;
      c2_valid <= cx_valid;
      c3_valid <= c2_valid;
      // butterfly pipeline
      b1_valid <= 1'b0;
      b2_valid <= b1_valid;
      m_valid <= b2_valid && b2_is_b;
      p_valid <= m_valid;
      t_valid <= p_valid;
      o_valid <= t_valid;
      w_b_valid <= o_valid;
      // power pipeline
      q_valid <= {q_valid[11:1], 1'b0};

      data_we <= 1'b0;
      if (c3_valid) begin
        data_we <= 1'b1;
        data_waddr <= c3_addr;
        data_wdata <= {c3_q_round[30:6], c3_i_round[30:6]};
      end else if (o_valid) begin
        data_we <= 1'b1;
        data_waddr <= o_addr_a;
        data_wdata <= o_a;
      end else if (w_b_valid) begin
        data_we <= 1'b1;
        data_waddr <= w_addr_b;
        data_wdata <= w_b;
      end

      acc_we <= q_valid[7];
      acc_waddr <= q_index[7];
      acc_wdata <= acc_new;
      row_we <= q_valid[12] && q_final && (q_index[12][1:0] == 2'd3);
      row_waddr <= q_index[12][11:2];
      row_wdata <= {log_value, lanes};

      if (!m_axis_tvalid || m_axis_tready) begin
        m_axis_tvalid <= 1'b0;
        m_axis_tlast <= 1'b0;
      end

      case (state)
        ST_IDLE: begin
          if (selftest_start) begin
            selftest_active <= 1'b1;
            selftest_lfsr <= SELFTEST_LFSR_SEED;
            selftest_signature <= SELFTEST_SEED;
            log2n <= MAX_FFT_LOG2;
            avg_log2 <= 4'd0;
            fft_count <= 11'd0;
            collect_index <= 13'd0;
            state <= ST_COLLECT;
          end else if (run && start_armed && !selftest_active) begin
            start_armed <= 1'b0;
            if (config_valid) begin
              running <= 1'b1;
              log2n <= reg_fft_log2;
              avg_log2 <= reg_avg_log2;
              row_period_us <= reg_row_period_us;
              prescale <= {PRESCALE_WIDTH{1'b0}};
              period_count <= 32'd0;
              row_due <= 1'b1;
              frame_sequence <= 32'd0;
              discontinuity_pending <= 1'b0;
              dropped_pending <= 1'b0;
              state <= ST_WAIT;
            end else begin
              error_valid <= 1'b1;
            end
          end
        end

        ST_WAIT: begin
          if (row_due) begin
            row_due <= 1'b0;
            fft_count <= 11'd0;
            collect_index <= 13'd0;
            state <= ST_COLLECT;
          end
        end

        ST_COLLECT: begin
          twiddle_index <= window_position[10:0];
          if (sample_valid) begin
            if ((collect_index == 13'd0) && (fft_count == 11'd0)) begin
              row_sample_index <= s_axis_tuser[47:0];
            end
            selftest_lfsr <= {1'b0, selftest_lfsr[31:1]} ^ (selftest_lfsr[0] ? SELFTEST_LFSR_TAPS : 32'd0);
            collect_index <= collect_index + 13'd1;
            if (collect_index == fft_size - 13'd1) begin
              drain <= DRAIN_CYCLES;
              state <= ST_COLLECT_DRAIN;
            end
          end
        end

        ST_COLLECT_DRAIN: begin
          drain <= drain - 5'd1;
          if (drain == 5'd0) begin
            stage <= 4'd0;
            butterfly_index <= 12'd0;
            butterfly_phase <= 1'b0;
            state <= ST_FFT;
          end
        end

        ST_FFT: begin
          b1_valid <= 1'b1;
          b1_is_b <= butterfly_phase;
          butterfly_phase <= !butterfly_phase;
          if (!butterfly_phase) begin
            data_raddr <= butterfly_a;
            twiddle_index <= butterfly_k[10:0];
            b1_addr_a <= butterfly_a;
            b1_addr_b <= butterfly_b;
          end else begin
            data_raddr <= butterfly_b;
            butterfly_index <= butterfly_index + 12'd1;
            if (butterfly_index == last_butterfly) begin
              drain <= DRAIN_CYCLES;
              state <= ST_FFT_DRAIN;
            end
          end
        end

        ST_FFT_DRAIN: begin
          drain <= drain - 5'd1;
          if (drain == 5'd0) begin
            butterfly_index <= 12'd0;
            if (stage == log2n - 4'd1) begin
              acc_index <= 13'd0;
              q_first <= (fft_count == 11'd0);
              q_final <= (fft_count == last_fft);
              state <= ST_ACC;
            end else begin
              stage <= stage + 4'd1;
              state <= ST_FFT;
            end
          end
        end

        ST_ACC: begin
          data_raddr <= acc_index[11:0];
          acc_raddr <= acc_index[11:0];
          q_valid[1] <= 1'b1;
          q_index[1] <= acc_index[11:0];
          acc_index <= acc_index + 13'd1;
          if (acc_index == fft_size - 13'd1) begin
            drain <= DRAIN_CYCLES;
            state <= ST_ACC_DRAIN;
          end
        end

        ST_ACC_DRAIN: begin
          drain <= drain - 5'd1;
          if (drain == 5'd0) begin
            fft_count <= fft_count + 11'd1;
            collect_index <= 13'd0;
            if (!q_final) begin
              state <= ST_COLLECT;
            end else if (selftest_active) begin
              sign_index <= 11'd0;
              state <= ST_SIGN;
            end else begin
              header_sample_index <= row_sample_index;
              header_discontinuity <= discontinuity_pending;
              header_dropped <= dropped_pending;
              discontinuity_pending <= 1'b0;
              dropped_pending <= 1'b0;
              emit_state <= EMIT_HEADER0;
              emit_index <= 10'd0;
              state <= ST_EMIT;
            end
          end
        end

        ST_EMIT: begin
          if (!m_axis_tvalid || m_axis_tready) begin
            case (emit_state)
              EMIT_HEADER0: begin
                m_axis_tdata <= {2'd0, PAYLOAD_CHANNELS, 2'd0, header_dropped, header_discontinuity,
                                 HEADER_BYTES, ABI_MINOR, ABI_MAJOR, MAGIC};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_HEADER1;
              end
              EMIT_HEADER1: begin
                m_axis_tdata <= {frame_sequence, PAYLOAD_FORMAT_SPEC_U16, MODULE_ID};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_HEADER2;
              end
              EMIT_HEADER2: begin
                m_axis_tdata <= {16'd0, header_sample_index};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_HEADER3;
              end
              EMIT_HEADER3: begin
                m_axis_tdata <= {32'd0, 18'd0, fft_size, 1'b0};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_LOAD;
              end
              EMIT_LOAD: begin
                m_axis_tdata <= row_dout;
                m_axis_tvalid <= 1'b1;
                m_axis_tlast <= (emit_index == last_word);
                emit_index <= emit_index + 10'd1;
                if (emit_index == last_word) begin
                  frame_sequence <= frame_sequence + 32'd1;
                  state <= (running && run) ? ST_WAIT : ST_IDLE;
                end else begin
                  emit_state <= EMIT_READ;
                end
              end
              // the row RAM needs one cycle to show the word at the new index
              default: emit_state <= EMIT_LOAD;
            endcase
          end
        end

        ST_SIGN: begin
          sign_valid <= 1'b1;
          sign_index <= sign_index + 11'd1;
          if (sign_index[9:0] == 10'd1023) begin
            state <= ST_SIGN_DONE;
          end
        end

        ST_SIGN_DONE: begin
          sign_valid <= 1'b0;
          if (!sign_valid) begin
            selftest_active <= 1'b0;
            selftest_done <= 1'b1;
            selftest_pass <= (selftest_signature == SELFTEST_EXPECTED);
            state <= ST_IDLE;
          end
        end

        // in-flight RAM writes of an abandoned row must land before a new start
        ST_ABORT: begin
          drain <= drain - 5'd1;
          if (drain == 5'd0) begin
            state <= ST_IDLE;
          end
        end

        default: state <= ST_IDLE;
      endcase

      if (sign_valid) begin
        selftest_signature <= {selftest_signature[30:0], 1'b0} ^
          (selftest_signature[31] ? SELFTEST_POLYNOMIAL : 32'd0) ^ row_dout[63:32] ^ row_dout[31:0];
      end

      if (!run) begin
        start_armed <= 1'b1;
        if (running) begin
          running <= 1'b0;
          // a frame already on the output is completed; anything earlier is abandoned
          if (state != ST_EMIT) begin
            drain <= DRAIN_CYCLES;
            state <= ST_ABORT;
          end
        end
      end else if (running) begin
        if (us_tick) begin
          prescale <= {PRESCALE_WIDTH{1'b0}};
          period_count <= row_tick ? 32'd0 : period_count + 32'd1;
        end else begin
          prescale <= prescale + 1'b1;
        end
        if (row_tick) begin
          // a whole row period spent inside one frame means the output stalled
          if (row_due && (state == ST_EMIT)) begin
            frame_dropped <= 1'b1;
            dropped_pending <= 1'b1;
          end
          row_due <= 1'b1;
        end
      end

      if (input_beat && s_axis_tuser[48]) begin
        discontinuity_pending <= 1'b1;
      end
    end
  end

endmodule
