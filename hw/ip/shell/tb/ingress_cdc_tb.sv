/*
 * Self-checking testbench for ingress_cdc against the real XPM FIFO
 * Checks order and completeness at ADC rates the shell clock can drain,
 * then writes faster than it can drain and checks that every gap in the
 * delivered sequence, and nothing else, carries the overflow mark
 */

`timescale 1ns/100ps

module ingress_cdc_tb;

  reg         adc_clk = 1'b0;
  reg         adc_rst = 1'b1;
  reg         adc_valid = 1'b0;
  reg  [63:0] adc_word = 64'd0;
  reg         clk = 1'b0;

  wire [63:0] tdata;
  wire        tvalid;
  wire        overflow;

  real        adc_half_period = 8.1;
  integer     valid_every = 1;
  integer     phase = 0;

  integer     delivered = 0;
  integer     gaps = 0;
  integer     marks = 0;
  reg  [63:0] expected = 64'd1;
  reg         resync = 1'b1;

  ingress_cdc dut (
    .adc_clk (adc_clk),
    .adc_rst (adc_rst),
    .adc_strobe (adc_valid),
    .adc_i0 (adc_word[15:0]),
    .adc_q0 (adc_word[31:16]),
    .adc_i1 (adc_word[47:32]),
    .adc_q1 (adc_word[63:48]),
    .clk (clk),
    .m_axis_tdata (tdata),
    .m_axis_tvalid (tvalid),
    .m_lost (overflow));

  always #5 clk = ~clk;
  always #(adc_half_period) adc_clk = ~adc_clk;

  task fail(input [511:0] message);
    begin
      // $finish, not $fatal: xsim keeps running after $fatal and would reach PASS
      $display("FAIL at %0t: %0s", $time, message);
      $finish;
    end
  endtask

  // source: a counting word on every valid_every-th ADC clock
  always @(posedge adc_clk) begin
    adc_valid <= 1'b0;
    if (!adc_rst) begin
      phase <= (phase + 1 >= valid_every) ? 0 : phase + 1;
      if (phase == 0) begin
        adc_valid <= 1'b1;
        adc_word <= adc_word + 64'd1;
      end
    end
  end

  // sink: words arrive in order; a skipped word must be marked, and only then
  // words written while the FIFO is still leaving reset are discarded unmarked,
  // so the first word after a reset sets the expectation
  always @(posedge clk) begin
    if (overflow && !tvalid) fail("overflow without a beat");
    if (tvalid) begin
      delivered <= delivered + 1;
      resync <= 1'b0;
      if (resync) begin
        if (overflow) fail("overflow mark on the first word after reset");
      end else if (tdata < expected) begin
        fail("word repeated or out of order");
      end else if (tdata > expected) begin
        gaps <= gaps + 1;
        if (!overflow) fail("gap without the overflow mark");
      end else if (overflow) begin
        fail("overflow mark without a gap");
      end
      if (overflow) marks <= marks + 1;
      expected <= tdata + 64'd1;
    end
  end

  task run_rate(input real half_period, input integer every, input integer adc_cycles);
    begin
      @(posedge adc_clk);
      adc_half_period = half_period;
      valid_every = every;
      repeat (adc_cycles) @(posedge adc_clk);
    end
  endtask

  integer mark;

  initial begin
    #2000000;
    fail("timeout");
  end

  initial begin
    repeat (20) @(posedge adc_clk);
    adc_rst <= 1'b0;

    $display("61.44 MSPS: every word, in order, no mark");
    run_rate(8.1, 1, 4000);
    if (delivered < 3900) fail("too few words at 61.44 MSPS");
    if (gaps != 0 || marks != 0) fail("loss at 61.44 MSPS");

    $display("2.083 MSPS on a 123 MHz clock");
    mark = delivered;
    run_rate(4.1, 59, 5900);
    if (delivered - mark < 95) fail("too few words at the low rate");
    if (gaps != 0 || marks != 0) fail("loss at the low rate");

    $display("faster than the shell clock: gaps are marked");
    run_rate(3.5, 1, 4000);
    if (gaps == 0) fail("no overflow although the writer outran the reader");

    $display("back to 61.44 MSPS: recovers with no further mark");
    run_rate(8.1, 1, 200);
    mark = marks;
    run_rate(8.1, 1, 4000);
    if (marks != mark) fail("mark after the overflow ended");
    if (marks != gaps) fail("marks and gaps differ");

    $display("ADC clock reset: the stream resumes");
    adc_rst <= 1'b1;
    repeat (20) @(posedge adc_clk);
    @(posedge clk);
    resync <= 1'b1;
    adc_rst <= 1'b0;
    mark = delivered;
    run_rate(8.1, 1, 2000);
    if (delivered - mark < 1500) fail("stream did not resume after reset");

    $display("PASS");
    $finish;
  end

endmodule
