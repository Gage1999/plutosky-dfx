/*
 * Testbench for capture_counters against ADI's DMA core, axi_dmac_transfer,
 * clocked as on the board: the DMA's write side on its own clock, requests,
 * memory and registers on the CPU clock
 * Every offered beat carries its own index, so the words that reach memory
 * show exactly which beats the DMA refused; the counters must agree with them
 * Prints PASS at the end, or FAIL lines
 */

`timescale 1ns/100ps

module capture_counters_tb;

  localparam integer BLOCK_BEATS = 64;
  localparam integer BLOCK_BYTES = BLOCK_BEATS * 8;
  // one beat in four DMA clocks: about the rate of 61.44 MSPS against the memory side, which
  // a beat every clock would outrun on its own
  localparam integer OFFER_EVERY = 4;
  localparam integer FIFO_BURSTS = 8;

  localparam [11:0] REG_MAGIC = 12'h000;
  localparam [11:0] REG_CONTROL = 12'h008;
  localparam [11:0] REG_STATUS = 12'h00C;
  localparam [31:0] CTRL_SNAPSHOT = 32'h1;
  localparam [31:0] CTRL_ARM = 32'h2;
  localparam [31:0] CTRL_DISARM = 32'h4;

  reg sys_clk = 1'b0;
  reg dma_clk = 1'b0;
  reg sys_resetn = 1'b0;
  reg dma_resetn = 1'b0;

  always #5 sys_clk = ~sys_clk;
  always #4 dma_clk = ~dma_clk;

  integer failures = 0;

  task automatic check(input string what, input longint got, input longint want);
    if (got !== want) begin
      $display("FAIL %s: got %0d, want %0d", what, got, want);
      failures = failures + 1;
    end
  endtask

  // DMA requests, CPU clock

  reg         req_valid = 1'b0;
  wire        req_ready;
  wire        req_eot;
  reg  [31:0] req_next_address = 32'h8000_0000;
  integer     reqs_to_issue = 0;
  integer     reqs_done = 0;

  always @(posedge sys_clk) begin
    if (req_valid && req_ready) begin
      req_valid <= 1'b0;
      req_next_address <= req_next_address + BLOCK_BYTES;
    end else if (!req_valid && reqs_to_issue > 0) begin
      req_valid <= 1'b1;
      reqs_to_issue <= reqs_to_issue - 1;
    end
    if (req_eot) begin
      reqs_done <= reqs_done + 1;
    end
  end

  // the source, DMA write clock: offers beats until the DMA has accepted accept_target of
  // them, counting an offer as accepted only once the DMA's registered overflow has answered it

  reg         offering = 1'b0;
  longint     accept_target = 0;
  longint     offered = 0;
  longint     tb_accepted = 0;
  reg         fifo_wr_en = 1'b0;
  reg  [63:0] fifo_wr_din = 64'd0;
  reg         offer_pending = 1'b0;
  integer     offer_phase = 0;
  wire        fifo_wr_overflow;
  wire        fifo_wr_xfer_req;
  wire [ 7:0] burst_level;
  integer     max_burst_level = 0;

  always @(posedge sys_clk) begin
    if (burst_level > max_burst_level) max_burst_level = burst_level;
  end

  always @(posedge dma_clk) begin
    if (offer_pending && !fifo_wr_overflow) begin
      tb_accepted = tb_accepted + 1;
    end
    offer_pending <= fifo_wr_en;
    offer_phase = (offer_phase + 1) % OFFER_EVERY;
    if (offering && offer_phase == 0 && tb_accepted + (fifo_wr_en ? 1 : 0) < accept_target) begin
      fifo_wr_en <= 1'b1;
      fifo_wr_din <= offered;
      offered = offered + 1;
    end else begin
      fifo_wr_en <= 1'b0;
    end
  end

  // memory: an AXI write slave, with the W channel stalled on demand

  reg         stall_w = 1'b0;
  wire        awvalid;
  wire        awready;
  wire [31:0] awaddr;
  wire [ 7:0] awlen;
  wire [ 2:0] awsize;
  wire [ 1:0] awburst;
  wire [ 2:0] awprot;
  wire [ 3:0] awcache;
  wire        dma_wvalid;
  wire        slave_wready;
  wire [63:0] wdata;
  wire [ 7:0] wstrb;
  wire        wlast;
  wire        bvalid;
  wire        bready;
  wire [ 1:0] bresp;

  wire        wvalid = dma_wvalid && !stall_w;
  wire        wready = slave_wready && !stall_w;

  longint     written[$];

  always @(posedge sys_clk) begin
    if (wvalid && wready) begin
      written.push_back(wdata);
    end
  end

  axi_write_slave #(
    .DATA_WIDTH (64)
  ) i_memory (
    .clk (sys_clk),
    .reset (!sys_resetn),
    .awvalid (awvalid),
    .awready (awready),
    .awaddr (awaddr),
    .awlen (awlen),
    .awsize (awsize),
    .awburst (awburst),
    .awprot (awprot),
    .awcache (awcache),
    .wready (slave_wready),
    .wvalid (wvalid),
    .wdata (wdata),
    .wstrb (wstrb),
    .wlast (wlast),
    .bvalid (bvalid),
    .bready (bready),
    .bresp (bresp));

  axi_dmac_transfer #(
    .DMA_DATA_WIDTH_SRC (64),
    .DMA_DATA_WIDTH_DEST (64),
    .DMA_LENGTH_ALIGN (3),
    .DMA_TYPE_DEST (0),
    .DMA_TYPE_SRC (2),
    .ASYNC_CLK_REQ_SRC (1),
    .ASYNC_CLK_SRC_DEST (1),
    .ASYNC_CLK_DEST_REQ (0),
    .FIFO_SIZE (FIFO_BURSTS),
    .ENABLE_DIAGNOSTICS_IF (1)
  ) i_dma (
    .ctrl_clk (sys_clk),
    .ctrl_resetn (sys_resetn),
    .ctrl_enable (1'b1),
    .ctrl_pause (1'b0),
    .ctrl_hwdesc (1'b0),
    .req_valid (req_valid),
    .req_ready (req_ready),
    .req_dest_address (req_next_address[31:3]),
    .req_src_address (29'd0),
    .req_sg_address (29'd0),
    .req_x_length (BLOCK_BYTES - 1),
    .req_y_length (24'd0),
    .req_dest_stride (24'd0),
    .req_src_stride (24'd0),
    .req_sync_transfer_start (1'b1),
    .req_sync (1'b1),
    .req_last (1'b0),
    .req_eot (req_eot),
    .req_sg_desc_id (),
    .req_measured_burst_length (),
    .req_response_partial (),
    .req_response_valid (),
    .req_response_ready (1'b1),
    .m_dest_axi_aclk (sys_clk),
    .m_dest_axi_aresetn (sys_resetn),
    .m_src_axi_aclk (sys_clk),
    .m_src_axi_aresetn (sys_resetn),
    .m_sg_axi_aclk (sys_clk),
    .m_sg_axi_aresetn (sys_resetn),
    .m_axi_awaddr (awaddr),
    .m_axi_awlen (awlen),
    .m_axi_awsize (awsize),
    .m_axi_awburst (awburst),
    .m_axi_awprot (awprot),
    .m_axi_awcache (awcache),
    .m_axi_awvalid (awvalid),
    .m_axi_awready (awready),
    .m_axi_wdata (wdata),
    .m_axi_wstrb (wstrb),
    .m_axi_wready (wready),
    .m_axi_wvalid (dma_wvalid),
    .m_axi_wlast (wlast),
    .m_axi_bvalid (bvalid),
    .m_axi_bresp (bresp),
    .m_axi_bready (bready),
    .m_axi_arready (1'b0),
    .m_axi_arvalid (),
    .m_axi_araddr (),
    .m_axi_arlen (),
    .m_axi_arsize (),
    .m_axi_arburst (),
    .m_axi_arprot (),
    .m_axi_arcache (),
    .m_axi_rdata (64'd0),
    .m_axi_rlast (1'b0),
    .m_axi_rready (),
    .m_axi_rvalid (1'b0),
    .m_axi_rresp (2'd0),
    .m_sg_axi_arready (1'b0),
    .m_sg_axi_arvalid (),
    .m_sg_axi_araddr (),
    .m_sg_axi_arlen (),
    .m_sg_axi_arsize (),
    .m_sg_axi_arburst (),
    .m_sg_axi_arprot (),
    .m_sg_axi_arcache (),
    .m_sg_axi_rdata (64'd0),
    .m_sg_axi_rlast (1'b0),
    .m_sg_axi_rready (),
    .m_sg_axi_rvalid (1'b0),
    .m_sg_axi_rresp (2'd0),
    .s_axis_aclk (dma_clk),
    .s_axis_ready (),
    .s_axis_valid (1'b0),
    .s_axis_data (64'd0),
    .s_axis_user (1'b0),
    .s_axis_last (1'b0),
    .s_axis_xfer_req (),
    .m_axis_aclk (sys_clk),
    .m_axis_ready (1'b0),
    .m_axis_valid (),
    .m_axis_data (),
    .m_axis_last (),
    .m_axis_xfer_req (),
    .fifo_wr_clk (dma_clk),
    .fifo_wr_en (fifo_wr_en),
    .fifo_wr_din (fifo_wr_din),
    .fifo_wr_overflow (fifo_wr_overflow),
    .fifo_wr_xfer_req (fifo_wr_xfer_req),
    .fifo_rd_clk (sys_clk),
    .fifo_rd_en (1'b0),
    .fifo_rd_valid (),
    .fifo_rd_dout (),
    .fifo_rd_underflow (),
    .fifo_rd_xfer_req (),
    .dbg_dest_request_id (),
    .dbg_dest_address_id (),
    .dbg_dest_data_id (),
    .dbg_dest_response_id (),
    .dbg_src_request_id (),
    .dbg_src_address_id (),
    .dbg_src_data_id (),
    .dbg_src_response_id (),
    .dbg_status (),
    .dest_diag_level_bursts (burst_level));

  // the counters, with an AXI4-Lite master on the CPU clock

  reg  [11:0] awaddr_l = 12'd0;
  reg         awvalid_l = 1'b0;
  wire        awready_l;
  reg  [31:0] wdata_l = 32'd0;
  reg         wvalid_l = 1'b0;
  wire        wready_l;
  wire [ 1:0] bresp_l;
  wire        bvalid_l;
  reg  [11:0] araddr_l = 12'd0;
  reg         arvalid_l = 1'b0;
  wire        arready_l;
  wire [31:0] rdata_l;
  wire [ 1:0] rresp_l;
  wire        rvalid_l;

  capture_counters #(
    .BACKLOG_BURSTS (FIFO_BURSTS)
  ) i_dut (
    .dma_clk (dma_clk),
    .dma_resetn (dma_resetn),
    .beat_offered (fifo_wr_en),
    .beat_refused (fifo_wr_overflow),
    .dma_busy (fifo_wr_xfer_req),
    .dma_burst_level (burst_level),
    .clk (sys_clk),
    .resetn (sys_resetn),
    .s_axil_awaddr (awaddr_l),
    .s_axil_awvalid (awvalid_l),
    .s_axil_awready (awready_l),
    .s_axil_wdata (wdata_l),
    .s_axil_wstrb (4'hF),
    .s_axil_wvalid (wvalid_l),
    .s_axil_wready (wready_l),
    .s_axil_bresp (bresp_l),
    .s_axil_bvalid (bvalid_l),
    .s_axil_bready (1'b1),
    .s_axil_araddr (araddr_l),
    .s_axil_arvalid (arvalid_l),
    .s_axil_arready (arready_l),
    .s_axil_rdata (rdata_l),
    .s_axil_rresp (rresp_l),
    .s_axil_rvalid (rvalid_l),
    .s_axil_rready (1'b1));

  task automatic axil_write(input [11:0] address, input [31:0] value);
    @(posedge sys_clk);
    awaddr_l <= address;
    awvalid_l <= 1'b1;
    wdata_l <= value;
    wvalid_l <= 1'b1;
    fork
      begin
        do @(posedge sys_clk); while (!awready_l);
        awvalid_l <= 1'b0;
      end
      begin
        do @(posedge sys_clk); while (!wready_l);
        wvalid_l <= 1'b0;
      end
    join
    do @(posedge sys_clk); while (!bvalid_l);
  endtask

  task automatic axil_read(input [11:0] address, output [31:0] value);
    @(posedge sys_clk);
    araddr_l <= address;
    arvalid_l <= 1'b1;
    do @(posedge sys_clk); while (!arready_l);
    arvalid_l <= 1'b0;
    do @(posedge sys_clk); while (!rvalid_l);
    value = rdata_l;
  endtask

  typedef struct {
    longint accepted;
    longint refused_idle;
    longint refused_busy;
    longint win_accepted;
    longint win_refused_idle;
    longint win_refused_busy;
    longint win_gap_at;
    bit armed;
    bit started;
    bit gap_seen;
    bit gap_busy;
    int count;
  } snapshot_t;

  task automatic read64(input [11:0] address, output longint value);
    reg [31:0] lo;
    reg [31:0] hi;
    axil_read(address, lo);
    axil_read(address + 12'h4, hi);
    value = {hi, lo};
  endtask

  // waits for BUSY to clear, sends one command, and reads the snapshot it brings back
  task automatic command(input [31:0] control, output snapshot_t s);
    reg [31:0] status;
    reg [15:0] count_before;
    do axil_read(REG_STATUS, status); while (status[0]);
    count_before = status[31:16];
    axil_write(REG_CONTROL, control);
    do axil_read(REG_STATUS, status); while (status[0] || status[31:16] == count_before);
    check("snapshot count", status[31:16], count_before + 16'd1);
    s.armed = status[8];
    s.started = status[9];
    s.gap_seen = status[10];
    s.gap_busy = status[11];
    s.count = status[31:16];
    read64(12'h010, s.accepted);
    read64(12'h018, s.refused_idle);
    read64(12'h020, s.refused_busy);
    read64(12'h028, s.win_accepted);
    read64(12'h030, s.win_refused_idle);
    read64(12'h038, s.win_refused_busy);
    read64(12'h040, s.win_gap_at);
  endtask

  task automatic wait_drained(input integer requests);
    while (reqs_done < requests) @(posedge sys_clk);
    repeat (200) @(posedge sys_clk);
  endtask

  // checks a disarmed window against the words written since it was armed
  task automatic check_window(input string name, input snapshot_t s, input integer first,
                              input bit want_gap, input bit want_busy);
    longint gap_at = -1;
    longint lost = 0;
    integer i;
    for (i = first + 1; i < written.size(); i = i + 1) begin
      if (written[i] != written[i - 1] + 1) begin
        if (gap_at < 0) gap_at = i - first;
        lost = lost + written[i] - written[i - 1] - 1;
      end
    end
    check({name, ": window accepted"}, s.win_accepted, written.size() - first);
    check({name, ": gap seen"}, s.gap_seen, want_gap);
    check({name, ": lost beats"}, s.win_refused_idle + s.win_refused_busy, lost);
    if (want_gap) begin
      check({name, ": gap position"}, s.win_gap_at, gap_at);
      check({name, ": gap cause busy"}, s.gap_busy, want_busy);
      check({name, ": larger counter names the cause"}, s.win_refused_busy > s.win_refused_idle, want_busy);
    end
    check({name, ": started"}, s.started, written.size() > first);
    check({name, ": disarmed"}, s.armed, 1'b0);
    $display("%s: %0d beats written, gap at %0d, %0d lost, cause %s", name, written.size() - first,
             s.win_gap_at, s.win_refused_idle + s.win_refused_busy,
             !s.gap_seen ? "none" : s.gap_busy ? "busy" : "idle");
  endtask

  // the totals, while nothing is in flight: every accepted beat reached memory
  task automatic check_totals(input string name, input snapshot_t s);
    check({name, ": accepted total"}, s.accepted, written.size());
    check({name, ": refused total"}, s.refused_idle + s.refused_busy, offered - written.size());
  endtask

  snapshot_t s;
  snapshot_t at_arm;
  integer first;
  integer requests = 0;
  reg [31:0] value;

  initial begin
    repeat (20) @(posedge sys_clk);
    sys_resetn <= 1'b1;
    @(posedge dma_clk);
    dma_resetn <= 1'b1;
    repeat (50) @(posedge sys_clk);

    axil_read(REG_MAGIC, value);
    check("magic", value, 32'h544E4350);

    // 1: transfers queued ahead of the data, nothing refused once started
    command(CTRL_ARM, s);
    check("armed", s.armed, 1'b1);
    first = written.size();
    reqs_to_issue = 6;
    requests = requests + 6;
    accept_target = tb_accepted + 6 * BLOCK_BEATS;
    offering = 1'b1;
    wait_drained(requests);
    command(CTRL_DISARM, s);
    check_window("clean", s, first, 1'b0, 1'b0);
    check_totals("clean", s);

    // 2: the DMA runs out of transfers and refuses beats with nothing in progress
    command(CTRL_ARM, s);
    first = written.size();
    reqs_to_issue = 3;
    requests = requests + 3;
    accept_target = tb_accepted + 6 * BLOCK_BEATS;
    wait_drained(requests);
    repeat (150) @(posedge dma_clk);
    reqs_to_issue = 3;
    requests = requests + 3;
    wait_drained(requests);
    command(CTRL_DISARM, s);
    check_window("no transfer", s, first, 1'b1, 1'b0);
    check_totals("no transfer", s);

    // 3: memory stops taking data mid-transfer; the DMA's FIFO fills and it refuses beats
    // with a transfer in progress
    command(CTRL_ARM, s);
    first = written.size();
    reqs_to_issue = 8;
    requests = requests + 8;
    accept_target = tb_accepted + 8 * BLOCK_BEATS;
    max_burst_level = 0;
    while (written.size() < first + 2 * BLOCK_BEATS + 10) @(posedge sys_clk);
    stall_w = 1'b1;
    repeat (3000) @(posedge sys_clk);
    stall_w = 1'b0;
    wait_drained(requests);
    command(CTRL_DISARM, s);
    check_window("memory stall", s, first, 1'b1, 1'b1);
    check_totals("memory stall", s);
    check("memory stall: burst memory full", max_burst_level, FIFO_BURSTS);

    // 4: beats offered before any transfer is queued are refused, but the window has not
    // started, so they are not a gap
    command(CTRL_ARM, at_arm);
    first = written.size();
    accept_target = tb_accepted + 2 * BLOCK_BEATS;
    repeat (800) @(posedge dma_clk);
    reqs_to_issue = 2;
    requests = requests + 2;
    wait_drained(requests);
    command(CTRL_DISARM, s);
    check_window("before start", s, first, 1'b0, 1'b0);
    check_totals("before start", s);
    if (s.refused_idle - at_arm.refused_idle < 100) begin
      $display("FAIL before start: only %0d beats refused before the transfers were queued",
               s.refused_idle - at_arm.refused_idle);
      failures = failures + 1;
    end

    // 5: snapshots back to back, while the counters run
    accept_target = tb_accepted + 4 * BLOCK_BEATS;
    reqs_to_issue = 4;
    requests = requests + 4;
    begin
      snapshot_t previous;
      integer n;
      command(CTRL_SNAPSHOT, previous);
      for (n = 0; n < 20; n = n + 1) begin
        command(CTRL_SNAPSHOT, s);
        if (s.accepted < previous.accepted) begin
          $display("FAIL back to back: accepted went from %0d to %0d", previous.accepted, s.accepted);
          failures = failures + 1;
        end
        previous = s;
      end
    end
    wait_drained(requests);
    command(CTRL_SNAPSHOT, s);
    check_totals("back to back", s);

    offering = 1'b0;
    if (failures == 0) begin
      $display("PASS");
    end
    $finish;
  end

  initial begin
    #20ms;
    $display("FAIL timeout");
    $finish;
  end

endmodule
