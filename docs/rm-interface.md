# Reconfigurable module stream interface

Draft ABI 1.0 for the input and output streams of every reconfigurable module
(RM), proposing the values that RM-01 and RM-02 in `requirements.md` leave TBD.

Status: accepted 2026-10-13, not yet implemented.  RM-01 and RM-02 in
`requirements.md` point here; the decisions are listed at the end.  The
control register map (RM-03, RM-04) is a separate document.

## Facts this draft rests on

Read from the running board on 2026-10-10 and from `hw/plutosky/`:

| Fact | Value | Source |
|---|---|---|
| ADC sample format | `le:S12/16>>0`: 12-bit two's complement, sign extended to 16 bits | IIO `scan_elements/in_voltage0_type` |
| ADC channels | 4 lanes, scan order I0, Q0, I1, Q1 (two complex RX channels) | IIO scan indexes, `util_ad9361_adc_fifo` |
| Sample rate range | 2.083 to 61.44 MSPS per channel | `in_voltage_sampling_frequency_available` |
| ADC-side clock | interface clock, varies with sample rate: about 123 MHz at 30.72 MSPS in 2R2T | `hardware-design.md` |
| Fixed fabric clocks | `FCLK_CLK0` 100 MHz (`sys_cpu_clk`), `FCLK_CLK1` 200 MHz (fixed for `IDELAYCTRL`) | `system_ps_bd.tcl` |
| Existing capture path | `util_wfifo` -> `util_cpack2` -> `axi_ad9361_adc_dma`, 64-bit | `system_datapath_bd.tcl` |

## Placement in the static design

```mermaid
flowchart LR
    ADC[axi_ad9361 ADC] --> WF[util_wfifo]
    WF --> CP[util_cpack2] --> D1[adc DMA, IIO]
    WF --> CDC[ingress CDC FIFO] --> IG[ingress gate]
    IG -->|RM input, ABI 1.0| RM[reconfigurable partition]
    RM -->|RM output, ABI 1.0| EG[egress gate] --> D2[egress DMA]
```

- The ingress path is a tee after `util_wfifo`.  The existing IIO capture path
  stays as it is, so IIO, `make smoke` and the radio keep working whatever is
  loaded in the partition (DFX-11)
- The CDC FIFO moves samples from the variable ADC clock to the fixed RM
  clock, so no RM timing depends on the sample rate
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
2. completes the DMA transfer in progress with zero beats up to
   `FRAME_BYTES`, so the DMA never waits on a partial transfer.  The zero
   `magic` marks that buffer invalid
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
| 5 | u8 | `abi_minor` | 0 |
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
| 0x0003 | `SPEC_U16` | u16 power per bin, fixed-point scale set by `spectrum-v1` | `spectrum-v1` |
| 0x0004 | `AUDIO_S16` | s16 mono audio sample | `nbfm-v1` |

New codes take the next free number and bump `abi_minor`.

## null-v1 under this ABI

| Item | Behavior |
|---|---|
| Input | holds `s_axis_tready` high and counts accepted beats; discards the data |
| Output | `TEST_U64` frames; payload word `k` is `(sequence << 32) or k` |
| `input_samples_per_frame` | 0: frames are produced on a timer, not from input |
| Check | the service checks every word, the `sequence` progression and the input beat count against the ingress gate counters |

## Decisions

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
