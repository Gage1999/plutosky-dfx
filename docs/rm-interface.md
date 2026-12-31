# Reconfigurable module interface

ABI 1.2 for every reconfigurable module (RM): its input and output streams
(RM-01, RM-02) and its control registers (RM-03, RM-04, RM-06, RM-07).
ABI 1.1 is ABI 1.0 with one more payload format code (0x0005), and ABI 1.2
adds 0x0006: ports, registers and the frame header are unchanged, so the
shell is the same and a 1.0 or 1.1 module still works.  A module states the
minor of the newest payload code it sends.

Status:

| Part | State |
|---|---|
| Streams (RM-01, RM-02) | accepted 2026-10-13; RM side implemented in `null-v1`, simulated; static gates and CDC FIFO implemented in `hw/ip/shell/`, simulated, in the block design and run on the board (`make shell-test`) |
| Control registers (RM-03 to RM-07) | accepted 2026-11-12; implemented in `hw/ip/rm_common/rm_ctrl.v`, simulated, as is the decoupler; register access, self-test and quiesce checked on the board |

The decisions for each part are listed at the end.

## Facts this design rests on

Read from the running board on 2026-10-10 and from `hw/plutosky/`:

| Fact | Value | Source |
|---|---|---|
| ADC sample format | `le:S12/16>>0`: 12-bit two's complement, sign extended to 16 bits | IIO `scan_elements/in_voltage0_type` |
| ADC channels | 4 lanes, scan order I0, Q0, I1, Q1 (two complex RX channels) | IIO scan indexes, `util_ad9361_adc_fifo` |
| Sample rate range | 2.083 to 61.44 MSPS per channel | `in_voltage_sampling_frequency_available` |
| ADC-side clock | interface clock, varies with sample rate: about 123 MHz at 30.72 MSPS in 2R2T | [`hardware-design.md`](hardware-design.md) |
| Fixed fabric clocks | `FCLK_CLK0` 100 MHz (`sys_cpu_clk`), `FCLK_CLK1` 200 MHz (fixed for `IDELAYCTRL`) | `system_ps_bd.tcl` |
| Existing capture path | `util_wfifo` -> `util_cpack2` -> `axi_ad9361_adc_dma`, 64-bit | `system_datapath_bd.tcl` |

## Placement in the static design

```mermaid
flowchart LR
    ADC[axi_ad9361 ADC] --> WF[util_wfifo]
    WF --> CP[util_cpack2] --> D1[adc DMA, IIO]
    WF --> CDC[ingress CDC FIFO] --> IG[ingress gate]
    IG -->|RM input, ABI 1.2| RM[reconfigurable partition]
    RM -->|RM output, ABI 1.2| EG[egress gate] --> D2[egress DMA]
    CDC --> SP[static spectrum]
```

- The ingress path is a tee after `util_wfifo`.  The existing IIO capture path
  stays as it is, so IIO, `make smoke` and the radio keep working whatever is
  loaded in the partition (DFX-11)
- The CDC FIFO moves samples from the variable ADC clock to the fixed RM
  clock, so no RM timing depends on the sample rate
- The always-on spectrum reads the same FIFO through its own gates and DMA; see
  [`static-spectrum.md`](static-spectrum.md)
- Both gates and the egress DMA are static.  Everything between the gates is
  the RM

## Common rules

| Item | Rule |
|---|---|
| Clock | `rm_clk` = `FCLK_CLK0`, 100 MHz, for both streams and the control port.  Enters through a partition pin (RM-05) |
| Reset | `rm_resetn`, active low, synchronous to `rm_clk`, driven by the static shell |
| Data width | 64 bits on both streams |
| Byte order | little endian; `tdata[7:0]` is the lowest byte address in memory |
| Handshake | standard AXI4-Stream: a beat transfers when `tvalid` and `tready` are both high; a source holds `tdata`, `tuser` and `tlast` stable while `tvalid` is high and `tready` is low |
| Versioning | ABI `major.minor`.  The RM's major must equal the shell's.  A minor bump only adds: new payload formats, new flag bits, use of reserved fields |

