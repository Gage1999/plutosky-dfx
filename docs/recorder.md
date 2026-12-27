# Recorder

Raw IQ recording: from the static capture path into board memory, and out
to the laptop as a SigMF download while it runs.

Status: reviewed 2026-11-30 (Phase 4 step B2); the user took every
recommendation, L1 to L7.  Built in step B3: the memory layout and the
capture counters (on the board since 2026-12-01, release `5d97d075`), and
the service and mock (2026-12-01, `sw/service/capture.c`,
`hw_board_capture.c`, `hw_fake.c`; API 1.5), checked on the board
2026-12-01 ("Verification, step B3"); the recorder card in the UI, step B4
(`ui.md`, "Recorder card").  The capture
path it stands on was measured in step B1 (`verification.md`, "Capture
path measurements"), and the radio's range in "Radio limits measurements".

## What it does

| Requirement | What the recorder does |
|---|---|
| IQ-02 | the operator starts a recording, stops it, and the browser saves it as it arrives |
| IQ-03 | two files: the samples (`.sigmf-data`) and the metadata (`.sigmf-meta`) |
| IQ-04 | board memory buffers what the link cannot take yet; when the buffer is full the recording ends there, marked as ended early, never with a gap |
| IQ-05 | one recording at a time, held on the board only while it streams |
| IQ-06 | RX1, the whole band, at the radio's sample rate, as 16-bit I and Q, whatever decoder is loaded |
| IQ-07 | the recorder is in the static design, so a decoder switch does not touch it |

- Any sample rate the radio takes, 2.083 to 61.44 MSPS.  Above 30.72 MSPS
  the radio flags the setting as unguaranteed (RAD-07); the recorder works
  the same
- The samples are the ADC's 12 bits, sign-extended to 16 by the ADI core:
  -2048 to 2047.  They are written as they arrive, so the scale is in the
  metadata, not applied to the data

## Data path

```
AD9363 -> axi_ad9361 -> util_wfifo -> util_cpack2 -> axi_dmac (HP1)
       -> 64 DMA blocks in the kernel's DMA pool
       -> the service maps the blocks and sends them over HTTP, unchanged
```

The ring is made of the DMA blocks themselves.  Nothing copies the
samples on the board: B1 measured a copy at 54 % of a core at 30.72 MSPS
and short of 61.44 MSPS.

| Item | Value | Why |
|---|---|---|
| Blocks | 64 of 8 MiB: a 512 MiB ring | 64 is the kernel's limit per buffer (`industrialio-buffer-dma.c`) |
| Block time | 1.0 s at 2.083 MSPS, 68 ms at 30.72, 34 ms at 61.44 | 8 MiB holds 2097152 samples |
| Channels | RX1 I and Q | RX2 is not recorded (G3) |
| Kernel interface | the IIO buffer's block ioctls: allocate, map, enqueue, dequeue | the same blocks libiio uses, without libiio, as the rest of the service |

How a block moves:

1. The service enqueues every block, then enables the buffer: the DMA
   starts filling them in order
2. The capture thread waits for a filled block and appends it to the send
   list
3. The connection that downloads the recording sends each block, then
   enqueues it again for the DMA
4. When the link keeps up, a few blocks are ever full at once.  When it
   does not, the filled blocks pile up and the free ones run out

The DMA driver starts its next block from its interrupt handler
(`dma-axi-dmac.c`), so the hardware is refilled within microseconds
whatever the threads are doing.  Samples are lost only when no free block
is queued at all, or when memory cannot take them fast enough ("Lost
samples").

The capture thread runs at real-time priority, as the B1 probe did:
without it, network load stalled a normal thread for up to 240 ms.  It
never waits on the hardware thread, which is busy for about 90 ms during a
partial load.

Three threads share one recording:

| Thread | Does |
|---|---|
| The web thread of the `POST` | reads the radio on the hardware thread, allocates the ring, answers |
| The recording's own thread | waits for the download; then, at real-time priority, takes filled blocks, reads the counters after each and publishes the blocks to the sender; decides the end; stops the DMA, waits for the sender, frees the ring and writes the metadata |
| The web thread of the download | sends each published block, then hands it back to the DMA |

A block is published only after a counter snapshot taken once it was full,
so a gap inside it is known, and the file cut, before any of it is sent.

## Board memory

Decided with the user 2026-11-30.  The pool must be one piece in one
memory zone, which today's 3 GB / 1 GB split does not allow at this size.

| Change | Where | From | To |
|---|---|---|---|
| Address split | kernel config | `CONFIG_VMSPLIT_3G`: 768 MiB low memory, 256 MiB high | `CONFIG_VMSPLIT_2G`: all 1 GiB low memory |
| DMA pool size | kernel config | `CONFIG_CMA_SIZE_MBYTES=256` | `640` |
| Spectrum frame region | device tree | 0x2FE00000 | 0x17E00000 |
| Module test frame region | device tree | 0x2FF00000 | 0x17F00000 |
| U-Boot's limit for the ramdisk and device tree | `uEnv.txt`, `initrd_high` and `fdt_high` | 0x20000000 | 0x17E00000 |

The result:

| Physical range | Size | Use |
|---|---|---|
| 0x00000000 to 0x17DFFFFF | 382 MiB | the kernel, its own memory, and where U-Boot leaves the ramdisk and device tree |
| 0x17E00000 to 0x17EFFFFF | 1 MiB | spectrum rows, `no-map` |
| 0x17F00000 to 0x17FFFFFF | 1 MiB | module test frames, `no-map` |
| 0x18000000 to 0x3FFFFFFF | 640 MiB | DMA pool, placed at the top by the kernel |

- The pool lends its pages to programs while no recording holds them, so
  between recordings it is not lost memory
- The service and `make shell-test` read the two regions' addresses from
  the running system, so only the device tree names them
- 640 MiB is the 512 MiB ring plus 128 MiB for the pool's other users:
  the TX buffer and the development tools' captures

## The ring's life

| Event | What happens |
|---|---|
| Recording created | the ring is allocated from the pool: the kernel first moves out any program pages it lent there |
| Recording ends | the buffer is disabled and the ring freed back to the pool |

Allocating per recording keeps the memory usable between recordings.  B3
measures how long the allocation takes with the pool's pages lent out, and
whether it ever fails; if it is slow or unreliable, the ring is allocated
once at service start instead (L4).

First measurement, 2026-11-30, with the B1 probe rather than the service:
setting up and tearing down an IIO buffer costs about 2.8 ms per MiB, so
about 1.4 s for 64 x 8 MiB with the pool idle.  With 250 MB of `/tmp`
pages lent into the pool, the first setup took 1.3 s longer while the
kernel moved them out; later ones were back to 1.4 s.  It never failed in
8 tries.  The user accepted a start 1.5 to 3 s after the request, so the
ring stays per recording; the service's own measurement in B3 confirms it.

## How a recording ends

| End | When | Last sample |
|---|---|---|
| `stopped` | the operator stops it | the end of the block being filled: at most one block more, 1.0 s at 2.083 MSPS |
| `limit` | the requested length is reached | exactly the requested sample: the last block is cut when sent |
| `buffer_full` | 4 or fewer free blocks are left for the DMA | the last complete block; the one being filled is dropped |
| `samples_lost` | the capture counters show a gap | the last sample before the gap |
| `client_closed` | the download is cancelled or the connection drops | whatever was sent |
| `not_downloaded` | no download started within 10 s of creating the recording | none |
| `fault` | a DMA or kernel error | the last complete block before it |

`buffer_full`, `samples_lost`, `client_closed` and `fault` set
`ended_early`.  After the capture stops, the service keeps sending what
the ring holds, then closes the download.

- `stopped`: the capture ends when the block being filled at the `DELETE`
  is full
- `samples_lost`: the capture goes on until the gap has ended and the block
  holding it is full, or for 2.5 s, so `lost_samples` counts the whole gap
  and the samples before it are kept.  The file still ends at the gap
- `lost_samples` is the refused count at the first counter reading that
  shows the DMA taking samples again.  The counters keep counting after
  that, so a later reading would add any second gap.  A second gap that
  begins before that reading is counted with the first: the capture thread
  reads the counters at least every 20 ms, and a no-block gap can only
  come back after a whole block is filled, 34 ms at 61.44 MSPS
- A download that ends before the whole file was sent is `client_closed`,
  whatever stopped the capture

The reserve of 4 blocks gives the capture thread 136 ms at 61.44 MSPS to
stop the DMA before the queue runs dry.  It leaves 59 blocks, 472 MiB, to
fill: one block is being filled when the capture stops.

## How long a recording can run

While the link takes the samples as fast as they come, a recording has no
length limit.  Above that the ring fills at the difference.  With the
24 MB/s B1 measured on the USB link while capturing:

| Sample rate | Data rate | Ring full after | Sending a full ring takes |
|---|---|---|---|
| 2.083 MSPS | 8.3 MB/s | never | |
| 4 MSPS | 16.0 MB/s | never | |
| 7.68 MSPS | 30.7 MB/s | about 74 s | about 21 s |
| 15.36 MSPS | 61.4 MB/s | about 13 s | about 21 s |
| 30.72 MSPS | 122.9 MB/s | about 5.0 s | about 21 s |
| 61.44 MSPS | 245.8 MB/s | about 2.2 s | about 21 s |

No link speed is built in (NET-08): these are what this link gives.  The UI
estimates the time left from the throughput it sees during the recording.

## Lost samples

Samples can only be refused at one place: the input of `axi_dmac`.
Before it, `util_cpack2` cannot refuse a sample, and `util_wfifo`, the
clock crossing, is built to read faster than it is written
(`util_wfifo.v`).  The DMA refuses a sample for one of two reasons:

- it has no block to write into.  It fills a block to its end and starts
  the next one fresh, so this gap falls between two blocks
- it has a block, but memory takes the samples too slowly and its FIFO is
  full.  This gap can fall inside a block

### Capture counters in the static design

`capture_counters` (`hw/ip/capture/capture_counters.v`), beside the
`util_cpack2` to `axi_dmac` connection, read by the service.  It counts
64-bit beats: with RX1 alone a beat is 2 samples.  The DMA's
`fifo_wr_overflow` marks a refused beat.  A refusal is the memory side's
when the DMA's `fifo_wr_xfer_req` shows a transfer in progress or its burst
memory is full (`dest_diag_level_bursts`, enabled for this): across a block
boundary a backed-up DMA drops its transfer flag while it waits, so the flag
alone would call that "no block".

| Counter | Counts |
|---|---|
| Accepted | 64-bit: beats the DMA wrote to memory |
| Refused, no block | 64-bit: beats refused with no transfer in progress and the burst memory not full |
| Refused, memory | 64-bit: beats refused with a transfer in progress or the burst memory full |
| Gap at | latched: the accepted count at the first refused beat that follows an accepted one, after arming |

- The service reads the accepted count and arms the latch while the DMA is
  idle, just before it enables the buffer.  Every sample accepted after
  that is in the recording, in order, so a recording's sample N is
  accepted sample base + N
- A gap is then exact: it follows recording sample (gap at - base), and
  its length is the two dropped counts at the first reading after it ended
- When the recording stops, the DMA refuses samples again.  The service
  reads the counters before it disables the buffer, so that is not taken
  for a gap
- The hardware sees every sample, so position and length need no timing
  guesses.  A static rebuild, release and flash carry it, with the memory
  changes above
- Each counter exists twice: running since configuration, and for the
  armed window only.  ARM clears the window; DISARM freezes it
- `make sim` checks it against ADI's own `axi_dmac_transfer`, every
  offered beat carrying its index, so the words in memory show which beats
  were refused (`hw/ip/capture/tb/capture_counters_tb.sv`): a clean run, a
  DMA with no transfer, memory stalled across a block boundary, and beats
  refused before the first transfer, which are not a gap

Registers, 4 KiB at 0x44A50000, UIO `capture-counters`.  Every counter
register reads the last snapshot, not the live counters:

| Offset | Name | Access | Meaning |
|---|---|---|---|
| 0x00 | MAGIC | R | 0x544E4350, "PCNT" |
| 0x04 | VERSION | R | 0x00000100 |
| 0x08 | CONTROL | W | bit 0 SNAPSHOT, bit 1 ARM, bit 2 DISARM; each takes a snapshot.  Dropped while BUSY |
| 0x0C | STATUS | R | bit 0 BUSY; bits 8 to 11 the snapshot's ARMED, STARTED, GAP_SEEN, GAP_MEMORY; bits 16 to 31 snapshots taken |
| 0x10, 0x14 | ACCEPTED | R | low and high words |
| 0x18, 0x1C | REFUSED_NO_BLOCK | R | |
| 0x20, 0x24 | REFUSED_MEMORY | R | |
| 0x28, 0x2C | WIN_ACCEPTED | R | since ARM |
| 0x30, 0x34 | WIN_REFUSED_NO_BLOCK | R | since the window's first accepted beat |
| 0x38, 0x3C | WIN_REFUSED_MEMORY | R | since the window's first accepted beat |
| 0x40, 0x44 | WIN_GAP_AT | R | valid when GAP_SEEN |

- To read: wait for BUSY to clear, write CONTROL, wait for BUSY to clear
  and the snapshot count to move, then read.  A snapshot takes a few
  cycles of each clock
- GAP_MEMORY is the cause over a gap's first 16 cycles: the burst memory
  level crosses two clocks and arrives a few cycles after the first refusal
- With no IIO buffer enabled the packer keeps offering beats, so
  REFUSED_NO_BLOCK grows while nothing captures: about 15 M beats per
  second at 30.72 MSPS.  Only the window counts matter to a recording

On the board, 2026-12-01, release `5d97d075`: the B1 probe captured the
counting pattern at 30.72 MSPS with 4 blocks of 262144 samples and was
stopped for 0.3 s to force a gap.  The counters put the gap at sample
49283072, where the probe found the pattern's first jump (block 188), and
gave its length as 7286564 samples, which matches the jump modulo the
pattern's period of 1048574; cause no block.  Words written plus words
refused matched the elapsed time at the sample rate.

### Kernel patch: reconsidered

The kernel patch was chosen before the counters had a design.  Worked
through, it adds nothing the counters do not give, and it cannot place a
gap on its own:

- The ADI core's overflow flag is one bit for the whole capture, so the
  kernel only learns that some sample was refused since it last looked
- Looking when a block completes is ambiguous: a gap that has just begun
  after that block, because no next block was queued, sets the same flag
  as a gap before it
- The driver clears the flag on every block submit
  (`cf_axi_adc_core.c`), so no other reader can rely on it either

Decided at review (L1): the counters alone, no kernel patch.  This
reverses the earlier choice of the patch.

### The cause of a gap

The two refused counters say whether the memory side held the DMA back;
the service adds whether it had free blocks queued with the kernel at that
point, from its own count of blocks handed back and blocks received.

| `loss_cause` | Meaning | Signature |
|---|---|---|
| `ring_exhausted` | the service held every block: the stop at 4 free blocks came too late | refused with no block, none queued by the service |
| `refill_late` | free blocks were queued, but the driver did not give the DMA its next one in time | refused with no block, blocks queued by the service |
| `memory_slow` | memory took the samples too slowly | refused with a transfer in progress or the burst memory full |

If both dropped counters moved, the cause is the one with the larger
count, and the metadata keeps both counts.

A gap with no block falls on a block boundary: after k blocks, at sample
k x 2097152.  The blocks queued then are the 64 queued at the start, plus
those handed back before the kth block was taken from the kernel, less the
k filled.  The time the kth block was taken stands for the gap's start:
the capture thread takes a block within a millisecond or so of it filling.

### What the counters cannot see

A bit error on the LVDS pins changes a sample's value without losing it.
The counters count samples, not their values, and the AD9363's PRBS cannot
run during a recording because it replaces the radio's data.  The evidence
that recorded samples are exact is the radio limits test
(`verification.md`): PN9 bit exact at every rate, and for 15 minutes at
61.44 MSPS.

### On a gap

The recording ends at the last sample before the gap, marked
`samples_lost`, with the number lost and the cause in the metadata (IQ-04,
IQ-08, and the acceptance limit of 0 samples lost inside a recording); L2.  With exact
counters a later version could instead continue and mark each gap in the
metadata, as SigMF allows with a new capture segment.

## API

API 1.5: everything here is added; nothing is removed or renamed.
`capabilities.captures` becomes `true`.

| Request | Does |
|---|---|
| `POST /api/v1/captures` | creates a recording and allocates its ring.  It starts when its download starts |
| `GET /api/v1/captures/{id}/data` | the samples, streamed as the `.sigmf-data` download.  Starting this request starts the recording |
| `DELETE /api/v1/captures/{id}` | stops it; the download continues until the ring is sent |
| `GET /api/v1/captures/{id}` | the capture object |
| `GET /api/v1/captures/{id}/meta` | the `.sigmf-meta` download, once the recording is done |

Only the latest recording is kept.  Its metadata stays until the next
`POST`.

### POST /api/v1/captures

```json
{
  "client_time": "2026-11-30T21:20:05.123Z",
  "max_samples": 0,
  "description": "FM band, roof antenna"
}
```

| Field | Rule |
|---|---|
| `client_time` | optional; the laptop's UTC time as ISO 8601.  The board has no clock (it reads 1970), so this is the only source of the recording's date |
| `max_samples` | optional; 0 or absent: until stopped |
| `description` | optional; up to 200 printable characters, stored in the metadata only.  Never a path (SVC-06) |

Answers 201 with `{"capture": <capture object>}`.  Errors as in
`api.md`, plus:

| Status | `code` | When |
|---|---|---|
| 409 | `busy` | a recording is armed, recording or draining |
| 500 | `hardware_error` | the DMA pool could not supply the ring |

### The capture object

```json
{
  "capture_id": 3,
  "state": "recording",
  "file_name": "plutosky-20261130T212005Z-98MHz-7.68Msps",
  "data_url": "/api/v1/captures/3/data",
  "meta_url": "/api/v1/captures/3/meta",
  "center_frequency_hz": 97999998,
  "sample_rate_sps": 7680000,
  "max_samples": 0,
  "samples": 230686720,
  "sent_bytes": 901775360,
  "ring_bytes": 536870912,
  "ring_used_bytes": 16777216,
  "ring_setup_ms": 1396,
  "lost_samples": 0,
  "loss_cause": null,
  "ended_early": false,
  "end_reason": null
}
```

| `state` | Meaning |
|---|---|
| `armed` | created; waiting up to 10 s for the download to start |
| `recording` | the DMA is filling the ring |
| `draining` | the capture has stopped; the rest of the ring is being sent |
| `done` | finished; `end_reason` says why |

- `samples` counts samples captured into the ring, `sent_bytes` bytes
  handed to the connection, `ring_used_bytes` what is captured but not
  yet sent
- `ring_setup_ms` is how long the `POST` took to allocate and map the ring
- `loss_cause` is `null` unless samples were lost: then `ring_exhausted`,
  `refill_late` or `memory_slow`
- `file_name` has no extension; the data and metadata add theirs.  Without
  `client_time` it is `plutosky-capture-<capture_id>`

### The downloads

| | Data | Metadata |
|---|---|---|
| Content type | `application/octet-stream` | `application/json` |
| Length | chunked: unknown until the recording ends | known |
| File name | `Content-Disposition: attachment`, `<file_name>.sigmf-data` | `<file_name>.sigmf-meta` |
| Errors | 409 `wrong_state` unless `armed`; 409 `busy` for a second connection | 409 `wrong_state` until `done` |

The browser's own download manager writes the data to disk as it arrives.
When the data download ends, the UI fetches the metadata.

### Other requests while recording

| Request | While a recording is armed, recording or draining |
|---|---|
| `PUT /api/v1/radio` | refused, 409 `wrong_state`: the metadata holds one frequency, rate and bandwidth for the whole file (L3) |
| `POST /api/v1/mode` | allowed: a decoder switch does not touch the recording (IQ-07) |
| `PUT /api/v1/spectrum`, `PUT /api/v1/stream` | allowed |

### Status and events

- The status object gains `capture`: the capture object, or `null` before
  the first recording
- A new WebSocket event `capture`, sent at each state change, carries the
  capture object; the once-a-second `status` event includes it too

## Metadata

SigMF 1.0, one capture segment.  Fields under `plutosky:` are ours, named
in `core:extensions`.

```json
{
  "global": {
    "core:datatype": "ci16_le",
    "core:sample_rate": 7680000,
    "core:version": "1.0.0",
    "core:num_channels": 1,
    "core:hw": "PlutoSky: AD9363 RX1, xc7z020",
    "core:recorder": "plutosky-service d9b9344",
    "core:description": "FM band, roof antenna",
    "core:extensions": [{"name": "plutosky", "version": "1.0.0", "optional": true}],
    "plutosky:full_scale": 2048,
    "plutosky:rf_bandwidth_hz": 7000000,
    "plutosky:gain_mode": "slow_attack",
    "plutosky:gain_db_start": 71,
    "plutosky:gain_db_end": 64,
    "plutosky:static_commit": "d9b93444",
    "plutosky:module_start": "null-v1",
    "plutosky:module_end": "spectrum-v1",
    "plutosky:module_switches": 2,
    "plutosky:samples": 230686720,
    "plutosky:lost_samples": 0,
    "plutosky:loss_cause": null,
    "plutosky:lost_at_sample": null,
    "plutosky:dropped_no_block": 0,
    "plutosky:dropped_block_in_progress": 0,
    "plutosky:ended_early": false,
    "plutosky:end_reason": "stopped",
    "plutosky:time_source": "laptop clock at POST, plus the time to the first sample"
  },
  "captures": [
    {"core:sample_start": 0, "core:frequency": 97999998, "core:datetime": "2026-11-30T21:20:05.141Z"}
  ],
  "annotations": []
}
```

- `core:datetime` is `client_time` plus the board's own elapsed time from
  the `POST` to the first sample.  Absent without `client_time`
- With automatic gain the gain changes during the file and is not
  recorded per sample: only the values at the start and end.  B1's FM
  recording clipped at its strongest moments under `slow_attack`; manual
  gain gives a faithful level
- The modules are named for context only: raw IQ comes from the static
  capture path and never passes through a module, so a module's build
  does not describe it.  A recording of a module's output, such as a
  narrow slice, would carry that module's profile, version and build ID
- No checksum of the data in v1: the board would read every sample a
  second time to compute one

## Mock backend

The mock records the counting pattern (I in the low 12 bits, Q in the next
12) at the radio's rate, in real time, so the contract test can check
every sample.  The source counts every sample it offers, taken or not, as
the board's loopback does, so a gap shows as a jump in the count.

| Setting | Effect |
|---|---|
| `PLUTOSKY_FAKE_CAPTURE_BLOCK_BYTES` | the mock's block size in place of 8 MiB; the contract test uses 256 KiB, a 16 MiB ring |
| `PLUTOSKY_FAKE_FAULTS=capture_alloc:<n>` | the nth ring cannot be allocated: 500 `hardware_error` |
| `PLUTOSKY_FAKE_FAULTS=capture_gap:<n>` | 4096 samples refused with no block before the nth block the DMA starts, though blocks are queued: `refill_late` |
| `PLUTOSKY_FAKE_FAULTS=capture_memory:<n>` | 4096 samples refused for slow memory in the middle of the nth block: `memory_slow` |

`buffer_full` needs nothing from the mock: the test's client stops reading,
so the sent blocks stop coming back.

## Verification, step B3

Results, 2026-12-01, static `5d97d075`, service `50d48e3` with the step 4
changes.  The board tests are `make recorder-test` and
`make recorder-gap-test` (`verification.md`, "Recorder board test").

| Check | Result |
|---|---|
| Boot with the new memory layout | step 1: the kernel log shows the 640 MiB pool at 0x18000000; `make smoke`, `make shell-test`, `make spectrum-test` and `make exit-test` pass |
| `make svc-test`, mock | 277 checks pass; the capture checks are listed in `verification.md`, "Service contract test" |
| `make ui-test`, mock | passes with API 1.5 |
| `make svc-board-test`, board | every check passes, the capture checks among them |
| The loopback count recorded at each rate, every sample checked on the host | 0 errors from 2.083 to 61.44 MSPS, none lost; `limit` to 15.36 MSPS, `buffer_full` from 23.04 MSPS |
| Decoder switches (IQ-07) | 100 during a 4 MSPS recording, 16 during a 30.72 MSPS recording before its ring filled: 0 errors, none lost; the metadata counts every switch |
| A forced gap: a test build that never stops at the reserve, so the ring runs out | the file ends at sample 165675008, where the counters place the gap; 3605758 lost, which equals the jump in the count modulo its period; cause `ring_exhausted` |
| `refill_late` | not provoked, below |
| `memory_slow` | in simulation: the `capture_counters` bench stalls the DMA's memory side across a block boundary and checks the counts against the words in memory (`make sim`) |
| Ring allocation | 1392 to 1395 ms over 10 tries idle; with 250 MB of tmpfs lent into the pool, 1392 ms, the first 2430 ms.  Every try allocated: L4 stands |
| CPU and memory while recording (PRF-05) | board 18 to 54 % of both cores, the service 14 to 36 % of one, mostly sending; lowest MemAvailable 448 MiB |

A `refill_late` gap needs free blocks queued with the kernel while the DMA
has none.  The driver gives the DMA its next transfer from the completion
interrupt, and the DMA holds a few transfers ahead, each 34 ms at 61.44
MSPS, so the interrupt would have to be held off for several blocks.  No
test here can do that without changing the kernel; the mock covers the
service's side of it.

## Decided at review

All by the user, 2026-11-30, as recommended.

| # | Call | Options | Decision | Why |
|---|---|---|---|---|
| L1 | Loss detection | capture counters only; or counters plus the kernel patch | counters only | the counters give position and length exactly; the patch cannot place a gap and adds a kernel change to keep |
| L2 | On a gap | end the recording at the gap; or continue and mark each gap | end at the gap | IQ-04 and the acceptance limit say so; continuing can come later on the same counters |
| L3 | Radio change while recording | refuse until stopped; end the recording; or allow frequency and gain as new segments | refuse | one setting per file keeps the metadata exact; a retune's settling samples would sit inside the file otherwise |
| L4 | Ring allocation | per recording; or at service start | per recording, unless B3 finds it slow or unreliable | memory stays usable between recordings; B3 measures it |
| L5 | When a recording starts | when its download starts; or at the `POST` | at the download | no samples are taken before someone receives them; an abandoned `POST` costs nothing |
| L6 | Recording date | the laptop's clock sent with the `POST`; or none | the laptop's clock | the board has no clock; SigMF tools show the date |
| L7 | Description field | optional text in the metadata; or none | optional, 200 characters | a file found later says what it was |
| L8 | Cause of a loss | reported; or not | reported: `ring_exhausted`, `refill_late` or `memory_slow`, from a split dropped counter and the service's block count | each cause has a different fix: the stop margin, interrupt handling, or memory traffic |

## Decided earlier

| Decision | Choice | When |
|---|---|---|
| Recorder placement | static capture path, raw IQ of the whole band | 2026-11-16 |
| Transport | streamed download, 512 MiB board buffer, 16-bit samples, USB for now | 2026-11-16 |
| File format | SigMF, two files: a tar archive cannot be streamed, since its header holds the size | 2026-11-30, A7 review |
| Ring | zero-copy, DMA blocks in a 640 MiB pool, the two 1 MiB regions moved below it | 2026-11-30 |
| Address split | 2 GB / 2 GB, pool size in the kernel config | 2026-11-30 |
| Lost samples | exact position and length | 2026-11-30 |
| 61.44 MSPS | a real target, measured | 2026-11-30 |
