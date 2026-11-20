/*
 * Common control block shared by every reconfigurable module (RM ABI 1.x)
 * AXI4-Lite slave for the 64 KiB RM window: owns the common registers at
 * 0x000 to 0x0FF and hands 0x100 to 0xFFF to the module's extension
 */

`timescale 1ns/100ps

module rm_ctrl #(
  parameter [15:0] MODULE_ID = 16'h0000,
  parameter [23:0] MODULE_VERSION = 24'h000000,
  parameter [31:0] BUILD_ID = 32'h00000000,
  parameter [31:0] CAPABILITIES = 32'h00000000,
  parameter [ 7:0] ABI_MINOR = 8'd0
) (
  input             clk,
  input             resetn,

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

  output reg        irq,

  output            run,
  output reg        selftest_start,
  input             idle,
  input             selftest_done,
  input             selftest_pass,
  input      [31:0] selftest_signature,
  input      [31:0] frame_bytes,
  input             error_valid,
  input      [15:0] error_code,
  input             input_beat,
  input             frame_out,
  input             frame_dropped,
  input             frame_saturated,
  input      [15:0] irq_module,

  output     [11:0] ext_waddr,
  output     [31:0] ext_wdata,
  output            ext_wen,
  output     [11:0] ext_raddr,
  input      [31:0] ext_rdata
);

  localparam [31:0] MAGIC = 32'h594B5350;
  localparam [31:0] ABI_VERSION = {16'h0000, 8'd1, ABI_MINOR};

  localparam [5:0] REG_MAGIC = 6'h00;
  localparam [5:0] REG_ABI_VERSION = 6'h01;
  localparam [5:0] REG_MODULE_ID = 6'h02;
  localparam [5:0] REG_MODULE_VERSION = 6'h03;
  localparam [5:0] REG_BUILD_ID = 6'h04;
  localparam [5:0] REG_CAPABILITIES = 6'h05;
  localparam [5:0] REG_SCRATCH = 6'h07;
  localparam [5:0] REG_CONTROL = 6'h08;
  localparam [5:0] REG_STATUS = 6'h09;
  localparam [5:0] REG_FRAME_BYTES = 6'h0A;
  localparam [5:0] REG_ERROR_CODE = 6'h0B;
  localparam [5:0] REG_SELFTEST_SIGNATURE = 6'h0C;
  localparam [5:0] REG_INPUT_BEATS_LO = 6'h10;
  localparam [5:0] REG_INPUT_BEATS_HI = 6'h11;
  localparam [5:0] REG_FRAMES_OUT_LO = 6'h12;
  localparam [5:0] REG_FRAMES_OUT_HI = 6'h13;
  localparam [5:0] REG_FRAMES_DROPPED_LO = 6'h14;
  localparam [5:0] REG_FRAMES_DROPPED_HI = 6'h15;
  localparam [5:0] REG_SATURATED_FRAMES_LO = 6'h16;
  localparam [5:0] REG_SATURATED_FRAMES_HI = 6'h17;
  localparam [5:0] REG_IRQ_STATUS = 6'h20;
  localparam [5:0] REG_IRQ_ENABLE = 6'h21;

  // bits 15:4 of the interrupt registers are reserved
  localparam [31:0] IRQ_MASK = 32'hFFFF000F;

  wire        wr_en;
  wire [15:0] wr_addr;
  wire [31:0] wr_data;
  wire        rd_en;
  wire [15:0] rd_addr;
  reg  [31:0] read_mux;

  reg  [31:0] scratch;
  reg         run_request;
  reg         selftest_busy;
  reg         selftest_passed;
  reg         selftest_failed;
  reg  [31:0] signature;
  reg  [15:0] first_error;
  reg         idle_d;
  reg  [63:0] input_beats;
  reg  [63:0] frames_out;
  reg  [63:0] frames_dropped;
  reg  [63:0] saturated_frames;
  reg  [31:0] irq_status;
  reg  [31:0] irq_enable;

  wire        unused = &{1'b0, wr_addr[1:0], rd_addr[1:0]};

  wire        wr_common = wr_en && (wr_addr[15:8] == 8'h00);
  wire        wr_control = wr_common && (wr_addr[7:2] == REG_CONTROL);
  wire        wr_irq_status = wr_common && (wr_addr[7:2] == REG_IRQ_STATUS);
  wire        error_latch = error_valid && (error_code != 16'h0000) && (first_error == 16'h0000);

  wire [31:0] status = {27'd0, first_error != 16'h0000, selftest_failed, selftest_passed,
                        selftest_busy, idle};
  wire [31:0] irq_set = {irq_module, 12'd0, frame_dropped, error_latch, selftest_done,
                         idle && !idle_d};
  wire [31:0] irq_clear = wr_irq_status ? wr_data : 32'd0;

  // a self-test holds off RUN, so the two never drive the module together
  assign run = run_request && !selftest_busy;

  // the extension sees the full 12-bit offset: an RM that drops upper bits aliases
  assign ext_wen = wr_en && (wr_addr[15:12] == 4'h0) && (wr_addr[11:8] != 4'h0);
  assign ext_waddr = wr_addr[11:0];
  assign ext_wdata = wr_data;
  assign ext_raddr = rd_addr[11:0];

  always @(*) begin
    read_mux = 32'd0;
    if (rd_addr[15:12] != 4'h0) begin
      read_mux = 32'd0;
    end else if (rd_addr[11:8] != 4'h0) begin
      read_mux = ext_rdata;
    end else begin
      case (rd_addr[7:2])
        REG_MAGIC: read_mux = MAGIC;
        REG_ABI_VERSION: read_mux = ABI_VERSION;
        REG_MODULE_ID: read_mux = {16'd0, MODULE_ID};
        REG_MODULE_VERSION: read_mux = {8'd0, MODULE_VERSION};
        REG_BUILD_ID: read_mux = BUILD_ID;
        REG_CAPABILITIES: read_mux = CAPABILITIES;
        REG_SCRATCH: read_mux = scratch;
        REG_CONTROL: read_mux = {31'd0, run_request};
        REG_STATUS: read_mux = status;
        REG_FRAME_BYTES: read_mux = frame_bytes;
        REG_ERROR_CODE: read_mux = {16'd0, first_error};
        REG_SELFTEST_SIGNATURE: read_mux = signature;
        REG_INPUT_BEATS_LO: read_mux = input_beats[31:0];
        REG_INPUT_BEATS_HI: read_mux = input_beats[63:32];
        REG_FRAMES_OUT_LO: read_mux = frames_out[31:0];
        REG_FRAMES_OUT_HI: read_mux = frames_out[63:32];
        REG_FRAMES_DROPPED_LO: read_mux = frames_dropped[31:0];
        REG_FRAMES_DROPPED_HI: read_mux = frames_dropped[63:32];
        REG_SATURATED_FRAMES_LO: read_mux = saturated_frames[31:0];
        REG_SATURATED_FRAMES_HI: read_mux = saturated_frames[63:32];
        REG_IRQ_STATUS: read_mux = irq_status;
        REG_IRQ_ENABLE: read_mux = irq_enable;
        default: read_mux = 32'd0;
      endcase
    end
  end

  axil_slave_if #(
    .ADDR_WIDTH (16)
  ) i_axil (
    .clk (clk),
    .resetn (resetn),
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
    .wr_req (wr_en),
    .wr_addr (wr_addr),
    .wr_data (wr_data),
    .wr_done (wr_en),
    .rd_req (rd_en),
    .rd_addr (rd_addr),
    .rd_data (read_mux),
    .rd_done (rd_en));

  always @(posedge clk) begin
    if (!resetn) begin
      scratch <= 32'd0;
      run_request <= 1'b0;
      selftest_start <= 1'b0;
      selftest_busy <= 1'b0;
      selftest_passed <= 1'b0;
      selftest_failed <= 1'b0;
      signature <= 32'd0;
      first_error <= 16'h0000;
      idle_d <= 1'b1;
      input_beats <= 64'd0;
      frames_out <= 64'd0;
      frames_dropped <= 64'd0;
      saturated_frames <= 64'd0;
      irq_status <= 32'd0;
      irq_enable <= 32'd0;
      irq <= 1'b0;
    end else begin
      selftest_start <= 1'b0;
      idle_d <= idle;

      if (wr_common) begin
        case (wr_addr[7:2])
          REG_SCRATCH: scratch <= wr_data;
          REG_IRQ_ENABLE: irq_enable <= wr_data & IRQ_MASK;
          default: ;
        endcase
      end

      if (wr_control) begin
        run_request <= wr_data[0];
        if (wr_data[1] && idle && !selftest_busy && !run_request) begin
          selftest_start <= 1'b1;
          selftest_busy <= 1'b1;
          selftest_passed <= 1'b0;
          selftest_failed <= 1'b0;
        end
      end

      if (selftest_done) begin
        selftest_busy <= 1'b0;
        selftest_passed <= selftest_pass;
        selftest_failed <= !selftest_pass;
        signature <= selftest_signature;
      end

      if (error_latch) begin
        first_error <= error_code;
      end

      if (input_beat) begin
        input_beats <= input_beats + 64'd1;
      end
      if (frame_out) begin
        frames_out <= frames_out + 64'd1;
      end
      if (frame_dropped) begin
        frames_dropped <= frames_dropped + 64'd1;
      end
      if (frame_saturated) begin
        saturated_frames <= saturated_frames + 64'd1;
      end

      // set wins over clear: a cause arriving with the clearing write is kept
      irq_status <= ((irq_status & ~irq_clear) | irq_set) & IRQ_MASK;
      irq <= |(irq_status & irq_enable);
    end
  end

endmodule
