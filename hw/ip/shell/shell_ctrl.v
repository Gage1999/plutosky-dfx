/*
 * Static shell control block: registers for the stream gates, RM reset,
 * decoupling and shell counters, plus the kernel-facing bridge register
 * Owns the rule that keeps a module in reset and decoupled until the
 * service releases it
 */

`timescale 1ns/100ps

module shell_ctrl (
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

  input      [11:0] s_axil_bridge_awaddr,
  input             s_axil_bridge_awvalid,
  output            s_axil_bridge_awready,
  input      [31:0] s_axil_bridge_wdata,
  input      [ 3:0] s_axil_bridge_wstrb,
  input             s_axil_bridge_wvalid,
  output            s_axil_bridge_wready,
  output     [ 1:0] s_axil_bridge_bresp,
  output            s_axil_bridge_bvalid,
  input             s_axil_bridge_bready,
  input      [11:0] s_axil_bridge_araddr,
  input             s_axil_bridge_arvalid,
  output            s_axil_bridge_arready,
  output     [31:0] s_axil_bridge_rdata,
  output     [ 1:0] s_axil_bridge_rresp,
  output            s_axil_bridge_rvalid,
  input             s_axil_bridge_rready,

  output reg        irq,

  output reg        rm_resetn,
  output            decouple,
  input             decoupled,
  input             decoupled_write,
  input             decoupled_read,
  input             rm_timeout,

  output            ingress_open,
  output     [ 1:0] ingress_channel_enable,
  input             ingress_active,
  input             ingress_beat_delivered,
  input             ingress_beat_dropped,
  input             ingress_overflow,

  output            egress_open,
  output     [16:0] egress_frame_bytes,
  input             egress_active,
  input             egress_mid_frame,
  input             egress_fault,
  input             egress_bad_size,
  input             egress_clear_open,
  input             egress_frame_done,
  input             egress_framing_error
);

  localparam [31:0] MAGIC = 32'h4C485350;
  localparam [31:0] VERSION = 32'h00000100;
  localparam [31:0] RM_ABI = 32'h00000100;

  localparam [5:0] REG_MAGIC = 6'h00;
  localparam [5:0] REG_VERSION = 6'h01;
  localparam [5:0] REG_RM_ABI = 6'h02;
  localparam [5:0] REG_SCRATCH = 6'h03;
  localparam [5:0] REG_CONTROL = 6'h04;
  localparam [5:0] REG_STATUS = 6'h05;
  localparam [5:0] REG_EGRESS_FRAME_BYTES = 6'h06;
  localparam [5:0] REG_IRQ_STATUS = 6'h08;
  localparam [5:0] REG_IRQ_ENABLE = 6'h09;
  localparam [5:0] REG_INGRESS_BEATS_LO = 6'h10;
  localparam [5:0] REG_INGRESS_BEATS_HI = 6'h11;
  localparam [5:0] REG_INGRESS_DROPPED_LO = 6'h12;
  localparam [5:0] REG_INGRESS_DROPPED_HI = 6'h13;
  localparam [5:0] REG_EGRESS_FRAMES_LO = 6'h14;
  localparam [5:0] REG_EGRESS_FRAMES_HI = 6'h15;
  localparam [5:0] REG_DECOUPLED_ACCESSES = 6'h18;
  localparam [5:0] REG_EGRESS_FRAMING_ERRORS = 6'h19;
  localparam [5:0] REG_CDC_OVERFLOWS = 6'h1A;

  localparam [31:0] IRQ_MASK = 32'h0000001F;
  localparam [5:0] RESET_RELEASE_CYCLE = 6'd15;
  localparam [5:0] COUPLE_CYCLE = 6'd31;

  wire        wr_en;
  wire [15:0] wr_addr;
  wire [31:0] wr_data;
  wire        rd_en;
  wire [15:0] rd_addr;
  reg  [31:0] read_mux;
  wire        bridge_wr_en;
  wire [11:0] bridge_wr_addr;
  wire [31:0] bridge_wr_data;
  wire        bridge_rd_en;
  wire [11:0] bridge_rd_addr;

  reg  [31:0] scratch;
  reg         open_ingress;
  reg         open_egress;
  reg         rm_reset;
  reg  [ 1:0] channel_enable;
  reg  [16:0] frame_bytes;
  reg         bridge_decouple;
  reg         couple_allowed;
  reg  [ 5:0] release_count;
  reg         rm_timeout_d;
  reg  [31:0] irq_status;
  reg  [31:0] irq_enable;
  reg  [63:0] ingress_beats;
  reg  [63:0] ingress_dropped;
  reg  [63:0] egress_frames;
  reg  [31:0] decoupled_accesses;
  reg  [31:0] egress_framing_errors;
  reg  [31:0] cdc_overflows;

  wire        unused = &{1'b0, wr_addr[1:0], rd_addr[1:0], bridge_wr_addr[1:0],
                         bridge_rd_addr[1:0], bridge_wr_data[31:1]};

  wire        wr_common = wr_en && (wr_addr[15:8] == 8'h00);
  wire        wr_irq_status = wr_common && (wr_addr[7:2] == REG_IRQ_STATUS);
  wire        bridge_wr = bridge_wr_en && (bridge_wr_addr[11:2] == 10'd0);
  wire        hold_request = rm_reset || bridge_decouple;
  wire        decoupled_access = decoupled_write || decoupled_read;

  wire [31:0] control = {26'd0, channel_enable, 1'b0, rm_reset, open_egress, open_ingress};
  wire [31:0] status = {23'd0, rm_timeout, egress_bad_size, egress_mid_frame, egress_fault, !rm_resetn,
                        bridge_decouple, decouple || decoupled, egress_active, ingress_active};
  wire [31:0] irq_set = {27'd0, rm_timeout && !rm_timeout_d, ingress_overflow, decoupled_access, ingress_beat_dropped,
                         egress_framing_error};
  wire [31:0] irq_clear = wr_irq_status ? wr_data : 32'd0;

  // combinational on the request so the gates shut in the cycle it is made
  assign decouple = hold_request || !couple_allowed;
  assign ingress_open = open_ingress && !decouple;
  assign egress_open = open_egress && !decouple;
  assign ingress_channel_enable = channel_enable;
  assign egress_frame_bytes = frame_bytes;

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

  // register contract of the Xilinx PR decoupler, which the kernel bridge driver expects:
  // offset 0, bit 0 = 1 decouples, a nonzero read means decoupled
  axil_slave_if #(
    .ADDR_WIDTH (12)
  ) i_axil_bridge (
    .clk (clk),
    .resetn (resetn),
    .s_axil_awaddr (s_axil_bridge_awaddr),
    .s_axil_awvalid (s_axil_bridge_awvalid),
    .s_axil_awready (s_axil_bridge_awready),
    .s_axil_wdata (s_axil_bridge_wdata),
    .s_axil_wstrb (s_axil_bridge_wstrb),
    .s_axil_wvalid (s_axil_bridge_wvalid),
    .s_axil_wready (s_axil_bridge_wready),
    .s_axil_bresp (s_axil_bridge_bresp),
    .s_axil_bvalid (s_axil_bridge_bvalid),
    .s_axil_bready (s_axil_bridge_bready),
    .s_axil_araddr (s_axil_bridge_araddr),
    .s_axil_arvalid (s_axil_bridge_arvalid),
    .s_axil_arready (s_axil_bridge_arready),
    .s_axil_rdata (s_axil_bridge_rdata),
    .s_axil_rresp (s_axil_bridge_rresp),
    .s_axil_rvalid (s_axil_bridge_rvalid),
    .s_axil_rready (s_axil_bridge_rready),
    .wr_req (bridge_wr_en),
    .wr_addr (bridge_wr_addr),
    .wr_data (bridge_wr_data),
    .wr_done (bridge_wr_en),
    .rd_req (bridge_rd_en),
    .rd_addr (bridge_rd_addr),
    .rd_data ((bridge_rd_addr[11:2] == 10'd0) ? {31'd0, bridge_decouple} : 32'd0),
    .rd_done (bridge_rd_en));

  always @(*) begin
    read_mux = 32'd0;
    if (rd_addr[15:8] == 8'h00) begin
      case (rd_addr[7:2])
        REG_MAGIC: read_mux = MAGIC;
        REG_VERSION: read_mux = VERSION;
        REG_RM_ABI: read_mux = RM_ABI;
        REG_SCRATCH: read_mux = scratch;
        REG_CONTROL: read_mux = control;
        REG_STATUS: read_mux = status;
        REG_EGRESS_FRAME_BYTES: read_mux = {15'd0, frame_bytes};
        REG_IRQ_STATUS: read_mux = irq_status;
        REG_IRQ_ENABLE: read_mux = irq_enable;
        REG_INGRESS_BEATS_LO: read_mux = ingress_beats[31:0];
        REG_INGRESS_BEATS_HI: read_mux = ingress_beats[63:32];
        REG_INGRESS_DROPPED_LO: read_mux = ingress_dropped[31:0];
        REG_INGRESS_DROPPED_HI: read_mux = ingress_dropped[63:32];
        REG_EGRESS_FRAMES_LO: read_mux = egress_frames[31:0];
        REG_EGRESS_FRAMES_HI: read_mux = egress_frames[63:32];
        REG_DECOUPLED_ACCESSES: read_mux = decoupled_accesses;
        REG_EGRESS_FRAMING_ERRORS: read_mux = egress_framing_errors;
        REG_CDC_OVERFLOWS: read_mux = cdc_overflows;
        default: read_mux = 32'd0;
      endcase
    end
  end

  always @(posedge clk) begin
    if (!resetn) begin
      scratch <= 32'd0;
      open_ingress <= 1'b0;
      open_egress <= 1'b0;
      rm_reset <= 1'b1;
      channel_enable <= 2'b00;
      frame_bytes <= 17'd0;
      bridge_decouple <= 1'b0;
      couple_allowed <= 1'b0;
      release_count <= 6'd0;
      rm_resetn <= 1'b0;
      rm_timeout_d <= 1'b0;
      irq_status <= 32'd0;
      irq_enable <= 32'd0;
      irq <= 1'b0;
      ingress_beats <= 64'd0;
      ingress_dropped <= 64'd0;
      egress_frames <= 64'd0;
      decoupled_accesses <= 32'd0;
      egress_framing_errors <= 32'd0;
      cdc_overflows <= 32'd0;
    end else begin
      rm_timeout_d <= rm_timeout;

      if (wr_common) begin
        case (wr_addr[7:2])
          REG_SCRATCH: scratch <= wr_data;
          REG_CONTROL: begin
            open_ingress <= wr_data[0];
            open_egress <= wr_data[1];
            rm_reset <= wr_data[2] || bridge_decouple;
            channel_enable <= wr_data[5:4];
          end
          REG_EGRESS_FRAME_BYTES: frame_bytes <= wr_data[16:0];
          REG_IRQ_ENABLE: irq_enable <= wr_data & IRQ_MASK;
          default: ;
        endcase
      end

      if (egress_clear_open) begin
        open_egress <= 1'b0;
      end

      // after the CONTROL write so a kernel decouple in the same cycle wins:
      // it latches RM_RESET, which only the service can clear
      if (bridge_wr) begin
        bridge_decouple <= bridge_wr_data[0];
        if (bridge_wr_data[0]) begin
          rm_reset <= 1'b1;
        end
      end

      // after the CONTROL write: a gate opens only onto a coupled module
      if (decouple) begin
        open_ingress <= 1'b0;
        open_egress <= 1'b0;
      end

      // rm_resetn rises first and coupling follows, so the RM is out of reset
      // before an access can reach it
      if (hold_request) begin
        rm_resetn <= 1'b0;
        couple_allowed <= 1'b0;
        release_count <= 6'd0;
      end else if (!couple_allowed) begin
        release_count <= release_count + 6'd1;
        if (release_count == RESET_RELEASE_CYCLE) begin
          rm_resetn <= 1'b1;
        end
        if (release_count == COUPLE_CYCLE) begin
          couple_allowed <= 1'b1;
        end
      end

      if (ingress_beat_delivered) begin
        ingress_beats <= ingress_beats + 64'd1;
      end
      if (ingress_beat_dropped) begin
        ingress_dropped <= ingress_dropped + 64'd1;
      end
      if (egress_frame_done) begin
        egress_frames <= egress_frames + 64'd1;
      end
      if (decoupled_write || decoupled_read) begin
        decoupled_accesses <= decoupled_accesses + {30'd0, decoupled_write} + {30'd0, decoupled_read};
      end
      if (egress_framing_error) begin
        egress_framing_errors <= egress_framing_errors + 32'd1;
      end
      if (ingress_overflow) begin
        cdc_overflows <= cdc_overflows + 32'd1;
      end

      // set wins over clear: a cause arriving with the clearing write is kept
      irq_status <= ((irq_status & ~irq_clear) | irq_set) & IRQ_MASK;
      irq <= |(irq_status & irq_enable);
    end
  end

endmodule