## Sample rate and processing budget

| Range | Status |
|---|---|
| 2.083 to 30.72 MSPS | supported in version 1 |
| above 30.72 to 61.44 MSPS | allowed but flagged as unguaranteed: the AD9363 passes at most 20 MHz of RF bandwidth, so the extra span is empty |

An RM has `rm_clk / sample rate` clock cycles per sample instant:

| Sample rate | Cycles per instant at 100 MHz |
|---|---|
| 61.44 MSPS | 1.6 |
| 30.72 MSPS | 3.3 |
| 2.083 MSPS | 48 |

- The input carries at most 61.44 M beats per second, so an RM that accepts
  one beat per cycle always keeps up
- Single-channel processing at one value per cycle works at every rate
- Dual-channel processing at one value per cycle works up to 50 MSPS, which
  covers the whole supported range.  No version 1 RM processes both channels;
  the input carries both so a later RM can without an ABI change

## RM-01: input stream

One beat is one sample instant: both RX channels at the same moment.

| Signal | Width | Meaning |
|---|---|---|
| `s_axis_tdata` | 64 | `{Q1, I1, Q0, I0}`, 16 bits each, `I0` in bits 15:0 |
| `s_axis_tuser` | 64 | per-beat sideband, below |
| `s_axis_tvalid` | 1 | driven by the ingress gate |
| `s_axis_tready` | 1 | driven by the RM |
| `s_axis_tlast` | 1 | always 0 in ABI 1.0; the input is an unframed sample stream |

Sample values: 12-bit two's complement, sign extended to 16 bits, full scale
-2048 to +2047.  The upper 4 bits always equal bit 11.

`s_axis_tuser` fields:

| Bits | Field | Meaning |
|---|---|---|
| 47:0 | `sample_index` | sample instants at the ADC since the ingress gate opened, counting dropped ones |
| 48 | `discontinuity` | first beat after the gate opened, or after any dropped beat |
| 50:49 | `channel_valid` | bit 49 = RX1 (`I0`, `Q0`) valid, bit 50 = RX2 (`I1`, `Q1`) valid |
| 63:51 | reserved | 0 |

Rules:

- The ADC cannot be stalled.  The RM should hold `s_axis_tready` high whenever
  it is not idle
- The ingress gate offers each beat for exactly one cycle and does not hold
  `s_axis_tvalid` waiting for `s_axis_tready`.  This is the one exception to
  the handshake rule in "Common rules"; the RM must sample the beat in the
  cycle both are high
- When `s_axis_tready` is low, the ingress gate drops beats rather than
  stalling, counts them in a static `INGRESS_DROPPED` register, and sets
  `discontinuity` on the next beat it delivers.  `sample_index` jumps by the
  number dropped, so gaps are visible downstream
- Lanes of an invalid channel carry 0.  `channel_valid` changes only while the
  gate is closed
- A 48-bit `sample_index` wraps after about 53 days at 61.44 MSPS

## RM-02: output stream

The RM emits frames.  Each frame is a 32-byte header and then a payload, ended
by `tlast` on the final beat.

| Signal | Width | Meaning |
|---|---|---|
| `m_axis_tdata` | 64 | header, then payload |
| `m_axis_tvalid` | 1 | driven by the RM |
| `m_axis_tready` | 1 | driven by the egress gate; may go low at any time |
| `m_axis_tlast` | 1 | high on the last beat of each frame |
| `m_axis_tkeep` | none | not used: every beat is 8 full bytes |

### Frame size

- `FRAME_BYTES` = 32-byte header + payload capacity.  It is a multiple of 8
  and at most 65536
