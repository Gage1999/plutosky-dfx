/*
 * fm-v1 reconfigurable module (RM ABI 1.2, module ID 0x0004)
 * Broadcast FM receiver on RX1: oscillator and mixer, CIC, channel filter,
 * CORDIC discriminator, de-emphasis, audio filter and DC removal to 48 kHz
 * mono in AUDIO_S32 frames, with squelch and SETTLING marks and readouts
 * Word for word the integer model in tb/fm_model.py
 */

`timescale 1ns/100ps

module fm_v1 #(
  parameter [31:0] BUILD_ID = 32'h00000000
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
  localparam [ 7:0] ABI_MINOR = 8'd2;
  localparam [ 7:0] HEADER_BYTES = 8'd32;
  localparam [15:0] MODULE_ID = 16'h0004;
  localparam [23:0] MODULE_VERSION = 24'h010000;
  localparam [15:0] PAYLOAD_FORMAT_AUDIO_S32 = 16'h0006;
  // channels_supported = 1 (RX1), EXTENSION
  localparam [31:0] CAPABILITIES = 32'h00000009;
  localparam [ 1:0] PAYLOAD_CHANNELS = 2'b01;
  localparam [15:0] ERROR_INVALID_CONFIG = 16'h0001;
  localparam [15:0] ERROR_OVERFLOW = 16'h0002;

  localparam [31:0] EXT_VERSION = 32'h00000100;
  localparam [ 9:0] REG_EXT_VERSION = 10'h040;
  localparam [ 9:0] REG_DECIMATION = 10'h041;
  localparam [ 9:0] REG_TUNE_STEP = 10'h042;
  localparam [ 9:0] REG_WIDTH = 10'h043;
  localparam [ 9:0] REG_DEEMPH_ALPHA = 10'h044;
  localparam [ 9:0] REG_FRAME_SAMPLES = 10'h045;
  localparam [ 9:0] REG_CHANNEL_POWER = 10'h046;
  localparam [ 9:0] REG_FREQ_TOTAL_LO = 10'h047;
  localparam [ 9:0] REG_FREQ_TOTAL_HI = 10'h048;
  localparam [ 9:0] REG_MEASUREMENTS = 10'h049;
  localparam [ 9:0] REG_SQUELCH_THRESHOLD = 10'h04A;
  localparam [ 9:0] REG_SQUELCH_HYSTERESIS = 10'h04B;
  localparam [ 9:0] REG_SETTLING_HOLD = 10'h04C;
  localparam [ 9:0] REG_SWING_PEAK = 10'h04D;

  localparam [31:0] DEFAULT_DECIMATION = 32'd64;
  localparam [15:0] DEFAULT_DEEMPH_ALPHA = 16'd3542;
  localparam [31:0] DEFAULT_FRAME_SAMPLES = 32'd1920;
  localparam [15:0] DEFAULT_SQUELCH_HYSTERESIS = 16'd255;
  localparam [31:0] SWING_EMPTY = 32'h7FFF8000;
  localparam [31:0] MIN_DECIMATION = 32'd5;
  localparam [31:0] MAX_DECIMATION = 32'd128;
  localparam [31:0] MIN_FRAME_SAMPLES = 32'd48;
  localparam [31:0] MAX_FRAME_SAMPLES = 32'd2048;

  localparam [ 7:0] HOLD_SAMPLES = 8'd240;
  localparam [ 7:0] SETTLE_SAMPLES = 8'd192;
  localparam signed [17:0] TWO_PI_SCALED = 18'sd102944;
  localparam [ 5:0] SQUELCH_WINDOW_LOG2 = 6'd8;
  localparam [ 5:0] READOUT_WINDOW_LOG2 = 6'd13;

  localparam [ 7:0] SELFTEST_DECIMATION = 8'd64;
  localparam [31:0] SELFTEST_TUNE_STEP = 32'h0FD55555;
  localparam [17:0] SELFTEST_BEATS = 18'd163840;
  localparam [ 8:0] SELFTEST_WORDS = 9'd256;
  localparam [31:0] SELFTEST_LFSR_SEED = 32'hACE1ACE1;
  localparam [31:0] SELFTEST_LFSR_TAPS = 32'hEDB88320;
  localparam [31:0] SELFTEST_SEED = 32'hFFFFFFFF;
  localparam [31:0] SELFTEST_POLYNOMIAL = 32'h04C11DB7;
  localparam [31:0] SELFTEST_EXPECTED = 32'hADBABD9E;

  localparam [3:0] P_IDLE = 4'd0;
  localparam [3:0] P_SQUARE = 4'd1;
  localparam [3:0] P_POWER = 4'd2;
  localparam [3:0] P_CORDIC = 4'd3;
  localparam [3:0] P_ANGLE = 4'd4;
  localparam [3:0] P_STATS = 4'd5;
  localparam [3:0] P_SQUELCH = 4'd6;
  localparam [3:0] P_READOUT = 4'd7;
  localparam [3:0] P_RING = 4'd8;
  localparam [3:0] P_DEEMPH = 4'd9;
  localparam [3:0] P_STORE = 4'd10;
  localparam [3:0] P_LOG = 4'd11;
  localparam [3:0] P_WRITE = 4'd12;

  localparam [2:0] L_FIND = 3'd0;
  localparam [2:0] L_NORMALIZE = 3'd1;
  localparam [2:0] L_READ = 3'd2;
  localparam [2:0] L_SUM = 3'd3;

  localparam [2:0] A_IDLE = 3'd0;
  localparam [2:0] A_MAC = 3'd1;
  localparam [2:0] A_DRAIN = 3'd2;
  localparam [2:0] A_DCR = 3'd3;
  localparam [2:0] A_OUT = 3'd4;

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

  reg  [31:0] reg_decimation;
  reg  [31:0] reg_tune_step;
  reg  [31:0] reg_width;
  reg  [15:0] reg_deemph_alpha;
  reg  [31:0] reg_frame_samples;
  reg  [15:0] reg_squelch_threshold;
  reg  [15:0] reg_squelch_hysteresis;
  reg         reg_settling_hold;
  reg         tune_written;

  reg  [15:0] channel_power;
  reg  [63:0] freq_total_latched;
  reg  [31:0] measurements;
  reg  [31:0] swing_peak;

  reg         running;
  reg         start_armed;
  reg         error_valid;
  reg  [15:0] error_code;
  reg         selftest_active;
  reg         selftest_done;
  reg         selftest_pass;
  reg  [31:0] selftest_signature;

  // configuration taken at the start
  reg  [ 6:0] group_last;
  reg  [10:0] period_last;
  reg  [11:0] frame_samples;
  reg  [ 5:0] shift;
  reg  [31:0] samples_per_frame;

  // input stage: counters, live settings in force and the oscillator
  reg  [ 6:0] group_count;
  reg  [10:0] period_count;
  reg  [31:0] phase;
  reg  [31:0] step;
  reg  [31:0] pending_step;
  reg         pending_valid;
  reg         hold;
  reg  [ 7:0] hold_left;
  reg  [ 7:0] settle_left;
  reg         discontinuity_pending;
  reg  [ 1:0] selftest_tick;
  reg  [17:0] selftest_beats_left;
  reg  [31:0] selftest_lfsr;

  // settings of each audio sample, from its first input beat to the end of its 240 kHz samples
  reg  [48:0] config_fifo [0:3];
  reg  [ 1:0] config_wptr;
  reg  [ 1:0] config_rptr;
  // sample_index of each audio sample's last input beat, for the frame header
  reg  [47:0] index_fifo [0:3];
  reg  [ 1:0] index_wptr;
  reg  [ 1:0] index_rptr;

  reg  [31:0] b_step;
  reg  [31:0] b_pending_step;
  reg         b_pending_valid;
  reg         b_hold;
  reg  [ 7:0] b_hold_left;
  reg  [ 7:0] b_settle_left;
  reg         b_mark;

  // oscillator, mixer and integrators, one beat per cycle at most
  reg                n1_valid;
  reg         [31:0] n1_phase;
  reg  signed [11:0] n1_i;
  reg  signed [11:0] n1_q;
  reg                n1_group_end;
  reg                n2_valid;
  reg         [ 1:0] n2_quadrant;
  reg  signed [37:0] n2_delta_product;
  reg  signed [11:0] n2_i;
  reg  signed [11:0] n2_q;
  reg                n2_group_end;
  reg                n3_valid;
  reg  signed [17:0] n3_sin;
  reg  signed [17:0] n3_cos;
  reg  signed [24:0] n3_delta;
  reg  signed [11:0] n3_i;
  reg  signed [11:0] n3_q;
  reg                n3_group_end;
  reg                n4_valid;
  reg  signed [17:0] n4_sin;
  reg  signed [17:0] n4_cos;
  reg  signed [42:0] n4_sin_correction;
  reg  signed [42:0] n4_cos_correction;
  reg  signed [11:0] n4_i;
  reg  signed [11:0] n4_q;
  reg                n4_group_end;
  reg                n5_valid;
  reg  signed [19:0] n5_sine;
  reg  signed [19:0] n5_cosine;
  reg  signed [11:0] n5_i;
  reg  signed [11:0] n5_q;
  reg                n5_group_end;
  reg                n6_valid;
  reg  signed [31:0] n6_ic;
  reg  signed [31:0] n6_qs;
  reg  signed [31:0] n6_qc;
  reg  signed [31:0] n6_is;
  reg                n6_group_end;
  reg                n7_valid;
  reg  signed [15:0] n7_i;
  reg  signed [15:0] n7_q;
  reg                n7_group_end;
  reg         [ 5:1] int_valid;
  reg         [ 5:1] int_group_end;
  reg  signed [50:0] int_i [1:5];
  reg  signed [50:0] int_q [1:5];

  // combs at 480 kHz, then the shift to the channel scale
  reg         [ 6:0] comb_valid;
  reg  signed [50:0] comb_i [0:5];
  reg  signed [50:0] comb_q [0:5];
  reg  signed [50:0] comb_prev_i [1:5];
  reg  signed [50:0] comb_prev_q [1:5];
  reg  signed [50:0] round_i;
  reg  signed [50:0] round_q;
  reg                cic_valid;
  reg  signed [23:0] cic_i;
  reg  signed [23:0] cic_q;

  // channel filter: 63-sample history, every second sample a 32-step multiply-accumulate
  reg  [ 5:0] ch_wptr;
  reg  [ 6:0] ch_fill;
  reg         ch_odd;
  reg         ch_busy;
  reg  [ 5:0] ch_newest;
  reg  [ 6:0] ch_job_fill;
  reg  [ 5:0] ch_k;
  reg  [ 5:0] ch_raddr_a;
  reg  [ 5:0] ch_raddr_b;
  wire [47:0] ch_rdata_a;
  wire [47:0] ch_rdata_b;
  reg  [ 4:0] ch_coef_addr;
  wire [17:0] ch_coef;
  reg  [ 4:1] ch_pipe_valid;
  reg  [ 4:1] ch_pipe_first;
  reg  [ 4:1] ch_pipe_last;
  reg  [ 2:1] ch_mask_a;
  reg  [ 2:1] ch_mask_b;
  reg  signed [24:0] ch_pre_i;
  reg  signed [24:0] ch_pre_q;
  reg  signed [17:0] ch_coef_reg;
  reg  signed [42:0] ch_prod_i;
  reg  signed [42:0] ch_prod_q;
  reg  signed [47:0] ch_acc_i;
  reg  signed [47:0] ch_acc_q;
  reg                ch_done;
  reg                ch_out_valid;
  reg  signed [23:0] ch_out_i;
  reg  signed [23:0] ch_out_q;

  // one 240 kHz sample at a time: power, angle, readouts, squelch, de-emphasis
  reg  [ 3:0] p_state;
  reg  [ 3:0] p_after_log;
  reg  signed [23:0] p_i;
  reg  signed [23:0] p_q;
  reg  signed [47:0] p_square_i;
  reg  signed [47:0] p_square_q;
  reg  [48:0] p_power;
  reg  signed [31:0] cordic_x;
  reg  signed [31:0] cordic_y;
  reg  [21:0] cordic_z;
  reg  [ 3:0] cordic_k;
  reg  [15:0] prev_angle;
  reg         first_angle;
  reg  signed [15:0] disc;
  reg  [63:0] freq_total;
  reg  signed [15:0] window_low;
  reg  signed [15:0] window_high;
  reg  [56:0] squelch_sum;
  reg  [61:0] readout_sum;
  reg  [ 7:0] squelch_count;
  reg  [12:0] readout_count;
  reg         squelch_closed;
  reg  [ 2:0] audio_phase;
  reg  [ 2:0] log_state;
  reg  [61:0] log_value;
  reg  [ 5:0] log_window;
  reg  [ 5:0] log_exponent;
  reg         log_zero;
  reg  [ 9:0] log_addr;
  wire [ 7:0] log_data;
  reg  [15:0] log_result;
  reg  signed [15:0] ring_low [0:31];
  reg  signed [15:0] ring_high [0:31];
  reg  [ 4:0] ring_wptr;
  reg  [ 5:0] ring_count;
  reg  [ 5:0] ring_index;
  reg  signed [15:0] scan_low;
  reg  signed [15:0] scan_high;
  reg  signed [23:0] deemph;
  reg  signed [41:0] deemph_product;
  wire [21:0] atan_value;
  wire [ 5:0] cic_shift_lookup;

  // audio filter: 255-sample history, every fifth sample a 128-step multiply-accumulate, then DC removal
  reg  [ 7:0] au_wptr;
  reg  [ 8:0] au_fill;
  reg  [ 2:0] a_state;
  reg  [ 7:0] au_newest;
  reg  [ 8:0] au_job_fill;
  reg  [ 7:0] au_k;
  reg  [ 7:0] au_raddr_a;
  reg  [ 7:0] au_raddr_b;
  wire [23:0] au_rdata_a;
  wire [23:0] au_rdata_b;
  reg  [ 6:0] au_coef_addr;
  wire [17:0] au_coef;
  reg  [ 4:1] au_pipe_valid;
  reg  [ 4:1] au_pipe_first;
  reg  [ 4:1] au_pipe_last;
  reg  [ 2:1] au_mask_a;
  reg  [ 2:1] au_mask_b;
  reg  signed [24:0] au_pre;
  reg  signed [17:0] au_coef_reg;
  reg  signed [42:0] au_prod;
  reg  signed [47:0] au_acc;
  reg         au_mark;
  reg         au_squelched;
  reg  signed [24:0] au_filtered;
  reg  signed [24:0] dcr_input;
  reg  signed [41:0] dcr_state;
  reg         au_word_valid;
  reg  [31:0] au_word;
  reg         au_word_clipped;

  // frames: two buffers of up to 2048 samples, two per beat
  reg         fill_buffer;
  reg  [10:0] fill_count;
  reg  [31:0] even_word;
  reg  [ 1:0] buffer_ready;
  reg  [47:0] buffer_index0;
  reg  [47:0] buffer_index1;
  reg  [ 1:0] buffer_clipped;
  reg         frame_we;
  reg  [10:0] frame_waddr;
  reg  [63:0] frame_wdata;
  reg  [10:0] frame_raddr;
  wire [63:0] frame_rdata;
  reg         sending;
  reg         send_buffer;
  reg  [ 2:0] emit_state;
  reg  [ 9:0] emit_index;
  reg  [31:0] frame_sequence;
  reg         dropped_pending;
  reg         header_discontinuity;
  reg         header_dropped;
  reg         header_clipped;
  reg         frame_dropped;
  reg  [ 8:0] selftest_words;
  reg  [31:0] selftest_even;

  integer n;

  wire        unused = &{1'b0, s_axis_tdata[63:28], s_axis_tdata[15:12], s_axis_tuser[63:49], s_axis_tlast,
                         ext_waddr[1:0], ext_raddr[1:0], n2_delta_product[37], n2_delta_product[10:0],
                         sin_round[31:0], cos_round[31:0], mixed_i_sum[32], mixed_i_sum[15:0], mixed_q_sum[32],
                         mixed_q_sum[15:0], round_i_shifted[50:24], round_q_shifted[50:24], ch_round_i[16:0],
                         ch_round_q[16:0], au_round[47:44], au_round[18:0], cordic_rounded[5:0],
                         deemph_step[41:24], log_normalized[61], log_normalized[50:0]};

  wire        dp_active = running || selftest_active;
  wire        config_valid = (reg_decimation >= MIN_DECIMATION) && (reg_decimation <= MAX_DECIMATION) &&
                             (reg_width == 32'd0) && (reg_frame_samples >= MIN_FRAME_SAMPLES) &&
                             (reg_frame_samples <= MAX_FRAME_SAMPLES) && (reg_frame_samples[1:0] == 2'd0);
  wire [31:0] frame_bytes = {reg_frame_samples[29:0], 2'b00} + 32'd32;
  wire        input_beat = s_axis_tvalid && s_axis_tready;
  wire        frame_out = m_axis_tvalid && m_axis_tready && m_axis_tlast;
  wire        idle = !dp_active && !sending && !m_axis_tvalid;

  // must follow run combinationally: quiesce requires tready to drop at once
  assign s_axis_tready = running && run;

  wire        selftest_beat = selftest_active && (selftest_tick == 2'd2) && (selftest_beats_left != 18'd0);
  wire        in_valid = selftest_active ? selftest_beat : (running && input_beat);
  wire signed [11:0] in_i = selftest_active ? selftest_lfsr[11:0] : s_axis_tdata[11:0];
  wire signed [11:0] in_q = selftest_active ? selftest_lfsr[27:16] : s_axis_tdata[27:16];
  wire        boundary = in_valid && (period_count == 11'd0);
  wire        hold_request = selftest_active ? 1'b0 : reg_settling_hold;
  wire        tune_request = !selftest_active && tune_written;
  wire [31:0] phase_step = boundary ? b_step : step;

  wire [48:0] config_head = config_fifo[config_rptr];
  wire        head_mark = config_head[48];
  wire [15:0] head_alpha = config_head[47:32];
  wire [15:0] head_threshold = config_head[31:16];
  wire [15:0] head_hysteresis = config_head[15:0];

  wire        [17:0] sine_straight;
  wire        [17:0] sine_mirrored;
  wire signed [19:0] leftover = {~n1_phase[19], n1_phase[18:0]};
  wire signed [17:0] table_straight = sine_straight;
  wire signed [17:0] table_mirrored = sine_mirrored;
  wire signed [24:0] delta_rounded = n2_delta_product[36:12] + {24'd0, n2_delta_product[11]};
  wire signed [42:0] sin_round = n4_sin_correction + 43'sd2147483648;
  wire signed [42:0] cos_round = n4_cos_correction + 43'sd2147483648;
  wire signed [10:0] sin_correction = sin_round[42:32];
  wire signed [10:0] cos_correction = cos_round[42:32];
  wire signed [19:0] sin_base = {n4_sin, 2'b00};
  wire signed [19:0] cos_base = {n4_cos, 2'b00};
  wire signed [32:0] mixed_i_sum = n6_ic + n6_qs + 33'sd32768;
  wire signed [32:0] mixed_q_sum = n6_qc - n6_is + 33'sd32768;
  wire signed [50:0] round_bias = 51'sd1 <<< (shift - 6'd1);
  wire signed [50:0] round_i_shifted = round_i >>> shift;
  wire signed [50:0] round_q_shifted = round_q >>> shift;

  wire signed [23:0] ch_a_i = ch_mask_a[2] ? 24'sd0 : $signed(ch_rdata_a[23:0]);
  wire signed [23:0] ch_a_q = ch_mask_a[2] ? 24'sd0 : $signed(ch_rdata_a[47:24]);
  wire signed [23:0] ch_b_i = ch_mask_b[2] ? 24'sd0 : $signed(ch_rdata_b[23:0]);
  wire signed [23:0] ch_b_q = ch_mask_b[2] ? 24'sd0 : $signed(ch_rdata_b[47:24]);
  wire signed [47:0] ch_round_i = ch_acc_i + 48'sd65536;
  wire signed [47:0] ch_round_q = ch_acc_q + 48'sd65536;
  wire signed [30:0] ch_scaled_i = ch_round_i[47:17];
  wire signed [30:0] ch_scaled_q = ch_round_q[47:17];
  wire [ 5:0] ch_age_a = 6'd31 + ch_k;
  wire [ 5:0] ch_age_b = 6'd31 - ch_k;

  wire signed [23:0] au_a = au_mask_a[2] ? 24'sd0 : $signed(au_rdata_a);
  wire signed [23:0] au_b = au_mask_b[2] ? 24'sd0 : $signed(au_rdata_b);
  wire [ 7:0] au_age_a = 8'd127 + au_k;
  wire [ 7:0] au_age_b = 8'd127 - au_k;
  wire signed [47:0] au_round = au_acc + 48'sd262144;
  wire signed [24:0] au_scaled = au_round[43:19];
  wire signed [25:0] dcr_diff = au_filtered - dcr_input;
  wire signed [41:0] dcr_next = dcr_state + ($signed({{4{dcr_diff[25]}}, dcr_diff, 12'd0})) -
                                ((dcr_state + 42'sd1024) >>> 11);
  wire signed [41:0] dcr_rounded = (dcr_next + 42'sd2048) >>> 12;
  wire        dcr_high = dcr_rounded > 42'sd8388607;
  wire        dcr_low = dcr_rounded < -42'sd8388608;

  wire signed [31:0] cordic_x_shift = cordic_x >>> cordic_k;
  wire signed [31:0] cordic_y_shift = cordic_y >>> cordic_k;
  wire        [21:0] cordic_rounded = cordic_z + 22'd32;
  wire        [15:0] angle = cordic_rounded[21:6];
  wire signed [15:0] angle_difference = angle - prev_angle;
  wire signed [24:0] deemph_target = {disc[15], disc, 8'd0};
  wire signed [24:0] deemph_diff = deemph_target - {deemph[23], deemph};
  wire signed [41:0] deemph_step = (deemph_product + 42'sd32768) >>> 16;
  wire        [61:0] log_normalized = log_value << (6'd61 - log_exponent);
  wire signed [16:0] log_sum = $signed({3'd0, log_exponent, 8'd0}) + $signed({9'd0, log_data}) -
                               $signed({3'd0, log_window, 8'd0});
  wire        [56:0] power_wide = {8'd0, p_power};
  wire        [56:0] squelch_total = squelch_sum + power_wide;
  wire        [61:0] readout_total = readout_sum + {13'd0, p_power};
  wire signed [17:0] squelch_close_level = $signed({2'b00, head_threshold}) - $signed({2'b00, head_hysteresis});
  wire        fill_last = ({1'b0, fill_count} == frame_samples - 12'd1);
  wire        emit_last = ({1'b0, emit_index} == frame_samples[11:1] - 11'd1);
  wire [31:0] selftest_next = {selftest_signature[30:0], 1'b0} ^
                              (selftest_signature[31] ? SELFTEST_POLYNOMIAL : 32'd0) ^ au_word ^ selftest_even;
  // a sample arriving at an engine still busy with the last one is lost
  wire        overflow = (ch_out_valid && (p_state != P_IDLE)) || (cic_valid && ch_odd && ch_busy) ||
                         ((p_state == P_WRITE) && (audio_phase == 3'd4) && (a_state != A_IDLE));

  /* Position of the highest set bit of a value of up to 62 bits; 0 when none is set */
  function [5:0] leading_one(input [61:0] value);
    integer i;
    begin
      leading_one = 6'd0;
      for (i = 0; i < 62; i = i + 1) begin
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
    .error_code (error_code),
    .input_beat (input_beat),
    .frame_out (frame_out),
    .frame_dropped (frame_dropped),
    .frame_saturated (frame_out && header_clipped),
    .irq_module (16'd0),
    .ext_waddr (ext_waddr),
    .ext_wdata (ext_wdata),
    .ext_wen (ext_wen),
    .ext_raddr (ext_raddr),
    .ext_rdata (ext_rdata));

  fm_v1_rom i_rom (
    .clk (rm_clk),
    .sine_addr_a (n1_phase[29:20]),
    .sine_a (sine_straight),
    .sine_addr_b (~n1_phase[29:20]),
    .sine_b (sine_mirrored),
    .channel_addr (ch_coef_addr),
    .channel_coef (ch_coef),
    .audio_addr (au_coef_addr),
    .audio_coef (au_coef),
    .log_addr (log_addr),
    .log_data (log_data),
    .atan_index (cordic_k),
    .atan_value (atan_value),
    .decimation (reg_decimation[7:0]),
    .cic_shift (cic_shift_lookup));

  sdp_ram #(.WIDTH (48), .ADDR_WIDTH (6)) i_channel_a (
    .clk (rm_clk), .we (cic_valid), .waddr (ch_wptr), .wdata ({cic_q, cic_i}),
    .raddr (ch_raddr_a), .rdata (ch_rdata_a));

  sdp_ram #(.WIDTH (48), .ADDR_WIDTH (6)) i_channel_b (
    .clk (rm_clk), .we (cic_valid), .waddr (ch_wptr), .wdata ({cic_q, cic_i}),
    .raddr (ch_raddr_b), .rdata (ch_rdata_b));

  sdp_ram #(.WIDTH (24), .ADDR_WIDTH (8)) i_audio_a (
    .clk (rm_clk), .we (p_state == P_WRITE), .waddr (au_wptr), .wdata (deemph),
    .raddr (au_raddr_a), .rdata (au_rdata_a));

  sdp_ram #(.WIDTH (24), .ADDR_WIDTH (8)) i_audio_b (
    .clk (rm_clk), .we (p_state == P_WRITE), .waddr (au_wptr), .wdata (deemph),
    .raddr (au_raddr_b), .rdata (au_rdata_b));

  sdp_ram #(.WIDTH (64), .ADDR_WIDTH (11)) i_frames (
    .clk (rm_clk), .we (frame_we), .waddr (frame_waddr), .wdata (frame_wdata),
    .raddr (frame_raddr), .rdata (frame_rdata));

  always @(*) begin
    case (ext_raddr[11:2])
      REG_EXT_VERSION: ext_rdata = EXT_VERSION;
      REG_DECIMATION: ext_rdata = reg_decimation;
      REG_TUNE_STEP: ext_rdata = reg_tune_step;
      REG_WIDTH: ext_rdata = reg_width;
      REG_DEEMPH_ALPHA: ext_rdata = {16'd0, reg_deemph_alpha};
      REG_FRAME_SAMPLES: ext_rdata = reg_frame_samples;
      REG_CHANNEL_POWER: ext_rdata = {16'd0, channel_power};
      REG_FREQ_TOTAL_LO: ext_rdata = freq_total_latched[31:0];
      REG_FREQ_TOTAL_HI: ext_rdata = freq_total_latched[63:32];
      REG_MEASUREMENTS: ext_rdata = measurements;
      REG_SQUELCH_THRESHOLD: ext_rdata = {16'd0, reg_squelch_threshold};
      REG_SQUELCH_HYSTERESIS: ext_rdata = {16'd0, reg_squelch_hysteresis};
      REG_SETTLING_HOLD: ext_rdata = {31'd0, reg_settling_hold};
      REG_SWING_PEAK: ext_rdata = swing_peak;
      default: ext_rdata = 32'd0;
    endcase
  end

  // live settings taken at an audio-sample boundary, in the model's order: the hold, TUNE_STEP, then a due step
  always @(*) begin
    b_step = step;
    b_pending_step = pending_step;
    b_pending_valid = pending_valid;
    b_hold = hold;
    b_hold_left = hold_left;
    b_settle_left = settle_left;
    if (hold_request != hold) begin
      if (hold_request) begin
        if (pending_valid) begin
          b_step = pending_step;
          b_pending_valid = 1'b0;
        end
        b_hold_left = 8'd0;
      end else begin
        b_hold_left = 8'd0;
        b_settle_left = SETTLE_SAMPLES;
      end
      b_hold = hold_request;
    end
    if (tune_request) begin
      if (b_hold) begin
        b_step = reg_tune_step;
      end else begin
        b_pending_step = reg_tune_step;
        b_pending_valid = 1'b1;
        b_hold_left = HOLD_SAMPLES;
        b_settle_left = SETTLE_SAMPLES;
      end
    end
    if (b_pending_valid && (b_hold_left == 8'd0)) begin
      b_step = b_pending_step;
      b_pending_valid = 1'b0;
    end
    b_mark = b_hold || (b_hold_left != 8'd0) || (b_settle_left != 8'd0);
  end

  // extension registers; a TUNE_STEP write is a retune even with the same value
  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      reg_decimation <= DEFAULT_DECIMATION;
      reg_tune_step <= 32'd0;
      reg_width <= 32'd0;
      reg_deemph_alpha <= DEFAULT_DEEMPH_ALPHA;
      reg_frame_samples <= DEFAULT_FRAME_SAMPLES;
      reg_squelch_threshold <= 16'd0;
      reg_squelch_hysteresis <= DEFAULT_SQUELCH_HYSTERESIS;
      reg_settling_hold <= 1'b0;
      tune_written <= 1'b0;
    end else begin
      if ((boundary && tune_request) || (dp_active == 1'b0)) begin
        tune_written <= 1'b0;
      end
      if (ext_wen) begin
        case (ext_waddr[11:2])
          REG_DECIMATION: reg_decimation <= ext_wdata;
          REG_TUNE_STEP: begin
            reg_tune_step <= ext_wdata;
            tune_written <= 1'b1;
          end
          REG_WIDTH: reg_width <= ext_wdata;
          REG_DEEMPH_ALPHA: reg_deemph_alpha <= ext_wdata[15:0];
          REG_FRAME_SAMPLES: reg_frame_samples <= ext_wdata;
          REG_SQUELCH_THRESHOLD: reg_squelch_threshold <= ext_wdata[15:0];
          REG_SQUELCH_HYSTERESIS: reg_squelch_hysteresis <= ext_wdata[15:0];
          REG_SETTLING_HOLD: reg_settling_hold <= ext_wdata[0];
          default: ;
        endcase
      end
    end
  end

  // datapath registers that need no reset: each stage loads only with a valid sample, and is read only then
  always @(posedge rm_clk) begin
    if (in_valid) begin
      n1_phase <= phase;
      n1_i <= in_i;
      n1_q <= in_q;
      n1_group_end <= (group_count == group_last);
    end
    if (n1_valid) begin
      n2_quadrant <= n1_phase[31:30];
      n2_delta_product <= leftover * TWO_PI_SCALED;
      n2_i <= n1_i;
      n2_q <= n1_q;
      n2_group_end <= n1_group_end;
    end
    if (n2_valid) begin
      case (n2_quadrant)
        2'd0: begin
          n3_sin <= table_straight;
          n3_cos <= table_mirrored;
        end
        2'd1: begin
          n3_sin <= table_mirrored;
          n3_cos <= -table_straight;
        end
        2'd2: begin
          n3_sin <= -table_straight;
          n3_cos <= -table_mirrored;
        end
        default: begin
          n3_sin <= -table_mirrored;
          n3_cos <= table_straight;
        end
      endcase
      n3_delta <= delta_rounded;
      n3_i <= n2_i;
      n3_q <= n2_q;
      n3_group_end <= n2_group_end;
    end
    if (n3_valid) begin
      n4_sin_correction <= n3_delta * n3_cos;
      n4_cos_correction <= n3_delta * n3_sin;
      n4_sin <= n3_sin;
      n4_cos <= n3_cos;
      n4_i <= n3_i;
      n4_q <= n3_q;
      n4_group_end <= n3_group_end;
    end
    if (n4_valid) begin
      n5_sine <= sin_base + {{9{sin_correction[10]}}, sin_correction};
      n5_cosine <= cos_base - {{9{cos_correction[10]}}, cos_correction};
      n5_i <= n4_i;
      n5_q <= n4_q;
      n5_group_end <= n4_group_end;
    end
    if (n5_valid) begin
      n6_ic <= n5_i * n5_cosine;
      n6_qs <= n5_q * n5_sine;
      n6_qc <= n5_q * n5_cosine;
      n6_is <= n5_i * n5_sine;
      n6_group_end <= n5_group_end;
    end
    if (n6_valid) begin
      n7_i <= mixed_i_sum[31:16];
      n7_q <= mixed_q_sum[31:16];
      n7_group_end <= n6_group_end;
    end
    if (n7_valid) begin
      int_group_end[1] <= n7_group_end;
    end
    for (n = 2; n <= 5; n = n + 1) begin
      if (int_valid[n - 1]) begin
        int_group_end[n] <= int_group_end[n - 1];
      end
    end
    if (int_valid[5]) begin
      comb_i[0] <= int_i[5];
      comb_q[0] <= int_q[5];
    end
    if (comb_valid[5]) begin
      round_i <= comb_i[5] + round_bias;
      round_q <= comb_q[5] + round_bias;
    end
    if (comb_valid[6]) begin
      cic_i <= round_i_shifted[23:0];
      cic_q <= round_q_shifted[23:0];
    end

    if (ch_pipe_valid[1]) begin
      ch_mask_a[2] <= ch_mask_a[1];
      ch_mask_b[2] <= ch_mask_b[1];
      ch_pipe_first[2] <= ch_pipe_first[1];
      ch_pipe_last[2] <= ch_pipe_last[1];
    end
    if (ch_pipe_valid[2]) begin
      ch_pre_i <= ch_a_i + ch_b_i;
      ch_pre_q <= ch_a_q + ch_b_q;
      ch_coef_reg <= $signed(ch_coef);
      ch_pipe_first[3] <= ch_pipe_first[2];
      ch_pipe_last[3] <= ch_pipe_last[2];
    end
    if (ch_pipe_valid[3]) begin
      ch_prod_i <= ch_pre_i * ch_coef_reg;
      ch_prod_q <= ch_pre_q * ch_coef_reg;
      ch_pipe_first[4] <= ch_pipe_first[3];
      ch_pipe_last[4] <= ch_pipe_last[3];
    end

    if (au_pipe_valid[1]) begin
      au_mask_a[2] <= au_mask_a[1];
      au_mask_b[2] <= au_mask_b[1];
      au_pipe_first[2] <= au_pipe_first[1];
      au_pipe_last[2] <= au_pipe_last[1];
    end
    if (au_pipe_valid[2]) begin
      au_pre <= au_a + au_b;
      au_coef_reg <= $signed(au_coef);
      au_pipe_first[3] <= au_pipe_first[2];
      au_pipe_last[3] <= au_pipe_last[2];
    end
    if (au_pipe_valid[3]) begin
      au_prod <= au_pre * au_coef_reg;
      au_pipe_first[4] <= au_pipe_first[3];
      au_pipe_last[4] <= au_pipe_last[3];
    end

    if (p_state == P_SQUARE) begin
      p_square_i <= p_i * p_i;
      p_square_q <= p_q * p_q;
    end
    if (p_state == P_DEEMPH) begin
      deemph_product <= $signed({1'b0, head_alpha}) * deemph_diff;
    end
  end

  always @(posedge rm_clk) begin
    if (!rm_resetn) begin
      running <= 1'b0;
      start_armed <= 1'b1;
      error_valid <= 1'b0;
      error_code <= ERROR_INVALID_CONFIG;
      selftest_active <= 1'b0;
      selftest_done <= 1'b0;
      selftest_pass <= 1'b0;
      selftest_signature <= 32'd0;
      group_last <= 7'd63;
      period_last <= 11'd639;
      frame_samples <= DEFAULT_FRAME_SAMPLES[11:0];
      shift <= 6'd22;
      samples_per_frame <= 32'd0;
      channel_power <= 16'd0;
      freq_total_latched <= 64'd0;
      measurements <= 32'd0;
      swing_peak <= SWING_EMPTY;
      n1_valid <= 1'b0;
      n2_valid <= 1'b0;
      n3_valid <= 1'b0;
      n4_valid <= 1'b0;
      n5_valid <= 1'b0;
      n6_valid <= 1'b0;
      n7_valid <= 1'b0;
      int_valid <= 5'd0;
      comb_valid <= 7'd0;
      cic_valid <= 1'b0;
      ch_busy <= 1'b0;
      ch_pipe_valid <= 4'd0;
      ch_done <= 1'b0;
      ch_out_valid <= 1'b0;
      p_state <= P_IDLE;
      a_state <= A_IDLE;
      au_pipe_valid <= 4'd0;
      au_word_valid <= 1'b0;
      frame_we <= 1'b0;
      sending <= 1'b0;
      buffer_ready <= 2'b00;
      emit_state <= EMIT_HEADER0;
      m_axis_tdata <= 64'd0;
      m_axis_tvalid <= 1'b0;
      m_axis_tlast <= 1'b0;
      frame_dropped <= 1'b0;
      discontinuity_pending <= 1'b0;
      dropped_pending <= 1'b0;
      config_wptr <= 2'd0;
      config_rptr <= 2'd0;
      index_wptr <= 2'd0;
      index_rptr <= 2'd0;
    end else begin
      error_valid <= 1'b0;
      selftest_done <= 1'b0;
      frame_dropped <= 1'b0;
      frame_we <= 1'b0;
      au_word_valid <= 1'b0;
      ch_out_valid <= 1'b0;
      ch_done <= 1'b0;

      // start: a self-test, or RUN with a valid configuration; both reset the whole datapath
      if (idle && selftest_start) begin
        selftest_active <= 1'b1;
        selftest_tick <= 2'd0;
        selftest_beats_left <= SELFTEST_BEATS;
        selftest_lfsr <= SELFTEST_LFSR_SEED;
        selftest_signature <= SELFTEST_SEED;
        selftest_words <= 9'd0;
        group_last <= SELFTEST_DECIMATION[6:0] - 7'd1;
        period_last <= {SELFTEST_DECIMATION[6:0], 3'd0} + {2'd0, SELFTEST_DECIMATION[6:0], 1'b0} - 11'd1;
        shift <= 6'd22;
        step <= SELFTEST_TUNE_STEP;
      end else if (idle && run && start_armed && !selftest_active) begin
        start_armed <= 1'b0;
        if (config_valid) begin
          running <= 1'b1;
          group_last <= reg_decimation[6:0] - 7'd1;
          period_last <= {reg_decimation[7:0], 3'd0} + {2'd0, reg_decimation[7:0], 1'b0} - 11'd1;
          frame_samples <= reg_frame_samples[11:0];
          shift <= cic_shift_lookup;
          samples_per_frame <= reg_decimation * reg_frame_samples * 32'd10;
          step <= reg_tune_step;
        end else begin
          error_valid <= 1'b1;
          error_code <= ERROR_INVALID_CONFIG;
        end
      end
      if (overflow) begin
        error_valid <= 1'b1;
        error_code <= ERROR_OVERFLOW;
      end
      if (!run) begin
        start_armed <= 1'b1;
        running <= 1'b0;
      end

      if (idle && ((selftest_start) || (run && start_armed && !selftest_active && config_valid))) begin
        phase <= 32'd0;
        pending_valid <= 1'b0;
        hold <= 1'b0;
        hold_left <= 8'd0;
        settle_left <= SETTLE_SAMPLES;
        group_count <= 7'd0;
        period_count <= 11'd0;
        discontinuity_pending <= 1'b0;
        dropped_pending <= 1'b0;
        config_wptr <= 2'd0;
        config_rptr <= 2'd0;
        index_wptr <= 2'd0;
        index_rptr <= 2'd0;
        for (n = 1; n <= 5; n = n + 1) begin
          int_i[n] <= 51'sd0;
          int_q[n] <= 51'sd0;
          comb_prev_i[n] <= 51'sd0;
          comb_prev_q[n] <= 51'sd0;
        end
        ch_wptr <= 6'd0;
        ch_fill <= 7'd0;
        ch_odd <= 1'b0;
        first_angle <= 1'b1;
        prev_angle <= 16'd0;
        freq_total <= 64'd0;
        window_low <= 16'sh7FFF;
        window_high <= -16'sh8000;
        squelch_sum <= 57'd0;
        readout_sum <= 62'd0;
        squelch_count <= 8'd0;
        readout_count <= 13'd0;
        squelch_closed <= 1'b1;
        audio_phase <= 3'd0;
        ring_wptr <= 5'd0;
        ring_count <= 6'd0;
        deemph <= 24'sd0;
        channel_power <= 16'd0;
        freq_total_latched <= 64'd0;
        measurements <= 32'd0;
        swing_peak <= SWING_EMPTY;
        au_wptr <= 8'd0;
        au_fill <= 9'd0;
        dcr_input <= 25'sd0;
        dcr_state <= 42'sd0;
        fill_buffer <= 1'b0;
        fill_count <= 11'd0;
        buffer_ready <= 2'b00;
        buffer_clipped <= 2'b00;
        frame_sequence <= 32'd0;
      end

      // input stage
      if (selftest_active) begin
        selftest_tick <= (selftest_tick == 2'd2) ? 2'd0 : selftest_tick + 2'd1;
        if (selftest_beat) begin
          selftest_beats_left <= selftest_beats_left - 18'd1;
          selftest_lfsr <= (selftest_lfsr >> 1) ^ (selftest_lfsr[0] ? SELFTEST_LFSR_TAPS : 32'd0);
        end
      end
      if (in_valid) begin
        phase <= phase + phase_step;
        group_count <= (group_count == group_last) ? 7'd0 : group_count + 7'd1;
        period_count <= (period_count == period_last) ? 11'd0 : period_count + 11'd1;
        if (!selftest_active && s_axis_tuser[48]) begin
          discontinuity_pending <= 1'b1;
        end
        if (boundary) begin
          step <= b_step;
          pending_step <= b_pending_step;
          pending_valid <= b_pending_valid;
          hold <= b_hold;
          if (b_hold_left != 8'd0) begin
            hold_left <= b_hold_left - 8'd1;
            settle_left <= b_settle_left;
          end else begin
            hold_left <= 8'd0;
            settle_left <= (b_settle_left != 8'd0) ? b_settle_left - 8'd1 : 8'd0;
          end
          config_fifo[config_wptr] <= {b_mark,
                                       selftest_active ? DEFAULT_DEEMPH_ALPHA : reg_deemph_alpha,
                                       selftest_active ? 16'd0 : reg_squelch_threshold,
                                       selftest_active ? DEFAULT_SQUELCH_HYSTERESIS : reg_squelch_hysteresis};
          config_wptr <= config_wptr + 2'd1;
        end
        if (period_count == period_last) begin
          index_fifo[index_wptr] <= selftest_active ? 48'd0 : s_axis_tuser[47:0];
          index_wptr <= index_wptr + 2'd1;
        end
      end

      // oscillator, mixer and integrators
      n1_valid <= in_valid;
      n2_valid <= n1_valid;
      n3_valid <= n2_valid;
      n4_valid <= n3_valid;
      n5_valid <= n4_valid;
      n6_valid <= n5_valid;
      n7_valid <= n6_valid;
      int_valid <= {int_valid[4:1], n7_valid};
      if (n7_valid) begin
        int_i[1] <= int_i[1] + {{35{n7_i[15]}}, n7_i};
        int_q[1] <= int_q[1] + {{35{n7_q[15]}}, n7_q};
      end
      for (n = 2; n <= 5; n = n + 1) begin
        if (int_valid[n - 1]) begin
          int_i[n] <= int_i[n] + int_i[n - 1];
          int_q[n] <= int_q[n] + int_q[n - 1];
        end
      end

      // combs, one per cycle behind the decimated sample
      comb_valid <= {comb_valid[5:0], int_valid[5] && int_group_end[5]};
      for (n = 1; n <= 5; n = n + 1) begin
        if (comb_valid[n - 1]) begin
          comb_i[n] <= comb_i[n - 1] - comb_prev_i[n];
          comb_q[n] <= comb_q[n - 1] - comb_prev_q[n];
          comb_prev_i[n] <= comb_i[n - 1];
          comb_prev_q[n] <= comb_q[n - 1];
        end
      end
      cic_valid <= comb_valid[6];

      // channel filter
      if (cic_valid) begin
        ch_wptr <= ch_wptr + 6'd1;
        ch_fill <= (ch_fill == 7'd64) ? 7'd64 : ch_fill + 7'd1;
        ch_odd <= !ch_odd;
        if (ch_odd) begin
          ch_busy <= 1'b1;
          ch_newest <= ch_wptr;
          // the samples a job may use are fixed at its start: the next one can arrive while it runs
          ch_job_fill <= (ch_fill == 7'd64) ? 7'd64 : ch_fill + 7'd1;
          ch_k <= 6'd0;
        end
      end
      ch_pipe_valid <= {ch_pipe_valid[3:1], 1'b0};
      ch_pipe_first[1] <= 1'b0;
      ch_pipe_last[1] <= 1'b0;
      if (ch_busy) begin
        ch_raddr_a <= ch_newest - 6'd31 - ch_k;
        ch_raddr_b <= ch_newest - 6'd31 + ch_k;
        ch_coef_addr <= ch_k[4:0];
        ch_mask_a[1] <= ({1'b0, ch_age_a} >= ch_job_fill);
        ch_mask_b[1] <= (ch_k == 6'd0) || ({1'b0, ch_age_b} >= ch_job_fill);
        ch_pipe_valid[1] <= 1'b1;
        ch_pipe_first[1] <= (ch_k == 6'd0);
        ch_pipe_last[1] <= (ch_k == 6'd31);
        ch_k <= ch_k + 6'd1;
        if (ch_k == 6'd31) begin
          ch_busy <= 1'b0;
        end
      end
      if (ch_pipe_valid[4]) begin
        ch_acc_i <= (ch_pipe_first[4] ? 48'sd0 : ch_acc_i) + {{5{ch_prod_i[42]}}, ch_prod_i};
        ch_acc_q <= (ch_pipe_first[4] ? 48'sd0 : ch_acc_q) + {{5{ch_prod_q[42]}}, ch_prod_q};
        if (ch_pipe_last[4]) begin
          ch_done <= 1'b1;
        end
      end
      if (ch_done) begin
        ch_out_valid <= 1'b1;
        ch_out_i <= (ch_scaled_i > 31'sd8388607) ? 24'sh7FFFFF :
                    (ch_scaled_i < -31'sd8388608) ? -24'sh800000 : ch_scaled_i[23:0];
        ch_out_q <= (ch_scaled_q > 31'sd8388607) ? 24'sh7FFFFF :
                    (ch_scaled_q < -31'sd8388608) ? -24'sh800000 : ch_scaled_q[23:0];
      end

      // one 240 kHz sample
      case (p_state)
        P_IDLE: begin
          if (ch_out_valid) begin
            p_i <= ch_out_i;
            p_q <= ch_out_q;
            p_state <= P_SQUARE;
          end
        end
        P_SQUARE: p_state <= P_POWER;
        P_POWER: begin
          p_power <= {1'b0, p_square_i} + {1'b0, p_square_q};
          if (p_i < 0) begin
            if (p_q >= 0) begin
              cordic_x <= {{2{p_q[23]}}, p_q, 6'd0};
              cordic_y <= -{{2{p_i[23]}}, p_i, 6'd0};
              cordic_z <= 22'h100000;
            end else begin
              cordic_x <= -{{2{p_q[23]}}, p_q, 6'd0};
              cordic_y <= {{2{p_i[23]}}, p_i, 6'd0};
              cordic_z <= 22'h300000;
            end
          end else begin
            cordic_x <= {{2{p_i[23]}}, p_i, 6'd0};
            cordic_y <= {{2{p_q[23]}}, p_q, 6'd0};
            cordic_z <= 22'd0;
          end
          cordic_k <= 4'd0;
          p_state <= P_CORDIC;
        end
        P_CORDIC: begin
          if (cordic_y >= 0) begin
            cordic_x <= cordic_x + cordic_y_shift;
            cordic_y <= cordic_y - cordic_x_shift;
            cordic_z <= cordic_z + atan_value;
          end else begin
            cordic_x <= cordic_x - cordic_y_shift;
            cordic_y <= cordic_y + cordic_x_shift;
            cordic_z <= cordic_z - atan_value;
          end
          cordic_k <= cordic_k + 4'd1;
          if (cordic_k == 4'd15) begin
            p_state <= P_ANGLE;
          end
        end
        P_ANGLE: begin
          disc <= first_angle ? 16'sd0 : angle_difference;
          prev_angle <= angle;
          first_angle <= 1'b0;
          p_state <= P_STATS;
        end
        P_STATS: begin
          freq_total <= freq_total + {{48{disc[15]}}, disc};
          if (!head_mark) begin
            if (disc < window_low) begin
              window_low <= disc;
            end
            if (disc > window_high) begin
              window_high <= disc;
            end
          end
          squelch_sum <= squelch_sum + power_wide;
          readout_sum <= readout_total;
          squelch_count <= squelch_count + 8'd1;
          readout_count <= readout_count + 13'd1;
          // a readout window is 32 squelch windows, so it always ends with one
          if (squelch_count == 8'd255) begin
            log_value <= {5'd0, squelch_total};
            log_window <= SQUELCH_WINDOW_LOG2;
            log_state <= L_FIND;
            p_after_log <= P_SQUELCH;
            p_state <= P_LOG;
          end else begin
            p_state <= P_DEEMPH;
          end
        end
        P_LOG: begin
          case (log_state)
            L_FIND: begin
              log_exponent <= leading_one(log_value);
              log_zero <= (log_value == 62'd0);
              log_state <= L_NORMALIZE;
            end
            L_NORMALIZE: begin
              log_addr <= log_normalized[60:51];
              log_state <= L_READ;
            end
            L_READ: log_state <= L_SUM;
            default: begin
              log_result <= (log_zero || log_sum < 0) ? 16'd0 : log_sum[15:0];
              p_state <= p_after_log;
            end
          endcase
        end
        P_SQUELCH: begin
          if ((head_threshold == 16'd0) || (log_result >= head_threshold)) begin
            squelch_closed <= 1'b0;
          end else if ($signed({2'b00, log_result}) < squelch_close_level) begin
            squelch_closed <= 1'b1;
          end
          squelch_sum <= 57'd0;
          if (readout_count == 13'd0) begin
            log_value <= readout_sum;
            log_window <= READOUT_WINDOW_LOG2;
            log_state <= L_FIND;
            p_after_log <= P_READOUT;
            p_state <= P_LOG;
          end else begin
            p_state <= P_DEEMPH;
          end
        end
        P_READOUT: begin
          channel_power <= log_result;
          freq_total_latched <= freq_total;
          measurements <= measurements + 32'd1;
          ring_low[ring_wptr] <= window_low;
          ring_high[ring_wptr] <= window_high;
          ring_wptr <= ring_wptr + 5'd1;
          ring_count <= (ring_count == 6'd32) ? 6'd32 : ring_count + 6'd1;
          readout_sum <= 62'd0;
          window_low <= 16'sh7FFF;
          window_high <= -16'sh8000;
          scan_low <= window_low;
          scan_high <= window_high;
          ring_index <= 6'd0;
          p_state <= P_RING;
        end
        P_RING: begin
          if (ring_index == ring_count) begin
            swing_peak <= {scan_low, scan_high};
            p_state <= P_DEEMPH;
          end else begin
            if (ring_low[ring_index[4:0]] < scan_low) begin
              scan_low <= ring_low[ring_index[4:0]];
            end
            if (ring_high[ring_index[4:0]] > scan_high) begin
              scan_high <= ring_high[ring_index[4:0]];
            end
            ring_index <= ring_index + 6'd1;
          end
        end
        P_DEEMPH: p_state <= P_STORE;
        P_STORE: begin
          if (head_alpha == 16'd0) begin
            deemph <= deemph_target[23:0];
          end else begin
            deemph <= deemph + deemph_step[23:0];
          end
          p_state <= P_WRITE;
        end
        P_WRITE: begin
          au_wptr <= au_wptr + 8'd1;
          au_fill <= (au_fill == 9'd256) ? 9'd256 : au_fill + 9'd1;
          audio_phase <= (audio_phase == 3'd4) ? 3'd0 : audio_phase + 3'd1;
          if (audio_phase == 3'd4) begin
            a_state <= A_MAC;
            au_newest <= au_wptr;
            au_job_fill <= (au_fill == 9'd256) ? 9'd256 : au_fill + 9'd1;
            au_k <= 8'd0;
            au_mark <= head_mark;
            au_squelched <= squelch_closed && (head_threshold != 16'd0);
            config_rptr <= config_rptr + 2'd1;
          end
          p_state <= P_IDLE;
        end
        default: p_state <= P_IDLE;
      endcase

      // audio filter and DC removal
      au_pipe_valid <= {au_pipe_valid[3:1], 1'b0};
      au_pipe_first[1] <= 1'b0;
      au_pipe_last[1] <= 1'b0;
      // A_IDLE must do nothing: a launch from the 240 kHz sample above sets a_state in this same cycle
      case (a_state)
        A_IDLE: ;
        A_MAC: begin
          au_raddr_a <= au_newest - 8'd127 - au_k;
          au_raddr_b <= au_newest - 8'd127 + au_k;
          au_coef_addr <= au_k[6:0];
          au_mask_a[1] <= ({1'b0, au_age_a} >= au_job_fill);
          au_mask_b[1] <= (au_k == 8'd0) || ({1'b0, au_age_b} >= au_job_fill);
          au_pipe_valid[1] <= 1'b1;
          au_pipe_first[1] <= (au_k == 8'd0);
          au_pipe_last[1] <= (au_k == 8'd127);
          au_k <= au_k + 8'd1;
          if (au_k == 8'd127) begin
            a_state <= A_DRAIN;
          end
        end
        A_DRAIN: begin
          if (au_pipe_valid[4] && au_pipe_last[4]) begin
            a_state <= A_DCR;
          end
        end
        A_DCR: begin
          au_filtered <= au_scaled;
          a_state <= A_OUT;
        end
        A_OUT: begin
          dcr_state <= dcr_next;
          dcr_input <= au_filtered;
          au_word_valid <= 1'b1;
          au_word <= {dcr_high ? 24'h7FFFFF : dcr_low ? 24'h800000 : dcr_rounded[23:0], 6'd0, au_mark,
                      au_squelched};
          au_word_clipped <= dcr_high || dcr_low;
          a_state <= A_IDLE;
        end
        default: a_state <= A_IDLE;
      endcase
      if (au_pipe_valid[4]) begin
        au_acc <= (au_pipe_first[4] ? 48'sd0 : au_acc) + {{5{au_prod[42]}}, au_prod};
      end

      // frames, or the self-test's signature
      if (au_word_valid) begin
        index_rptr <= index_rptr + 2'd1;
        if (selftest_active) begin
          selftest_words <= selftest_words + 9'd1;
          if (selftest_words[0]) begin
            selftest_signature <= selftest_next;
          end else begin
            selftest_even <= au_word;
          end
          if (selftest_words == SELFTEST_WORDS - 9'd1) begin
            selftest_active <= 1'b0;
            selftest_done <= 1'b1;
            selftest_pass <= (selftest_next == SELFTEST_EXPECTED);
          end
        end else begin
          if (fill_count == 11'd0) begin
            if (fill_buffer) begin
              buffer_index1 <= index_fifo[index_rptr];
            end else begin
              buffer_index0 <= index_fifo[index_rptr];
            end
            buffer_clipped[fill_buffer] <= au_word_clipped;
          end else if (au_word_clipped) begin
            buffer_clipped[fill_buffer] <= 1'b1;
          end
          if (fill_count[0]) begin
            frame_we <= 1'b1;
            frame_waddr <= {fill_buffer, fill_count[10:1]};
            frame_wdata <= {au_word, even_word};
          end else begin
            even_word <= au_word;
          end
          if (fill_last) begin
            fill_count <= 11'd0;
            // a frame that finished while the one before still waits on the output is skipped
            if (!buffer_ready[!fill_buffer] && !(sending && (send_buffer == !fill_buffer))) begin
              buffer_ready[fill_buffer] <= 1'b1;
              fill_buffer <= !fill_buffer;
            end else begin
              frame_dropped <= 1'b1;
              dropped_pending <= 1'b1;
            end
          end else begin
            fill_count <= fill_count + 11'd1;
          end
        end
      end

      // output
      if (!m_axis_tvalid || m_axis_tready) begin
        m_axis_tvalid <= 1'b0;
        m_axis_tlast <= 1'b0;
      end
      if (!sending) begin
        if (running && (buffer_ready != 2'b00)) begin
          sending <= 1'b1;
          send_buffer <= buffer_ready[1];
          header_discontinuity <= discontinuity_pending;
          header_dropped <= dropped_pending;
          header_clipped <= buffer_clipped[buffer_ready[1]];
          discontinuity_pending <= 1'b0;
          dropped_pending <= 1'b0;
          emit_state <= EMIT_HEADER0;
          emit_index <= 10'd0;
        end
      end else if (!m_axis_tvalid || m_axis_tready) begin
        case (emit_state)
          EMIT_HEADER0: begin
            m_axis_tdata <= {2'd0, PAYLOAD_CHANNELS, 1'b0, header_clipped, header_dropped, header_discontinuity,
                             HEADER_BYTES, ABI_MINOR, ABI_MAJOR, MAGIC};
            m_axis_tvalid <= 1'b1;
            emit_state <= EMIT_HEADER1;
          end
          EMIT_HEADER1: begin
            m_axis_tdata <= {frame_sequence, PAYLOAD_FORMAT_AUDIO_S32, MODULE_ID};
            m_axis_tvalid <= 1'b1;
            emit_state <= EMIT_HEADER2;
          end
          EMIT_HEADER2: begin
            m_axis_tdata <= {16'd0, send_buffer ? buffer_index1 : buffer_index0};
            m_axis_tvalid <= 1'b1;
            frame_raddr <= {send_buffer, 10'd0};
            emit_state <= EMIT_HEADER3;
          end
          EMIT_HEADER3: begin
            m_axis_tdata <= {samples_per_frame, 18'd0, frame_samples, 2'b00};
            m_axis_tvalid <= 1'b1;
            emit_state <= EMIT_LOAD;
          end
          EMIT_LOAD: begin
            m_axis_tdata <= frame_rdata;
            m_axis_tvalid <= 1'b1;
            if (emit_last) begin
              m_axis_tlast <= 1'b1;
              frame_sequence <= frame_sequence + 32'd1;
              buffer_ready[send_buffer] <= 1'b0;
              sending <= 1'b0;
            end else begin
              emit_index <= emit_index + 10'd1;
              frame_raddr <= {send_buffer, emit_index + 10'd1};
              emit_state <= EMIT_READ;
            end
          end
          // the frame RAM needs one cycle to show the word at the new address
          default: emit_state <= EMIT_LOAD;
        endcase
      end

      // quiesce: a frame on the output is completed, everything earlier is abandoned
      if (!dp_active) begin
        n1_valid <= 1'b0;
        n2_valid <= 1'b0;
        n3_valid <= 1'b0;
        n4_valid <= 1'b0;
        n5_valid <= 1'b0;
        n6_valid <= 1'b0;
        n7_valid <= 1'b0;
        int_valid <= 5'd0;
        comb_valid <= 7'd0;
        cic_valid <= 1'b0;
        ch_busy <= 1'b0;
        ch_pipe_valid <= 4'd0;
        ch_done <= 1'b0;
        ch_out_valid <= 1'b0;
        p_state <= P_IDLE;
        a_state <= A_IDLE;
        au_pipe_valid <= 4'd0;
        au_word_valid <= 1'b0;
        if (!sending) begin
          buffer_ready <= 2'b00;
        end
      end
    end
  end

endmodule
