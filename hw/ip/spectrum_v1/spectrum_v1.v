/*
 * spectrum-v1 reconfigurable module (RM ABI 1.1, module ID 0x0003)
 * Power spectrum of RX1: Hann window, FFT of 256 to 4096 points, power,
 * average and peak over 1 to 65535 FFTs, log2, one SPEC_AVG_PEAK_U16 frame
 * per row
 * Two data memories: a collector fills one with the next block while the
 * engine transforms the other, one butterfly per cycle on two parity banks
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
  localparam [ 7:0] ABI_MINOR = 8'd1;
  localparam [ 7:0] HEADER_BYTES = 8'd32;
  localparam [15:0] MODULE_ID = 16'h0003;
  localparam [23:0] MODULE_VERSION = 24'h010200;
  localparam [15:0] PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16 = 16'h0005;
  // channels_supported = 1 (RX1), EXTENSION
  localparam [31:0] CAPABILITIES = 32'h00000009;
  localparam [ 1:0] PAYLOAD_CHANNELS = 2'b01;
  localparam [15:0] ERROR_INVALID_CONFIG = 16'h0001;

  localparam [31:0] EXT_VERSION = 32'h00000102;
  localparam [ 9:0] REG_EXT_VERSION = 10'h040;
  localparam [ 9:0] REG_FFT_LOG2 = 10'h041;
  localparam [ 9:0] REG_AVG_LOG2 = 10'h042;
  localparam [ 9:0] REG_ROW_PERIOD_US = 10'h043;
  localparam [ 9:0] REG_SAMPLES_USED_LO = 10'h044;
  localparam [ 9:0] REG_SAMPLES_USED_HI = 10'h045;
  localparam [ 9:0] REG_AVG_COUNT = 10'h046;
  localparam [ 3:0] DEFAULT_FFT_LOG2 = 4'd10;
  localparam [ 3:0] DEFAULT_AVG_LOG2 = 4'd4;
  localparam [31:0] DEFAULT_ROW_PERIOD_US = 32'd100000;
  localparam [ 3:0] MIN_FFT_LOG2 = 4'd8;
  localparam [ 3:0] MAX_FFT_LOG2 = 4'd12;
  localparam [ 3:0] MAX_AVG_LOG2 = 4'd13;
  localparam [31:0] MIN_ROW_PERIOD_US = 32'd1000;
  localparam [31:0] MAX_AVG_COUNT = 32'd65535;

  localparam integer CYCLES_PER_US = CLK_HZ / 1000000;
  localparam integer PRESCALE_WIDTH = (CYCLES_PER_US > 1) ? $clog2(CYCLES_PER_US) : 1;
  localparam integer PRESCALE_LAST_CYCLE = CYCLES_PER_US - 1;
  localparam [PRESCALE_WIDTH-1:0] PRESCALE_LAST = PRESCALE_LAST_CYCLE[PRESCALE_WIDTH-1:0];

  localparam signed [19:0] WINDOW_ONE = 20'sd131071;
  localparam signed [43:0] TWIDDLE_ROUND = 44'sd65536;

  localparam [15:0] SELFTEST_AVG_COUNT = 16'd2;
  localparam [31:0] SELFTEST_LFSR_SEED = 32'hACE1ACE1;
  localparam [31:0] SELFTEST_LFSR_TAPS = 32'hEDB88320;
  localparam [31:0] SELFTEST_SEED = 32'hFFFFFFFF;
  localparam [31:0] SELFTEST_POLYNOMIAL = 32'h04C11DB7;
  localparam [31:0] SELFTEST_EXPECTED = 32'h2F31FBDD;

  // longer than every pipeline behind the RAM write ports
  localparam [4:0] DRAIN_CYCLES = 5'd20;

  localparam [1:0] C_IDLE = 2'd0;
  localparam [1:0] C_WAIT_ROW = 2'd1;
  localparam [1:0] C_WAIT_MEMORY = 2'd2;
  localparam [1:0] C_COLLECT = 2'd3;

  localparam [3:0] E_IDLE = 4'd0;
  localparam [3:0] E_FFT = 4'd1;
  localparam [3:0] E_FFT_DRAIN = 4'd2;
  localparam [3:0] E_ACC = 4'd3;
  localparam [3:0] E_ACC_DRAIN = 4'd4;
  localparam [3:0] E_EMIT = 4'd5;
  localparam [3:0] E_SIGN = 4'd6;
  localparam [3:0] E_SIGN_DONE = 4'd7;
  localparam [3:0] E_ABORT = 4'd8;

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
  reg  [31:0] reg_avg_count;
  reg  [31:0] reg_row_period_us;

  reg         running;
  reg         start_armed;
  reg         error_valid;
  reg  [ 3:0] log2n;
  // FFTs per row, and 256 x log2 of it
  reg  [15:0] avg_count;
  reg  [ 1:0] count_step;
  reg  [ 3:0] count_exponent;
  reg  [11:0] count_log;
  reg  [31:0] row_period_us;
  reg  [PRESCALE_WIDTH-1:0] prescale;
  reg  [31:0] period_count;
  reg         row_due;
  reg         frame_dropped;
  reg  [63:0] samples_used;

  // collector
  reg  [ 1:0] c_state;
  reg         c_mem;
  reg  [15:0] c_block;
  reg  [12:0] collect_index;

  // a data memory is full from the last write of its block until the engine has read it for the last time
  reg  [ 1:0] mem_full;
  reg  [ 1:0] mem_first;
  reg  [ 1:0] mem_final;
  reg  [47:0] mem_row_index0;
  reg  [47:0] mem_row_index1;

  // engine
  reg  [ 3:0] e_state;
  reg         e_mem;
  reg         e_first;
  reg         e_final;
  reg  [47:0] e_row_index;
  reg  [ 4:0] drain;
  reg  [ 3:0] stage;
  reg  [11:0] butterfly_index;
  reg  [12:0] acc_index;
  reg         emit_tick_seen;

  reg  [31:0] frame_sequence;
  reg         discontinuity_pending;
  reg         dropped_pending;
  reg  [47:0] header_sample_index;
  reg         header_discontinuity;
  reg         header_dropped;
  reg  [ 2:0] emit_state;
  reg  [10:0] emit_index;

  reg         selftest_active;
  reg  [31:0] selftest_lfsr;
  reg  [31:0] selftest_signature;
  reg         selftest_done;
  reg         selftest_pass;
  reg  [11:0] sign_index;
  reg         sign_valid;
  reg         sign_peak;

  // two memories of 4096 complex points of 25 bits, each split in two banks of 2048 by address parity;
  // RAM r holds memory r / 2, bank r % 2
  reg  [ 3:0] data_we;
  reg  [43:0] data_waddr;
  reg  [199:0] data_wdata;
  reg  [10:0] bank0_raddr;
  reg  [10:0] bank1_raddr;
  wire [199:0] data_rdata;

  reg  [11:0] acc_raddr;
  wire [62:0] acc_dout;
  reg         acc_we;
  reg  [11:0] acc_waddr;
  reg  [62:0] acc_wdata;

  reg  [11:0] peak_raddr;
  wire [15:0] peak_dout;
  reg         peak_we;
  reg  [11:0] peak_waddr;
  reg  [15:0] peak_wdata;

  wire [63:0] average_row_dout;
  wire [63:0] peak_row_dout;
  reg         row_we;
  reg  [ 9:0] row_waddr;
  reg  [63:0] average_row_wdata;
  reg  [63:0] peak_row_wdata;

  reg  [10:0] twiddle_index;
  reg  [10:0] window_index;
  wire [17:0] twiddle_cos;
  wire [17:0] twiddle_sin;
  wire [17:0] window_cos;
  wire [17:0] window_sin;
  wire [ 7:0] log_data;
  wire [ 7:0] peak_log_data;

  // window pipeline
  reg                c1_valid;
  reg  signed [11:0] c1_i;
  reg  signed [11:0] c1_q;
  reg                c1_negate;
  reg                c1_mem;
  reg                c1_bank;
  reg         [10:0] c1_index;
  reg                c1_last;
  reg                cx_valid;
  reg  signed [11:0] cx_i;
  reg  signed [11:0] cx_q;
  reg                cx_negate;
  reg                cx_mem;
  reg                cx_bank;
  reg         [10:0] cx_index;
  reg                cx_last;
  reg                c2_valid;
  reg  signed [11:0] c2_i;
  reg  signed [11:0] c2_q;
  reg  signed [19:0] c2_weight;
  reg                c2_mem;
  reg                c2_bank;
  reg         [10:0] c2_index;
  reg                c2_last;
  reg                c3_valid;
  reg  signed [31:0] c3_i;
  reg  signed [31:0] c3_q;
  reg                c3_mem;
  reg                c3_bank;
  reg         [10:0] c3_index;
  reg                c3_last;
  reg                fill_done;
  reg                fill_mem;

  // butterfly pipeline
  reg                b1_valid;
  reg                b1_a_bank;
  reg         [10:0] b1_index_a;
  reg         [10:0] b1_index_b;
  reg                b2_valid;
  reg                b2_a_bank;
  reg         [10:0] b2_index_a;
  reg         [10:0] b2_index_b;
  reg                m_valid;
  reg  signed [24:0] m_br;
  reg  signed [24:0] m_bi;
  reg  signed [17:0] m_cos;
  reg  signed [17:0] m_sin;
  reg         [49:0] m_a;
  reg                m_a_bank;
  reg         [10:0] m_index_a;
  reg         [10:0] m_index_b;
  reg                p_valid;
  reg  signed [42:0] p_rc;
  reg  signed [42:0] p_is;
  reg  signed [42:0] p_ic;
  reg  signed [42:0] p_rs;
  reg         [49:0] p_a;
  reg                p_a_bank;
  reg         [10:0] p_index_a;
  reg         [10:0] p_index_b;
  reg                t_valid;
  reg  signed [26:0] t_real;
  reg  signed [26:0] t_imag;
  reg         [49:0] t_a;
  reg                t_a_bank;
  reg         [10:0] t_index_a;
  reg         [10:0] t_index_b;
  reg                o_valid;
  reg         [49:0] o_a;
  reg         [49:0] o_b;
  reg                o_a_bank;
  reg         [10:0] o_index_a;
  reg         [10:0] o_index_b;

  // power, average, peak and log2 pipeline; index n holds what is valid n cycles after the read was issued
  reg         [12:1] q_valid;
  reg         [11:0] q_index [1:12];
  reg                q_first;
  reg                q_final;
  reg  signed [24:0] sq_real;
  reg  signed [24:0] sq_imag;
  reg         [62:0] old3;
  reg         [62:0] old4;
  reg         [62:0] old5;
  reg         [62:0] old6;
  reg         [49:0] pr1;
  reg         [49:0] pi1;
  reg         [49:0] pr2;
  reg         [49:0] pi2;
  reg         [50:0] power_sum;
  reg         [62:0] acc_new;
  reg         [62:0] total8;
  reg         [ 5:0] exponent9;
  reg                zero9;
  reg         [62:0] total9;
  reg         [ 5:0] exponent10;
  reg                zero10;
  reg         [ 9:0] mantissa;
  reg  signed [16:0] average_base11;
  reg                zero11;
  reg         [15:0] log_value;
  reg         [47:0] lanes;
  reg         [49:0] peak_power7;
  reg         [ 5:0] peak_exponent7;
  reg                peak_zero7;
  reg         [ 9:0] peak_mantissa;
  reg         [ 5:0] peak_exponent8;
  reg                peak_zero8;
  reg         [ 5:0] peak_exponent9;
  reg                peak_zero9;
  reg         [15:0] peak_log10;
  reg         [15:0] peak_old10;
  reg         [15:0] peak_max11;
  reg         [15:0] peak_value;
  reg         [47:0] peak_lanes;

  integer n;

  wire        unused = &{1'b0, s_axis_tdata[63:28], s_axis_tdata[15:12], s_axis_tuser[63:49], s_axis_tlast,
                         ext_waddr[1:0], ext_raddr[1:0], power_sum[50], reg_avg_count[31:16]};

  wire [12:0] fft_size = 13'd1 << log2n;
  wire [ 3:0] size_shift = MAX_FFT_LOG2 - log2n;
  wire        config_valid = (reg_fft_log2 >= MIN_FFT_LOG2) && (reg_fft_log2 <= MAX_FFT_LOG2) &&
                             (reg_avg_log2 <= MAX_AVG_LOG2) && (reg_avg_count <= MAX_AVG_COUNT) &&
                             (reg_row_period_us >= MIN_ROW_PERIOD_US);
  wire [31:0] frame_bytes = (32'd4 << reg_fft_log2) + 32'd32;
  wire        collect_busy = c1_valid || cx_valid || c2_valid || c3_valid || fill_done;
  wire        idle = !running && !m_axis_tvalid &&
                     (((e_state == E_IDLE) && (c_state == C_IDLE) && !collect_busy) || selftest_active);
  wire        input_beat = s_axis_tvalid && s_axis_tready;
  wire        frame_out = m_axis_tvalid && m_axis_tready && m_axis_tlast;
  wire        us_tick = (prescale == PRESCALE_LAST);
  wire        row_tick = us_tick && (period_count == row_period_us - 32'd1);
  wire [15:0] last_block = avg_count - 16'd1;
  wire [11:0] row_words = fft_size[12:1];
  wire [10:0] last_word = row_words[10:0] - 11'd1;
  wire [10:0] quarter_words = fft_size[12:2];
  wire [10:0] quarter_mask = quarter_words - 11'd1;
  wire        emit_peak = |(emit_index & quarter_words);
  wire [ 9:0] row_raddr = (e_state == E_SIGN) ? sign_index[9:0] : (emit_index[9:0] & quarter_mask[9:0]);

  wire        sample_valid = (c_state == C_COLLECT) && (selftest_active || input_beat);
  wire signed [11:0] sample_i = selftest_active ? selftest_lfsr[11:0] : s_axis_tdata[11:0];
  wire signed [11:0] sample_q = selftest_active ? selftest_lfsr[27:16] : s_axis_tdata[27:16];
  wire [11:0] window_position = collect_index[11:0] << size_shift;
  wire [11:0] sample_addr = bit_reverse(collect_index[11:0]) >> size_shift;
  wire        block_complete = sample_valid && (collect_index == fft_size - 13'd1);
  wire        row_complete = (c_block == last_block);

  wire [11:0] half_mask = (12'd1 << stage) - 12'd1;
  wire [11:0] butterfly_j = butterfly_index & half_mask;
  wire [11:0] butterfly_a = {butterfly_index[10:0] & ~half_mask[10:0], 1'b0} | butterfly_j;
  wire [11:0] butterfly_b = butterfly_a | (12'd1 << stage);
  wire [11:0] butterfly_k = butterfly_j << (4'd11 - stage);
  wire [11:0] last_butterfly = fft_size[12:1] - 12'd1;
  // a and b differ in exactly one bit, so they never share a bank
  wire        butterfly_a_bank = ^butterfly_index[10:0];

  wire [49:0] bank0_out = e_mem ? data_rdata[149:100] : data_rdata[49:0];
  wire [49:0] bank1_out = e_mem ? data_rdata[199:150] : data_rdata[99:50];
  wire [49:0] fft_a_out = b2_a_bank ? bank1_out : bank0_out;
  wire [49:0] fft_b_out = b2_a_bank ? bank0_out : bank1_out;
  wire [49:0] pass_out = (^q_index[2]) ? bank1_out : bank0_out;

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
  wire signed [19:0] cos_wide = {{2{window_cos[17]}}, window_cos};
  wire signed [31:0] c3_i_round = c3_i + 32'sd32;
  wire signed [31:0] c3_q_round = c3_q + 32'sd32;
  wire [62:0] normalized = total9 << (6'd62 - exponent9);
  wire [49:0] peak_normalized = peak_power7 << (6'd49 - peak_exponent7);
  wire [ 3:0] count_leading = leading_one_16(avg_count);
  wire [15:0] count_normalized = avg_count << (4'd15 - count_leading);
  wire signed [16:0] average_raw = average_base11 + $signed({9'd0, log_data});
  wire        unused_pipeline = &{1'b0, normalized[62], normalized[51:0], count_normalized[15], count_normalized[4:0],
                                  peak_normalized[49], peak_normalized[38:0],
                                  sum_real[27:26], sum_real[0], sum_imag[27:26], sum_imag[0],
                                  diff_real[27:26], diff_real[0], diff_imag[27:26], diff_imag[0],
                                  c3_i_round[31], c3_i_round[5:0], c3_q_round[31], c3_q_round[5:0],
                                  t_real_sum[16:0], t_imag_sum[16:0], window_position[11], butterfly_k[11],
                                  butterfly_a[0], butterfly_b[0], sign_index[11], row_words[11], quarter_mask[10],
                                  window_sin};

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

  /* Position of the highest set bit of a value of up to 63 bits; 0 when none is set */
  function [5:0] leading_one(input [62:0] value);
    integer i;
    begin
      leading_one = 6'd0;
      for (i = 0; i < 63; i = i + 1) begin
        if (value[i]) begin
          leading_one = i[5:0];
        end
      end
    end
  endfunction

  /* Position of the highest set bit of a 16-bit value; 0 when none is set */
  function [3:0] leading_one_16(input [15:0] value);
    integer i;
    begin
      leading_one_16 = 4'd0;
      for (i = 0; i < 16; i = i + 1) begin
        if (value[i]) begin
          leading_one_16 = i[3:0];
        end
      end
    end
  endfunction

  rm_ctrl #(
    .MODULE_ID (MODULE_ID),
    .MODULE_VERSION (MODULE_VERSION),
    .BUILD_ID (BUILD_ID),
    .CAPABILITIES (CAPABILITIES),
    .ABI_MINOR (ABI_MINOR)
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
    .window_addr (window_index),
    .window_cos (window_cos),
    .window_sin (window_sin),
    .log_addr (mantissa),
    .log_data (log_data),
    .peak_log_addr (peak_mantissa),
    .peak_log_data (peak_log_data));

  always @(*) begin
    case (ext_raddr[11:2])
      REG_EXT_VERSION: ext_rdata = EXT_VERSION;
      REG_FFT_LOG2: ext_rdata = {28'd0, reg_fft_log2};
      REG_AVG_LOG2: ext_rdata = {28'd0, reg_avg_log2};
      REG_ROW_PERIOD_US: ext_rdata = reg_row_period_us;
      REG_SAMPLES_USED_LO: ext_rdata = samples_used[31:0];
      REG_SAMPLES_USED_HI: ext_rdata = samples_used[63:32];
      REG_AVG_COUNT: ext_rdata = reg_avg_count;
      default: ext_rdata = 32'd0;
    endcase
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      reg_fft_log2 <= DEFAULT_FFT_LOG2;
      reg_avg_log2 <= DEFAULT_AVG_LOG2;
      reg_avg_count <= 32'd0;
      reg_row_period_us <= DEFAULT_ROW_PERIOD_US;
    end else if (ext_wen) begin
      case (ext_waddr[11:2])
        REG_FFT_LOG2: reg_fft_log2 <= ext_wdata[3:0];
        REG_AVG_LOG2: reg_avg_log2 <= ext_wdata[3:0];
        REG_AVG_COUNT: reg_avg_count <= ext_wdata;
        REG_ROW_PERIOD_US: reg_row_period_us <= ext_wdata;
        default: ;
      endcase
    end
  end

  genvar r;
  generate
    for (r = 0; r < 4; r = r + 1) begin : g_data
      sdp_ram #(.WIDTH (50), .ADDR_WIDTH (11)) i_data_ram (
        .clk (rm_clk),
        .we (data_we[r]),
        .waddr (data_waddr[11 * r +: 11]),
        .wdata (data_wdata[50 * r +: 50]),
        .raddr ((r % 2 == 0) ? bank0_raddr : bank1_raddr),
        .rdata (data_rdata[50 * r +: 50]));
    end
  endgenerate

  sdp_ram #(.WIDTH (63), .ADDR_WIDTH (12)) i_acc_ram (
    .clk (rm_clk),
    .we (acc_we),
    .waddr (acc_waddr),
    .wdata (acc_wdata),
    .raddr (acc_raddr),
    .rdata (acc_dout));

  sdp_ram #(.WIDTH (16), .ADDR_WIDTH (12)) i_peak_ram (
    .clk (rm_clk),
    .we (peak_we),
    .waddr (peak_waddr),
    .wdata (peak_wdata),
    .raddr (peak_raddr),
    .rdata (peak_dout));

  sdp_ram #(.WIDTH (64), .ADDR_WIDTH (10)) i_average_row_ram (
    .clk (rm_clk),
    .we (row_we),
    .waddr (row_waddr),
    .wdata (average_row_wdata),
    .raddr (row_raddr),
    .rdata (average_row_dout));

  sdp_ram #(.WIDTH (64), .ADDR_WIDTH (10)) i_peak_row_ram (
    .clk (rm_clk),
    .we (row_we),
    .waddr (row_waddr),
    .wdata (peak_row_wdata),
    .raddr (row_raddr),
    .rdata (peak_row_dout));

  // datapath pipelines: no reset needed beyond the valid bits
  always @(posedge rm_clk) begin
    c1_i <= sample_i;
    c1_q <= sample_q;
    c1_negate <= window_position[11];
    c1_mem <= c_mem;
    c1_bank <= ^sample_addr;
    c1_index <= sample_addr[11:1];
    c1_last <= block_complete;
    // one stage of delay while the ROM looks up the cosine for this sample
    cx_i <= c1_i;
    cx_q <= c1_q;
    cx_negate <= c1_negate;
    cx_mem <= c1_mem;
    cx_bank <= c1_bank;
    cx_index <= c1_index;
    cx_last <= c1_last;
    c2_i <= cx_i;
    c2_q <= cx_q;
    c2_weight <= cx_negate ? WINDOW_ONE + cos_wide : WINDOW_ONE - cos_wide;
    c2_mem <= cx_mem;
    c2_bank <= cx_bank;
    c2_index <= cx_index;
    c2_last <= cx_last;
    c3_i <= c2_i * c2_weight;
    c3_q <= c2_q * c2_weight;
    c3_mem <= c2_mem;
    c3_bank <= c2_bank;
    c3_index <= c2_index;
    c3_last <= c2_last;
    fill_mem <= c3_mem;

    b2_a_bank <= b1_a_bank;
    b2_index_a <= b1_index_a;
    b2_index_b <= b1_index_b;
    m_a <= fft_a_out;
    m_br <= fft_b_out[24:0];
    m_bi <= fft_b_out[49:25];
    m_cos <= twiddle_cos;
    m_sin <= twiddle_sin;
    m_a_bank <= b2_a_bank;
    m_index_a <= b2_index_a;
    m_index_b <= b2_index_b;
    p_rc <= m_br * m_cos;
    p_is <= m_bi * m_sin;
    p_ic <= m_bi * m_cos;
    p_rs <= m_br * m_sin;
    p_a <= m_a;
    p_a_bank <= m_a_bank;
    p_index_a <= m_index_a;
    p_index_b <= m_index_b;
    t_real <= t_real_sum[43:17];
    t_imag <= t_imag_sum[43:17];
    t_a <= p_a;
    t_a_bank <= p_a_bank;
    t_index_a <= p_index_a;
    t_index_b <= p_index_b;
    o_a <= {sum_imag[25:1], sum_real[25:1]};
    o_b <= {diff_imag[25:1], diff_real[25:1]};
    o_a_bank <= t_a_bank;
    o_index_a <= t_index_a;
    o_index_b <= t_index_b;

    for (n = 2; n <= 12; n = n + 1) begin
      q_index[n] <= q_index[n - 1];
    end
    sq_real <= pass_out[24:0];
    sq_imag <= pass_out[49:25];
    old3 <= q_first ? 63'd0 : acc_dout;
    old4 <= old3;
    old5 <= old4;
    old6 <= old5;
    pr1 <= sq_real * sq_real;
    pi1 <= sq_imag * sq_imag;
    pr2 <= pr1;
    pi2 <= pi1;
    power_sum <= {1'b0, pr2} + {1'b0, pi2};
    acc_new <= old6 + {12'd0, power_sum};
    total8 <= acc_new;
    exponent9 <= leading_one(total8);
    zero9 <= (total8 == 63'd0);
    total9 <= total8;
    exponent10 <= exponent9;
    zero10 <= zero9;
    // the log ROM port is lent to the count for the three cycles after a start: the first power pass is
    // at least a block later, so the two never meet
    mantissa <= (count_step == 2'd1) ? count_normalized[14:5] : normalized[61:52];
    average_base11 <= $signed({3'd0, exponent10, 8'd0}) - $signed({5'd0, count_log});
    zero11 <= zero10;
    // kept between 0 and the peak: rounding in the two logs may otherwise put an average a step past either
    log_value <= (zero11 || average_raw[16]) ? 16'd0 :
                 (average_raw[15:0] > peak_max11) ? peak_max11 : average_raw[15:0];
    lanes <= {log_value, lanes[47:16]};

    // the peak is kept as 256 x log2: the log is monotonic, so the largest log is the log of the largest power
    peak_power7 <= power_sum[49:0];
    peak_exponent7 <= leading_one({13'd0, power_sum[49:0]});
    peak_zero7 <= (power_sum[49:0] == 50'd0);
    peak_mantissa <= peak_normalized[48:39];
    peak_exponent8 <= peak_exponent7;
    peak_zero8 <= peak_zero7;
    peak_exponent9 <= peak_exponent8;
    peak_zero9 <= peak_zero8;
    peak_log10 <= peak_zero9 ? 16'd0 : {2'd0, peak_exponent9, 8'd0} + {8'd0, peak_log_data};
    peak_old10 <= q_first ? 16'd0 : peak_dout;
    peak_max11 <= (peak_log10 > peak_old10) ? peak_log10 : peak_old10;
    peak_value <= peak_max11;
    peak_lanes <= {peak_value, peak_lanes[47:16]};
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      running <= 1'b0;
      start_armed <= 1'b1;
      error_valid <= 1'b0;
      log2n <= DEFAULT_FFT_LOG2;
      avg_count <= 16'd1 << DEFAULT_AVG_LOG2;
      count_step <= 2'd0;
      count_exponent <= 4'd0;
      count_log <= 12'd0;
      row_period_us <= DEFAULT_ROW_PERIOD_US;
      prescale <= {PRESCALE_WIDTH{1'b0}};
      period_count <= 32'd0;
      row_due <= 1'b0;
      frame_dropped <= 1'b0;
      samples_used <= 64'd0;
      c_state <= C_IDLE;
      c_mem <= 1'b0;
      c_block <= 16'd0;
      collect_index <= 13'd0;
      mem_full <= 2'b00;
      mem_first <= 2'b00;
      mem_final <= 2'b00;
      mem_row_index0 <= 48'd0;
      mem_row_index1 <= 48'd0;
      e_state <= E_IDLE;
      e_mem <= 1'b0;
      e_first <= 1'b0;
      e_final <= 1'b0;
      e_row_index <= 48'd0;
      drain <= 5'd0;
      stage <= 4'd0;
      butterfly_index <= 12'd0;
      acc_index <= 13'd0;
      emit_tick_seen <= 1'b0;
      frame_sequence <= 32'd0;
      discontinuity_pending <= 1'b0;
      dropped_pending <= 1'b0;
      header_sample_index <= 48'd0;
      header_discontinuity <= 1'b0;
      header_dropped <= 1'b0;
      emit_state <= EMIT_HEADER0;
      emit_index <= 11'd0;
      m_axis_tdata <= 64'd0;
      m_axis_tvalid <= 1'b0;
      m_axis_tlast <= 1'b0;
      selftest_active <= 1'b0;
      selftest_lfsr <= SELFTEST_LFSR_SEED;
      selftest_signature <= 32'd0;
      selftest_done <= 1'b0;
      selftest_pass <= 1'b0;
      sign_index <= 12'd0;
      sign_valid <= 1'b0;
      sign_peak <= 1'b0;
      data_we <= 4'd0;
      data_waddr <= 44'd0;
      data_wdata <= 200'd0;
      bank0_raddr <= 11'd0;
      bank1_raddr <= 11'd0;
      acc_raddr <= 12'd0;
      acc_we <= 1'b0;
      acc_waddr <= 12'd0;
      acc_wdata <= 63'd0;
      peak_raddr <= 12'd0;
      peak_we <= 1'b0;
      peak_waddr <= 12'd0;
      peak_wdata <= 16'd0;
      row_we <= 1'b0;
      row_waddr <= 10'd0;
      average_row_wdata <= 64'd0;
      peak_row_wdata <= 64'd0;
      twiddle_index <= 11'd0;
      window_index <= 11'd0;
      c1_valid <= 1'b0;
      cx_valid <= 1'b0;
      c2_valid <= 1'b0;
      c3_valid <= 1'b0;
      fill_done <= 1'b0;
      b1_valid <= 1'b0;
      b1_a_bank <= 1'b0;
      b1_index_a <= 11'd0;
      b1_index_b <= 11'd0;
      b2_valid <= 1'b0;
      m_valid <= 1'b0;
      p_valid <= 1'b0;
      t_valid <= 1'b0;
      o_valid <= 1'b0;
      q_valid <= 12'd0;
      q_index[1] <= 12'd0;
      q_first <= 1'b0;
      q_final <= 1'b0;
    end else begin
      error_valid <= 1'b0;
      frame_dropped <= 1'b0;
      selftest_done <= 1'b0;

      // window pipeline into the memory being filled
      c1_valid <= sample_valid;
      cx_valid <= c1_valid;
      c2_valid <= cx_valid;
      c3_valid <= c2_valid;
      fill_done <= c3_valid && c3_last;
      // butterfly pipeline
      b1_valid <= 1'b0;
      b2_valid <= b1_valid;
      m_valid <= b2_valid;
      p_valid <= m_valid;
      t_valid <= p_valid;
      o_valid <= t_valid;
      // power pipeline
      q_valid <= {q_valid[11:1], 1'b0};

      // the collector and the engine never write the same memory: each works only on one the other has released
      for (n = 0; n < 4; n = n + 1) begin
        if (c3_valid && (c3_mem == n[1])) begin
          data_we[n] <= (c3_bank == n[0]);
          data_waddr[11 * n +: 11] <= c3_index;
          data_wdata[50 * n +: 50] <= {c3_q_round[30:6], c3_i_round[30:6]};
        end else if (o_valid && (e_mem == n[1])) begin
          data_we[n] <= 1'b1;
          data_waddr[11 * n +: 11] <= (o_a_bank == n[0]) ? o_index_a : o_index_b;
          data_wdata[50 * n +: 50] <= (o_a_bank == n[0]) ? o_a : o_b;
        end else begin
          data_we[n] <= 1'b0;
        end
      end
      if (fill_done) begin
        mem_full[fill_mem] <= 1'b1;
      end

      acc_we <= q_valid[7];
      acc_waddr <= q_index[7];
      acc_wdata <= acc_new;
      peak_raddr <= q_index[7];
      peak_we <= q_valid[11];
      peak_waddr <= q_index[11];
      peak_wdata <= peak_max11;
      row_we <= q_valid[12] && q_final && (q_index[12][1:0] == 2'd3);
      row_waddr <= q_index[12][11:2];
      average_row_wdata <= {log_value, lanes};
      peak_row_wdata <= {peak_value, peak_lanes};

      if (!m_axis_tvalid || m_axis_tready) begin
        m_axis_tvalid <= 1'b0;
        m_axis_tlast <= 1'b0;
      end

      if (sample_valid && !selftest_active) begin
        samples_used <= samples_used + 64'd1;
      end

      // 256 x log2(avg_count) through the log ROM: address in step 1, data in step 2, sum in step 3
      case (count_step)
        2'd1: begin
          count_exponent <= count_leading;
          count_step <= 2'd2;
        end
        2'd2: count_step <= 2'd3;
        2'd3: begin
          count_log <= {count_exponent, 8'd0} + {4'd0, log_data};
          count_step <= 2'd0;
        end
        default: ;
      endcase

      if ((e_state == E_IDLE) && (c_state == C_IDLE) && !running && !collect_busy) begin
        if (selftest_start) begin
          selftest_active <= 1'b1;
          selftest_lfsr <= SELFTEST_LFSR_SEED;
          selftest_signature <= SELFTEST_SEED;
          log2n <= MAX_FFT_LOG2;
          avg_count <= SELFTEST_AVG_COUNT;
          count_step <= 2'd1;
          mem_full <= 2'b00;
          c_mem <= 1'b0;
          e_mem <= 1'b0;
          c_block <= 16'd0;
          c_state <= C_WAIT_MEMORY;
        end else if (run && start_armed && !selftest_active) begin
          start_armed <= 1'b0;
          if (config_valid) begin
            running <= 1'b1;
            log2n <= reg_fft_log2;
            // AVG_COUNT 0 must keep the 1.1 meaning, 2^AVG_LOG2: drivers written for 1.1 never write it
            avg_count <= (reg_avg_count != 32'd0) ? reg_avg_count[15:0] : (16'd1 << reg_avg_log2);
            count_step <= 2'd1;
            row_period_us <= reg_row_period_us;
            prescale <= {PRESCALE_WIDTH{1'b0}};
            period_count <= 32'd0;
            row_due <= 1'b1;
            frame_sequence <= 32'd0;
            discontinuity_pending <= 1'b0;
            dropped_pending <= 1'b0;
            mem_full <= 2'b00;
            c_mem <= 1'b0;
            e_mem <= 1'b0;
            c_block <= 16'd0;
            c_state <= C_WAIT_ROW;
          end else begin
            error_valid <= 1'b1;
          end
        end
      end

      case (c_state)
        C_WAIT_ROW: begin
          if (row_due) begin
            row_due <= 1'b0;
            c_block <= 16'd0;
            c_state <= C_WAIT_MEMORY;
          end
        end

        C_WAIT_MEMORY: begin
          if (!mem_full[c_mem]) begin
            collect_index <= 13'd0;
            mem_first[c_mem] <= (c_block == 16'd0);
            mem_final[c_mem] <= row_complete;
            c_state <= C_COLLECT;
          end
        end

        C_COLLECT: begin
          window_index <= window_position[10:0];
          if (sample_valid) begin
            if ((collect_index == 13'd0) && (c_block == 16'd0)) begin
              if (c_mem) begin
                mem_row_index1 <= s_axis_tuser[47:0];
              end else begin
                mem_row_index0 <= s_axis_tuser[47:0];
              end
            end
            selftest_lfsr <= {1'b0, selftest_lfsr[31:1]} ^ (selftest_lfsr[0] ? SELFTEST_LFSR_TAPS : 32'd0);
            collect_index <= collect_index + 13'd1;
            if (block_complete) begin
              c_mem <= !c_mem;
              if (row_complete) begin
                c_block <= 16'd0;
                if (selftest_active) begin
                  c_state <= C_IDLE;
                end else if (row_due) begin
                  row_due <= 1'b0;
                  c_state <= C_WAIT_MEMORY;
                end else begin
                  c_state <= C_WAIT_ROW;
                end
              end else begin
                c_block <= c_block + 16'd1;
                // the next block goes straight into the other memory if the engine has released it
                if (!mem_full[!c_mem]) begin
                  collect_index <= 13'd0;
                  mem_first[!c_mem] <= 1'b0;
                  mem_final[!c_mem] <= (c_block + 16'd1 == last_block);
                end else begin
                  c_state <= C_WAIT_MEMORY;
                end
              end
            end
          end
        end

        default: ;
      endcase

      case (e_state)
        E_IDLE: begin
          if (mem_full[e_mem] && (running || selftest_active)) begin
            stage <= 4'd0;
            butterfly_index <= 12'd0;
            e_first <= mem_first[e_mem];
            e_final <= mem_final[e_mem];
            if (mem_first[e_mem]) begin
              e_row_index <= e_mem ? mem_row_index1 : mem_row_index0;
            end
            e_state <= E_FFT;
          end
        end

        E_FFT: begin
          b1_valid <= 1'b1;
          b1_a_bank <= butterfly_a_bank;
          b1_index_a <= butterfly_a[11:1];
          b1_index_b <= butterfly_b[11:1];
          bank0_raddr <= butterfly_a_bank ? butterfly_b[11:1] : butterfly_a[11:1];
          bank1_raddr <= butterfly_a_bank ? butterfly_a[11:1] : butterfly_b[11:1];
          twiddle_index <= butterfly_k[10:0];
          butterfly_index <= butterfly_index + 12'd1;
          if (butterfly_index == last_butterfly) begin
            drain <= DRAIN_CYCLES;
            e_state <= E_FFT_DRAIN;
          end
        end

        E_FFT_DRAIN: begin
          drain <= drain - 5'd1;
          if (drain == 5'd0) begin
            butterfly_index <= 12'd0;
            if (stage == log2n - 4'd1) begin
              acc_index <= 13'd0;
              q_first <= e_first;
              q_final <= e_final;
              e_state <= E_ACC;
            end else begin
              stage <= stage + 4'd1;
              e_state <= E_FFT;
            end
          end
        end

        E_ACC: begin
          bank0_raddr <= acc_index[11:1];
          bank1_raddr <= acc_index[11:1];
          acc_raddr <= acc_index[11:0];
          q_valid[1] <= 1'b1;
          q_index[1] <= acc_index[11:0];
          acc_index <= acc_index + 13'd1;
          if (acc_index == fft_size - 13'd1) begin
            drain <= DRAIN_CYCLES;
            e_state <= E_ACC_DRAIN;
          end
        end

        E_ACC_DRAIN: begin
          drain <= drain - 5'd1;
          if (drain == 5'd0) begin
            mem_full[e_mem] <= 1'b0;
            e_mem <= !e_mem;
            if (!e_final) begin
              e_state <= E_IDLE;
            end else if (selftest_active) begin
              sign_index <= 12'd0;
              e_state <= E_SIGN;
            end else begin
              header_sample_index <= e_row_index;
              header_discontinuity <= discontinuity_pending;
              header_dropped <= dropped_pending;
              discontinuity_pending <= 1'b0;
              dropped_pending <= 1'b0;
              emit_state <= EMIT_HEADER0;
              emit_index <= 11'd0;
              emit_tick_seen <= 1'b0;
              e_state <= E_EMIT;
            end
          end
        end

        E_EMIT: begin
          if (!m_axis_tvalid || m_axis_tready) begin
            case (emit_state)
              EMIT_HEADER0: begin
                m_axis_tdata <= {2'd0, PAYLOAD_CHANNELS, 2'd0, header_dropped, header_discontinuity,
                                 HEADER_BYTES, ABI_MINOR, ABI_MAJOR, MAGIC};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_HEADER1;
              end
              EMIT_HEADER1: begin
                m_axis_tdata <= {frame_sequence, PAYLOAD_FORMAT_SPEC_AVG_PEAK_U16, MODULE_ID};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_HEADER2;
              end
              EMIT_HEADER2: begin
                m_axis_tdata <= {16'd0, header_sample_index};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_HEADER3;
              end
              EMIT_HEADER3: begin
                m_axis_tdata <= {32'd0, 17'd0, fft_size, 2'b00};
                m_axis_tvalid <= 1'b1;
                emit_state <= EMIT_LOAD;
              end
              EMIT_LOAD: begin
                m_axis_tdata <= emit_peak ? peak_row_dout : average_row_dout;
                m_axis_tvalid <= 1'b1;
                m_axis_tlast <= (emit_index == last_word);
                emit_index <= emit_index + 11'd1;
                if (emit_index == last_word) begin
                  frame_sequence <= frame_sequence + 32'd1;
                  e_state <= E_IDLE;
                end else begin
                  emit_state <= EMIT_READ;
                end
              end
              // the row RAMs need one cycle to show the word at the new index
              default: emit_state <= EMIT_LOAD;
            endcase
          end
        end

        E_SIGN: begin
          sign_valid <= 1'b1;
          sign_peak <= sign_index[10];
          sign_index <= sign_index + 12'd1;
          if (sign_index[10:0] == 11'd2047) begin
            e_state <= E_SIGN_DONE;
          end
        end

        E_SIGN_DONE: begin
          sign_valid <= 1'b0;
          if (!sign_valid) begin
            selftest_active <= 1'b0;
            selftest_done <= 1'b1;
            selftest_pass <= (selftest_signature == SELFTEST_EXPECTED);
            e_state <= E_IDLE;
          end
        end

        // in-flight RAM writes of an abandoned row must land before a new start
        E_ABORT: begin
          drain <= drain - 5'd1;
          if (drain == 5'd0) begin
            mem_full <= 2'b00;
            e_state <= E_IDLE;
          end
        end

        default: e_state <= E_IDLE;
      endcase

      if (sign_valid) begin
        selftest_signature <= {selftest_signature[30:0], 1'b0} ^
          (selftest_signature[31] ? SELFTEST_POLYNOMIAL : 32'd0) ^
          (sign_peak ? peak_row_dout[63:32] ^ peak_row_dout[31:0] : average_row_dout[63:32] ^ average_row_dout[31:0]);
      end

      if (!run) begin
        start_armed <= 1'b1;
        if (running) begin
          running <= 1'b0;
          c_state <= C_IDLE;
          // a frame already on the output is completed; anything earlier is abandoned
          if (e_state != E_EMIT) begin
            drain <= DRAIN_CYCLES;
            e_state <= E_ABORT;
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
          if (e_state == E_EMIT) begin
            if (emit_tick_seen) begin
              frame_dropped <= 1'b1;
              dropped_pending <= 1'b1;
            end
            emit_tick_seen <= 1'b1;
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