- `FRAME_BYTES` is constant while the RM's configuration is unchanged.  The RM
  reports it in its control register map, and the service reads it before
  arming DMA
- The egress DMA moves exactly `FRAME_BYTES` per transfer.  The egress gate
  checks that `tlast` falls on that boundary; see "Framing errors"
- Once the first beat of a frame is accepted, the RM completes that frame.
  If it cannot keep up, it skips whole frames before starting them, counts
  them, and sets `FRAMES_DROPPED` in the next frame

### Partly filled frames

Every frame is `FRAME_BYTES` long, but it need not be full:

- `payload_bytes` may be less than the payload capacity.  Bytes after it, up
  to `FRAME_BYTES`, are zero
- An RM may emit a frame before it is full: on a timer, or when told to
  quiesce (RM-06).  It still pads the frame to `FRAME_BYTES`
- Software reads `payload_bytes` and never assumes a frame is full

This lets sparse, event-driven output share the fixed frame size.  Example for
a later ADS-B RM: each decoded message is a fixed-size record (sample index,
signal level, length, up to 14 message bytes).  Records are packed into a
frame, which is sent when it is full or after a short timeout, whichever comes
first.  That needs only a new payload format code, an `abi_minor` change.

### Framing errors

A framing error is `tlast` at any beat other than the last beat of a
`FRAME_BYTES` frame, or no `tlast` on that beat.  The egress gate then:

1. stops accepting from the RM, holding `m_axis_tready` low
2. completes the DMA transfer in progress with zero beats up to `FRAME_BYTES`,
   so the DMA never waits on a partial transfer.  The padded buffer may still
   start with a valid `magic`, so the service discards every buffer in flight
   when it sees the fault ([`static-shell.md`](static-shell.md))
3. increments a static `EGRESS_FRAMING_ERRORS` counter, sets a sticky error
   bit and raises its interrupt

The service handles it like a failed switch (scenario S7): close the ingress
gate, reset the RM, then either reopen both gates or roll back to `null-v1`.
The gate never reopens on its own.

### Header

Little endian, 4 beats:

| Offset | Type | Field | Meaning |
|---|---|---|---|
| 0 | u32 | `magic` | `0x594B5350`, the bytes `P S K Y` |
| 4 | u8 | `abi_major` | 1 |
| 5 | u8 | `abi_minor` | 0; 1 for a module that sends a code added in 1.1; 2 for one added in 1.2 |
| 6 | u8 | `header_bytes` | 32; lets a later minor version grow the header |
| 7 | u8 | `flags` | below |
| 8 | u16 | `module_id` | same value as the RM identity register (RM-04) |
| 10 | u16 | `payload_format` | code from the registry below |
| 12 | u32 | `sequence` | frame count since the gate opened, starting at 0 |
| 16 | u64 | `first_sample_index` | `sample_index` of the first input beat that contributed; bits 63:48 are 0 |
| 24 | u32 | `payload_bytes` | valid payload length, excluding padding; at most `FRAME_BYTES` - 32 |
| 28 | u32 | `input_samples_per_frame` | input sample instants consumed per frame; 0 if the output is not tied to input rate |

`flags`:

| Bit | Name | Meaning |
|---|---|---|
| 0 | `DISCONTINUITY` | this frame includes, or follows, an input beat with `discontinuity` set |
| 1 | `FRAMES_DROPPED` | the RM skipped one or more frames since the previous frame |
| 2 | `SATURATED` | a value in the payload was clipped by the RM's arithmetic |
| 3 | reserved | 0 |
| 5:4 | `payload_channels` | which RX channels the payload carries, same encoding as `channel_valid` |
| 7:6 | reserved | 0 |

### How the header covers RM-02

| RM-02 item | Carried by |
|---|---|
| mode | `module_id` and `payload_format` |
| sequence | `sequence`; a gap means lost frames |
| timestamp | `first_sample_index`; the service knows when the gate opened and the sample rate |
| rate | input sample rate (read from IIO by the service) divided by `input_samples_per_frame` gives frames per second |
| payload shape | `payload_format`, `payload_bytes`, `payload_channels` |

