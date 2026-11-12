/*
 * Decoupler between the PS and the reconfigurable module's control port
 * Coupled: forwards each AXI4-Lite access to the RM and passes its interrupt
 * Decoupled: answers every access itself with OKAY and all-ones read data,
 * so an absent or reset RM can never stall the PS
 * An RM that leaves an access unanswered is timed out and stays decoupled
 * until the next decouple request, which accompanies its reset
 */

`timescale 1ns/100ps

module rm_decoupler #(
  parameter integer TIMEOUT_CYCLES = 256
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

  output     [15:0] m_axil_awaddr,
  output reg        m_axil_awvalid,
  input             m_axil_awready,
  output     [31:0] m_axil_wdata,
  output     [ 3:0] m_axil_wstrb,
  output reg        m_axil_wvalid,
  input             m_axil_wready,
  input      [ 1:0] m_axil_bresp,
  input             m_axil_bvalid,
  output            m_axil_bready,
  output     [15:0] m_axil_araddr,
  output reg        m_axil_arvalid,
  input             m_axil_arready,
  input      [31:0] m_axil_rdata,
  input      [ 1:0] m_axil_rresp,
  input             m_axil_rvalid,
  output            m_axil_rready,

  input             rm_irq,
  output reg        irq,

  input             decouple,
  output            decoupled,
  output reg        decoupled_write,
  output reg        decoupled_read,
  output reg        timed_out
);

  localparam [31:0] DECOUPLED_RDATA = 32'hFFFFFFFF;

  localparam integer TIMEOUT_LAST_CYCLE = TIMEOUT_CYCLES - 1;
  localparam [15:0] TIMEOUT_LAST = TIMEOUT_LAST_CYCLE[15:0];

  localparam [1:0] IDLE = 2'd0;
  localparam [1:0] SEND = 2'd1;
  localparam [1:0] RESPONSE = 2'd2;
  localparam [1:0] DONE = 2'd3;

  wire        wr_req;
  wire        rd_req;
  reg  [ 1:0] wr_state;
  reg  [ 1:0] rd_state;
  reg  [31:0] rd_data;
  reg         coupled;
  reg  [15:0] wr_wait;
  reg  [15:0] rd_wait;

  wire        wr_forwarding = (wr_state == SEND) || (wr_state == RESPONSE);
  wire        rd_forwarding = (rd_state == SEND) || (rd_state == RESPONSE);
  wire        wr_timeout = wr_forwarding && (wr_wait == TIMEOUT_LAST);
  wire        rd_timeout = rd_forwarding && (rd_wait == TIMEOUT_LAST);

  // the RM's response codes are dropped: the shell never returns an error
  wire        unused = &{1'b0, m_axil_bresp, m_axil_rresp};

  assign decoupled = !coupled;
  assign m_axil_wstrb = 4'hF;
  assign m_axil_bready = (wr_state == RESPONSE);
  assign m_axil_rready = (rd_state == RESPONSE);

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
    .wr_req (wr_req),
    .wr_addr (m_axil_awaddr),
    .wr_data (m_axil_wdata),
    .wr_done (wr_state == DONE),
    .rd_req (rd_req),
    .rd_addr (m_axil_araddr),
    .rd_data (rd_data),
    .rd_done (rd_state == DONE));

  always @(posedge clk) begin
    if (!resetn) begin
      coupled <= 1'b0;
      irq <= 1'b0;
      wr_state <= IDLE;
      rd_state <= IDLE;
      rd_data <= DECOUPLED_RDATA;
      m_axil_awvalid <= 1'b0;
      m_axil_wvalid <= 1'b0;
      m_axil_arvalid <= 1'b0;
      decoupled_write <= 1'b0;
      decoupled_read <= 1'b0;
      timed_out <= 1'b0;
      wr_wait <= 16'd0;
      rd_wait <= 16'd0;
    end else begin
      decoupled_write <= 1'b0;
      decoupled_read <= 1'b0;
      irq <= rm_irq && coupled && !decouple;
      wr_wait <= wr_forwarding ? wr_wait + 16'd1 : 16'd0;
      rd_wait <= rd_forwarding ? rd_wait + 16'd1 : 16'd0;

      // coupling waits for a gap between accesses: joining mid-access would
      // hand the RM half a transaction
      if (decouple) begin
        coupled <= 1'b0;
        timed_out <= 1'b0;
      end else if (!timed_out && wr_state == IDLE && rd_state == IDLE && !wr_req && !rd_req) begin
        coupled <= 1'b1;
      end

      case (wr_state)
        IDLE: begin
          if (wr_req) begin
            if (coupled && !decouple) begin
              m_axil_awvalid <= 1'b1;
              m_axil_wvalid <= 1'b1;
              wr_state <= SEND;
            end else begin
              decoupled_write <= 1'b1;
              wr_state <= DONE;
            end
          end
        end
        SEND: begin
          if (m_axil_awready) begin
            m_axil_awvalid <= 1'b0;
          end
          if (m_axil_wready) begin
            m_axil_wvalid <= 1'b0;
          end
          if ((!m_axil_awvalid || m_axil_awready) && (!m_axil_wvalid || m_axil_wready)) begin
            wr_state <= RESPONSE;
          end
        end
        RESPONSE: begin
          if (m_axil_bvalid) begin
            wr_state <= DONE;
          end
        end
        default: begin
          wr_state <= IDLE;
        end
      endcase

      case (rd_state)
        IDLE: begin
          if (rd_req) begin
            if (coupled && !decouple) begin
              m_axil_arvalid <= 1'b1;
              rd_state <= SEND;
            end else begin
              rd_data <= DECOUPLED_RDATA;
              decoupled_read <= 1'b1;
              rd_state <= DONE;
            end
          end
        end
        SEND: begin
          if (m_axil_arready) begin
            m_axil_arvalid <= 1'b0;
            rd_state <= RESPONSE;
          end
        end
        RESPONSE: begin
          if (m_axil_rvalid) begin
            rd_data <= m_axil_rdata;
            rd_state <= DONE;
          end
        end
        default: begin
          rd_state <= IDLE;
        end
      endcase

      // an access caught in flight is answered here: the RM it was sent to is gone
      if (decouple) begin
        m_axil_awvalid <= 1'b0;
        m_axil_wvalid <= 1'b0;
        m_axil_arvalid <= 1'b0;
        if (wr_forwarding) begin
          decoupled_write <= 1'b1;
          wr_state <= DONE;
        end
        if (rd_forwarding) begin
          rd_data <= DECOUPLED_RDATA;
          decoupled_read <= 1'b1;
          rd_state <= DONE;
        end
      end else if (wr_timeout || rd_timeout) begin
        // stays decoupled after a timeout: a late answer from the RM would
        // otherwise be taken as the response to the next access
        coupled <= 1'b0;
        timed_out <= 1'b1;
        m_axil_awvalid <= 1'b0;
        m_axil_wvalid <= 1'b0;
        m_axil_arvalid <= 1'b0;
        if (wr_forwarding) begin
          decoupled_write <= 1'b1;
          wr_state <= DONE;
        end
        if (rd_forwarding) begin
          rd_data <= DECOUPLED_RDATA;
          decoupled_read <= 1'b1;
          rd_state <= DONE;
        end
      end
    end
  end

endmodule