### Payload format registry

| Code | Name | Element | Used by |
|---|---|---|---|
| 0x0000 | invalid | none | never emitted |
| 0x0001 | `TEST_U64` | u64 test word | `null-v1` |
| 0x0002 | `CS16` | I then Q, s16 each; channels in ascending order when both are present | `iq-record-v1` |
| 0x0003 | `SPEC_U16` | u16 power per bin, fixed-point scale set by `spectrum-v1` | `spectrum-v1` 1.0.0 |
| 0x0004 | `AUDIO_S16` | s16 mono audio sample | none yet |
| 0x0005 | `SPEC_AVG_PEAK_U16` | u16 average power per bin for N bins, then u16 peak power per bin for N bins, scale as `SPEC_U16`; added in ABI 1.1 | `spectrum-v1` 1.1.0 |
| 0x0006 | `AUDIO_S32` | s32 mono audio sample, full scale +-2^31; the module states how many top bits carry signal; the bits below are 0, or per-sample flags the module defines, too small to hear if played as they are; added in ABI 1.2 | `fm-v1` |

New codes take the next free number and bump `abi_minor`.

## null-v1 under this ABI

| Item | Behavior |
|---|---|
| Input | holds `s_axis_tready` high and counts accepted beats; discards the data |
| Output | `TEST_U64` frames; payload word `k` is `(sequence << 32) or k` |
| Frame timing | first frame at `RUN` 0 -> 1, then one every `FRAME_PERIOD_US` |
| `sequence` | restarts at 0 on every `RUN` 0 -> 1 |
| `first_sample_index` | `sample_index` of the newest input beat accepted when the frame starts; 0 if none yet |
| `input_samples_per_frame` | 0: frames are produced on a timer, not from input |
| `payload_channels` | 0: the payload carries no RX samples |
| Frames | always full; a quiesce completes the frame in progress with its normal payload |
| Stalled output | a frame due while the previous one is still leaving is skipped whole, counted and flagged |
| Check | the service checks every word, the `sequence` progression and the input beat count against the ingress gate counters |

## RM-03 and RM-04: control registers

Every RM has one AXI4-Lite slave port, `s_axil`, on `rm_clk`.  The first 256
bytes are the common block: the same registers at the same offsets in every
RM, so the service can identify, start, stop and check any module without
knowing which one is loaded.  The rest of the window is the module's own
extension.

This covers the RM's registers only.  The static shell has its own block
(gates, `INGRESS_DROPPED`, `EGRESS_FRAMING_ERRORS`, `rm_resetn`), defined in
[`static-shell.md`](static-shell.md).

### Access rules

| Item | Rule |
|---|---|
| Window | 64 KiB, offsets 0x0000 to 0xFFFF, 64 KiB aligned at a base address fixed by the static design.  Whole pages, so the service maps exactly the RM and nothing else |
| ABI 1.0 space | offsets 0x0000 to 0x0FFF.  Offsets 0x1000 to 0xFFFF are reserved for later ABI minors |
| Upper offsets | the RM decodes the full 16-bit offset: 0x1000 to 0xFFFF read 0 and ignore writes.  Dropping the upper bits would alias them onto the common block |
| Width | 32-bit, word-aligned accesses only |
| Owner | the device service is the only reader and writer.  The kernel binds the window with `uio_pdrv_genirq` (already in the defconfig) and touches no register |
| Response | the RM answers every address in its window with OKAY, reserved ones included, within 16 `rm_clk` cycles.  It never stalls and never returns an error.  The shell gives up after 256 cycles and decouples the RM until it is reset ([`static-shell.md`](static-shell.md)) |
| Reserved | registers and bits marked reserved read 0; writes to them are ignored |
| Reset values | as listed; all set by `rm_resetn` |
| Configuration | extension registers are written only while `STATUS.IDLE` is 1, and take effect at the next `CONTROL.RUN` 0 -> 1.  The exception is a register the module's spec names live: it may be written at any time and takes effect as that spec says.  A module that names none is unchanged |

### Decoupling: the static-side rule

While a partial bitstream loads, the RM's registers do not exist, and the Zynq
PS-PL interface has no bus timeout ([`hardware-design.md`](hardware-design.md)).
An access to the window then would stall the CPU forever.  The RM's own logic is
also not running while `rm_resetn` is low, so the same applies during reset.

The static shell therefore puts a decoupler on the RM side of `s_axil` and on
the RM interrupt line.  While decoupled:

| Path | Behavior |
|---|---|
| AXI4-Lite into the RM | the static side answers every access itself; nothing reaches the partition |
| Reads | OKAY, data 0xFFFFFFFF |
| Writes | OKAY, data discarded |
| RM interrupt | held at 0, so a half-loaded RM cannot raise a false interrupt |
| Stray accesses | counted in a static `DECOUPLED_ACCESSES` register |

The decoupler is engaged whenever the partition is being reprogrammed or
`rm_resetn` is low.  The service still never accesses the window while it is
engaged; the decoupler turns that bug into a counted event instead of a hang.

All ones is invalid in every register with reserved bits, so a decoupled
read of `MAGIC`, `STATUS` or `CONTROL` cannot pass for a real value.  Full
32-bit registers such as `BUILD_ID` or a counter word can hold 0xFFFFFFFF
legitimately, so the service relies on the `MAGIC` check and
`DECOUPLED_ACCESSES`, not on spotting all ones.

The decoupler is a small custom block in the shell, not Xilinx IP; see
[`static-shell.md`](static-shell.md) for the choice and for what engages it.

### Common block

| Offset | Name | Access | Reset | Contents |
|---|---|---|---|---|
| 0x000 | `MAGIC` | RO | 0x594B5350 | same value as the frame header `magic`: proves a real RM is answering |
| 0x004 | `ABI_VERSION` | RO | 0x00000100, 0x00000101 or 0x00000102 | bits 15:8 `abi_major` = 1, bits 7:0 `abi_minor`, as in the frame header (RM-04) |
| 0x008 | `MODULE_ID` | RO | per module | bits 15:0 from the module registry below, same as header `module_id` (RM-04) |
| 0x00C | `MODULE_VERSION` | RO | per module | bits 23:16 major, 15:8 minor, 7:0 patch |
| 0x010 | `BUILD_ID` | RO | per build | first 8 hex digits of the source commit the partial bitstream was built from, as `git log --oneline` shows it |
| 0x014 | `CAPABILITIES` | RO | per module | below |
| 0x018 | reserved | | 0 | |
| 0x01C | `SCRATCH` | RW | 0 | no function: write and read back to test the register path |
| 0x020 | `CONTROL` | RW | 0 | below |
| 0x024 | `STATUS` | RO | 0x00000001 | below |
| 0x028 | `FRAME_BYTES` | RO | per module | RM-02 frame size for the current configuration; valid while `STATUS.IDLE` is 1 |
| 0x02C | `ERROR_CODE` | RO | 0 | first error since reset, below |
| 0x030 | `SELFTEST_SIGNATURE` | RO | 0 | result signature of the last self-test |
| 0x034 to 0x03C | reserved | | 0 | |
| 0x040 to 0x05C | counters | RO | 0 | below |
| 0x060 to 0x07C | reserved | | 0 | |
| 0x080 | `IRQ_STATUS` | RW1C | 0 | interrupt causes, below |
| 0x084 | `IRQ_ENABLE` | RW | 0 | same bit layout; 1 = cause may raise the interrupt |
| 0x088 to 0x0FC | reserved | | 0 | |
| 0x100 to 0xFFF | extension | per module | per module | see "Extension window" |
| 0x1000 to 0xFFFF | reserved | | 0 | for later ABI minors |

RW1C: reading returns the bits; writing 1 to a bit clears it, writing 0
leaves it.  The service clears exactly the causes it has handled, without
losing one that arrived in between.

`CAPABILITIES`:

| Bits | Name | Meaning |
|---|---|---|
| 1:0 | `channels_supported` | RX channels the RM can process, same encoding as `channel_valid` |
| 2 | `TIMER_FLUSH` | emits partly filled frames on a timer |
| 3 | `EXTENSION` | the extension window holds registers |
| 31:4 | reserved | 0 |

`CONTROL`:

| Bit | Name | Meaning |
|---|---|---|
| 0 | `RUN` | 1: process input and emit frames.  1 -> 0 is the quiesce request (RM-06) |
| 1 | `SELFTEST_START` | write 1 to start the self-test; accepted only while `STATUS.IDLE` is 1, `RUN` is 0 and no self-test is running; reads 0 |
| 31:2 | reserved | 0 |

`RUN` and `SELFTEST_START` may be set in one write: the self-test runs first,
and the module starts when it finishes.  The same holds if `RUN` is set while
`SELFTEST_BUSY` is 1.

There is no reset bit.  Reset is the static `rm_resetn`, which works even when
the RM is wedged, and keeps one reset path instead of two.

`STATUS`:

| Bit | Name | Meaning |
|---|---|---|
| 0 | `IDLE` | not accepting input, no frame in progress, outputs quiet.  1 after reset and after a completed quiesce |
| 1 | `SELFTEST_BUSY` | self-test running |
| 2 | `SELFTEST_PASS` | last self-test passed; cleared when one starts |
| 3 | `SELFTEST_FAIL` | last self-test failed; cleared when one starts |
| 4 | `ERROR` | `ERROR_CODE` is nonzero |
| 31:5 | reserved | 0 |

`ERROR_CODE` holds the first error since reset; later errors do not overwrite
it.  Only `rm_resetn` clears it.

| Code | Meaning |
|---|---|
| 0x0000 | no error |
| 0x0001 | invalid configuration: an extension value out of range at `RUN` 0 -> 1; the RM stays idle |
| 0x0002 | internal overflow: data lost inside the RM |
| 0x0100 to 0xFFFF | module-specific, defined with the module's extension |

### Quiesce (RM-06)

1. The service clears `CONTROL.RUN`
2. The RM drops `s_axis_tready` at once; the ingress gate drops and counts any
   beats still arriving
3. A frame already started is completed: its payload so far, padded with zeros
   to `FRAME_BYTES`, as in "Partly filled frames".  No frame is started after
   that
4. The RM sets `STATUS.IDLE` and `IRQ_STATUS.IDLE_REACHED`

Step 3 needs the egress gate to accept beats, so the egress DMA stays armed
until `IDLE` is reached.  If it is not reached within the DFX-03 timeout, the
service asserts `rm_resetn`, which makes the RM idle unconditionally.

### Self-test (RM-07)

- Runs only while idle, started by `CONTROL.SELFTEST_START`
- Uses neither stream: the RM feeds a built-in input pattern through its own
  processing and reduces the result to a 32-bit signature
- The RM compares the signature with its built-in expected value and sets
  `SELFTEST_PASS` or `SELFTEST_FAIL`.  The signature is also readable, so the
  service can check it against the manifest
- Completes within 10 ms, then sets `IRQ_STATUS.SELFTEST_DONE`

DFX-15 sequence after a load: release `rm_resetn`, check `MAGIC`,
`ABI_VERSION`, `MODULE_ID` and `BUILD_ID` against the manifest, write and read
back `SCRATCH`, run the self-test, and only then configure and arm.

### Counters

64-bit, each as two registers, low word at the lower offset.  They count from
`rm_resetn` and are never cleared by software; the service works with
differences between reads.

| Offset | Name | Counts |
|---|---|---|
| 0x040 | `INPUT_BEATS` | input beats accepted |
| 0x048 | `FRAMES_OUT` | frames completed on the output |
| 0x050 | `FRAMES_DROPPED` | frames skipped before starting, as flagged in the header |
| 0x058 | `SATURATED_FRAMES` | frames sent with the `SATURATED` flag |

Why 64-bit: at 61.44 MSPS a 32-bit `INPUT_BEATS` wraps every 70 s.

Reading a 64-bit value as two 32-bit reads can tear: if the low word wraps
between the reads, the result is off by 2^32.  The RM has no holding
register: both words are live.  The service reads high, low, then high
again; if the two high reads match, the value is high:low, otherwise it
retries.  This works in any order and from any thread.  The static shell's
64-bit counters follow the same rule.

How these and the static counters cover SVC-08:

| SVC-08 counter | Source |
|---|---|
| input samples | `INPUT_BEATS`, plus the ingress gate's own count |
| output frames | `FRAMES_OUT` |
| dropped frames | `FRAMES_DROPPED` |
| overruns | static `INGRESS_DROPPED` |
| DMA errors | egress DMA driver and static `EGRESS_FRAMING_ERRORS` |
| switch failures, recoverable errors | kept by the service |

### Interrupts

One active-high, level-sensitive line per RM:

`irq = 1` whenever any bit of `IRQ_STATUS` AND `IRQ_ENABLE` is 1.

| Bit | Cause | Set when |
|---|---|---|
| 0 | `IDLE_REACHED` | `STATUS.IDLE` goes 0 -> 1 after a quiesce |
| 1 | `SELFTEST_DONE` | a self-test finishes, pass or fail |
| 2 | `ERROR` | `ERROR_CODE` becomes nonzero |
| 3 | `FRAMES_DROPPED` | the RM skips a frame |
| 15:4 | reserved | 0 |
| 31:16 | module-specific | defined with the module's extension |

- Frame arrival is not an RM interrupt: the egress DMA raises its own when a
  transfer completes
- Level, not edge: `uio_pdrv_genirq` masks the line when it fires and the
  service unmasks it after clearing `IRQ_STATUS`.  A cause that arrives in
  between keeps the line high, so it is never lost
- Before a switch the service writes 0 to `IRQ_ENABLE`, and the decoupler
  holds the line at 0 until the new RM is out of reset
- Every RM implements the line and the shell wires it to the PS, but the v1
  service keeps `IRQ_ENABLE` at 0 and polls `STATUS` and `IRQ_STATUS`.
  Moving the service to interrupts later needs no shell or RM change

### Extension window

- 0x100 is `EXT_VERSION`, RO: bits 15:8 major, 7:0 minor of the module's
  extension layout.  0 if `CAPABILITIES.EXTENSION` is 0
- 0x104 to 0xFFF belong to the module and are documented with it
- The common access rules apply, including OKAY on every address

### Module ID registry

| Code | Module |
|---|---|
| 0x0000 | invalid, never used |
| 0x0001 | `null-v1` |
| 0x0002 | `iq-record-v1` |
| 0x0003 | `spectrum-v1` |
| 0x0004 | `fm-v1` |

The `-v1` in a name is the module's major version, also in `MODULE_VERSION`.
A new module takes the next free code.

### null-v1 registers

| Item | Value |
|---|---|
| `MODULE_ID` | 0x0001 |
| `CAPABILITIES` | `channels_supported` = 3, `TIMER_FLUSH` = 1, `EXTENSION` = 1 |
| `MODULE_VERSION` | 0x010000 (1.0.0) |
| `EXT_VERSION` | 0x0100 (1.0) |
| Self-test | builds one `TEST_U64` payload internally and signs it; below |

Extension registers:

| Offset | Name | Access | Reset | Valid | Contents |
|---|---|---|---|---|---|
| 0x104 | `FRAME_PERIOD_US` | RW | 100000 | 1 to 2^32 - 1 | microseconds between frame starts |
| 0x108 | `PAYLOAD_WORDS` | RW | 508 | 1 to 8188 | bits 15:0: `TEST_U64` words per frame; bits 31:16 reserved |

- `FRAME_BYTES` = 32 + 8 x `PAYLOAD_WORDS`: 4096 at reset, 65536 at the
  maximum
- A value outside the valid range at `RUN` 0 -> 1 gives `ERROR_CODE` 0x0001
  and the module stays idle
- Both are sampled at `RUN` 0 -> 1; a write while running takes effect at the
  next start

Self-test:

- generates 256 `TEST_U64` words with `sequence` = 0xA5A55A5A through the
  same word generator the output uses
- folds them into a 32-bit multiple-input signature register (MISR): each
  step shifts the signature left by one, XORs in 0x04C11DB7 if the bit shifted
  out was 1, then XORs in the high and low halves of the word
- seed 0xFFFFFFFF, expected `SELFTEST_SIGNATURE` 0xD8E44FA1
- takes 258 `rm_clk` cycles, about 2.6 us

Source: `hw/ip/null_v1/null_v1.v`; test bench `hw/ip/null_v1/tb/null_v1_tb.sv`.

## Register map decisions

Settled 2026-11-12.

| Decision | Choice | Alternative rejected, and why |
|---|---|---|
| Notification | interrupt line wired in shell and RM; v1 service polls | full interrupts in v1: more Phase 1 risk for no v1 gain.  No line at all: adding it later forces a shell rebuild |
| Decoupled response | OKAY, reads return 0xFFFFFFFF, writes dropped, access counted | SLVERR: a write error arrives late on Zynq as an imprecise abort, which can take down the kernel and break DFX-11.  Reads of 0: look like valid values |
| Reset | static `rm_resetn` only | a `SOFT_RESET` bit as well: no gain over `RUN` plus `rm_resetn`, and useless when the RM is wedged |
| 64-bit counters | service reads high, low, high and retries | low-read latch in every RM: hardware in each module plus a read-order rule |
| Window | 64 KiB in the shell, 4 KiB defined by ABI 1.0 | 4 KiB in the shell: growth later forces a shell rebuild.  64 KiB in the ABI: modules would own space they do not need |

## Stream decisions

Settled 2026-10-13.

| Decision | Choice | Alternative rejected, and why |
|---|---|---|
| RM clock | 100 MHz `FCLK_CLK0` | 200 MHz `FCLK_CLK1`: more cycles per sample but 5 ns timing inside the partition, while the static design closes by only 0.29 ns.  ADC clock: varies with sample rate and can stop when the radio is reconfigured |
| Input channels | both channels in every beat | one channel per beat: narrower, but using RX2 later would break the ABI |
| Input tap | tee after `util_wfifo` | replacing the IIO path: saves a DMA but breaks IIO and `make smoke` during and after a switch |
| Framing | fixed `FRAME_BYTES`, partly filled frames allowed | variable frames ended by `tlast`: needs `axi_dmac`'s early-`tlast` behavior confirmed, and sparse output batches better anyway |
| Metadata | in-band header | separate metadata stream: needs a second DMA, and one lost header mispairs every later frame |

Revisiting a decision is a rebuild, not a redesign: every partial bitstream is
already tied to one static build, so a new clock or width means rebuilding the
static design and its RMs, as any static change does.

Known costs:

- `iq-record-v1` output carries a header in every frame, so the service strips
  headers when writing a capture file.  Large frames keep this cheap
- the RM clock is fixed for the whole static build.  A later dual-channel RM
  above 50 MSPS, or heavier DSP, would need a new static revision with a
  faster clock
