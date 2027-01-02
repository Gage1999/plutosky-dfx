# PlutoSky measurements

Dated results of the checks in [`verification.md`](verification.md): what was
measured, on which build, and what it read.

A result holds for the build it names.  The acceptance limits are in
[`requirements.md`](requirements.md).

## What each phase records

With a baseline before any optimization (PRF-01):

- RF configuration and actual IIO sample rate and bandwidth
- FPGA utilization, timing slack, RP Pblock utilization, partial bitstream size
  and load time
- input samples, output frames, dropped frames, DMA errors, switch failures
- browser frame rate, waterfall latency, audio underruns, CPU and memory use
- share of the samples the spectrum uses
- recording rate, buffer fill, samples lost, file checksum
- static, RM and overlay manifest hashes and kernel build identifier

## Long run measurements

### 8 hours, recorder, 2027-01-01

`make recorder-long-run LONG_RUN_MINUTES=480`, the loopback count at 4 MSPS,
release `38f11e5`.  Every sample checked on the build host, every limit met.

| Check | Result |
|---|---|
| end | at its limit: 115200 M samples, 28800.00 s of signal, in 28800.1 s |
| samples lost, count breaks | 0, 0 |
| most of the 512 MiB ring in use, read once a minute | 8 MiB |
| download | 460.8 GB at 16.0 MB/s |
| USB link on the build host | 0 receive errors, 0 disconnects |
| board CPU, service CPU | 40 % of both cores, 21 % of one |
| service resident memory | 1.3 MiB |
| lowest MemAvailable, CmaFree | 444 MiB, 122 MiB |

### 8 hours, FM and spectrum, 2026-12-31

FM and spectrum, `make long-run LONG_RUN_MINUTES=480`, `fm-v1` at 99.9 MHz,
release `1ed4d8d`.  Every limit met.

| Check | Result | Limit |
|---|---|---|
| loss on the board, module and spectrum | 0 | 0 |
| spectrum rows reaching the page | 287998 of 287998 | at most 0.1 % short |
| audio frames reaching the page | 720001, none skipped | none skipped |
| audio underruns | 0 in 480 min | 1 per hour |
| spectrum latency at 16 FFTs per row | median 65, 22 to 113 ms | median 100, worst 250 ms |
| spectrum latency at the default averaging | median 116, 17 to 210 ms | worst 250 ms |
| audio latency | median 151, 113 to 165 ms | median 200, worst 250 ms |

One stream epoch and one spectrum epoch throughout; the service's longest frame
wait 10.7 ms.

### 1 hour, 2026-12-04

Static `f75aeb4d`, service `445156a`.  One hour each.  Every limit met.

FM and spectrum, `make long-run`, `fm-v1` at 99.9 MHz:

| Check | Result | Limit |
|---|---|---|
| loss on the board, module and spectrum | 0 | 0 |
| spectrum rows reaching the page | 35999 of 35999 | at most 0.1 % short |
| audio frames reaching the page | 89999, none skipped | none skipped |
| audio underruns | 0 in 60 min | 1 per hour |
| spectrum latency at 16 FFTs per row, 10 min run | median 69, 10 to 112 ms | median 100, worst 250 ms |
| spectrum latency at the default averaging, 10 min run | median 119, 20 to 188 ms | worst 250 ms |
| audio latency, two 10 min runs | median 158, 127 to 178 ms; median 129, 124 to 173 ms | median 200, worst 250 ms |

- One stream epoch and one spectrum epoch throughout.  The audio queue
  stayed at 92 to 107 ms against its 100 ms target, the play rate within
  +-0.016 % of 48 kHz; the service's longest frame wait 10.7 ms
- The latencies come from 10 min runs the same day, after two faults in
  the test were fixed.  The audio readings ran back to back, so a reading
  could see the last one's muted frames still queued; and the spectrum
  steps were a fixed 500 ms apart, which sampled one point of the row
  period.  The hour read 77 to 97 ms at 16 FFTs and 88 to 253 ms for the
  audio.  Every other limit was met in both 10 min runs: 6000 of 6000
  rows, 15000 audio frames, no underrun, no loss
- 40 steps per spectrum check, 23 audio readings per run.  The two audio
  medians differ by 29 ms, cause not measured

Recorder, `make recorder-long-run`, the loopback count at 4 MSPS:

| Check | Result |
|---|---|
| end | at its limit: 14400 M samples, 3600.00 s of signal, in 3600.3 s |
| samples lost, count breaks | 0, 0 |
| download | 57.6 GB at 16.0 MB/s |
| board CPU, service CPU | 35 % of both cores, 20 % of one |
| service resident memory | 2.9 MiB |
| lowest MemAvailable, CmaFree | 441 MiB, 121 MiB |

## Laptop run

By hand, 2026-12-31, on an Ubuntu 26.04 laptop with Chrome 159 and nothing else
installed, release `1ed4d8d`, `fm-v1` playing a broadcast station.  Closes
UI-01, NET-01, NET-05 and the Phase 2 exit criterion.

| Path | Result |
|---|---|
| through the build host: `ssh -L 8080:192.168.2.1:80 <build-host>` | the page loads, settings apply, status stays live, audio plays |
| the dev server through `ssh -L 5173:127.0.0.1:5173 <build-host>`, with `UI_BACKEND=board` | a click on the spectrum changes the station, a typed center frequency applies, audio plays |
| directly: the board's OTG cable in the laptop, which also powers the board | address by DHCP, no gateway, so the laptop keeps its own default route; the page opens at `http://192.168.2.1/` and `http://pluto.local/`; tuning, audio and volume work |

Listening, on the laptop with the board connected directly:

- 30 minutes of playback: 0 underruns, no loss on the board, clean sound
- A center frequency change and "Reduce interference": no click or noise
- A gain change gave slight scratches.  The service changed the radio before
  its 5 ms fade was over; fixed in `4beebf9`, and clean when heard again the
  same day through the build host

## Failed switch measurements

`make failed-switch-test`, 2026-12-04, static `f75aeb4d`, service built from
`445156a`: the four `broken-overlay` cases and `broken-partial` passed.

| Case | Stages | Back under epoch |
|---|---|---|
| from `null-v1` | STOP_INGRESS, DRAIN, QUIESCED, LOAD_RM, APPLY_OVERLAY, ROLLBACK | 3 |
| from `spectrum-v1` | the same | 6 |
| from `fm-v1` | the same | 9 |
| from `null-v1` during a recording | the same | 12; 201 MB recorded, none lost |

- Each error read `APPLY_OVERLAY`, `load_failed`, "the kernel did not
  apply the module's overlay; the FPGA manager reports no error".  The
  first run read "the partial bitstream could not be loaded: Input/output
  error", which blamed the bitstream; the service now tells the two apart
  by which of its checks failed, and the test checks the wording.  Second
  run: the same stages and epochs, the recording 193 MB, none lost
- `broken-partial` from `null-v1`, with `--partial`, 11 s in all: the
  kernel reported the load as done ("writing broken_partial_partial.bit.bin
  to Xilinx Zynq FPGA Manager", no error; the FPGA manager's state stayed
  `operating`).  The partition still held `null-v1`, so the identity check
  caught it: PROBE_AND_SELF_TEST, `identity_mismatch`, "the module reports
  ID 1, interface 1.0, build f75aeb4d; the manifest has 1, 1.0, 08a514b2".
  The rollback loaded `null-v1` and it ran under epoch 3: the configuration
  logic took the next bitstream after the ID error, with no power cycle
- So the kernel does not report a bitstream the configuration logic
  refused.  The identity check is what stops such a switch; reloading the
  module that already runs would not be caught, and would leave it running

2027-01-01, `make failed-switch-test FAILED_SWITCH_ARGS=--partial` on release
`38f11e5`, its service built again from `616fcbf`, with `broken-checksum` added:
all four cases pass, in 48 s with the deploys.

| Case | Failed at | Afterwards |
|---|---|---|
| `broken-partial` from `null-v1` | `PROBE_AND_SELF_TEST`, `identity_mismatch` | `null-v1` back |
| `broken-checksum` from `null-v1` | `APPLY_OVERLAY`, `load_failed` | `null-v1` back |
| `broken-checksum` from `fm-v1` | the same | `fm-v1` back at its station |
| `broken-checksum` from `null-v1` during a recording | the same | `null-v1` back; 562 MB recorded, none lost |

- The kernel does report a wrong checksum, 2.6 to 2.7 s after the load began;
  a switch that fails this way is rolled back about 3 s after the request
- `broken-checksum` was loaded seven times in all, with no power cycle, and
  `make smoke` passes after them
- The signal in a recording over one of these loads, 4.2 s at 4 MSPS: mean power
  -11.1 dB before, -11.2 dB during and -11.0 dB after, no repeated samples, no
  offset

Not covered: frames that are really damaged.  They could harm the FPGA, so the
test changes only the checksum.

One failed switch provoked by hand on 2026-11-15, on the kernel with
`sw/linux/patches/`: a second manifest entry whose overlay names a label that
does not exist, so its apply fails.

| Check on the board | Result |
|---|---|
| the failing overlay written to a spare configfs slot | refused, `status` reads `unapplied`, `rmdir` succeeds, no kernel fault, a further slot can be made and removed |
| `POST /api/v1/mode` for that entry | fails at `APPLY_OVERLAY`; `null-v1` is restored and streaming, `ACTIVE`, `restored` names it, `switch_failures` up by one |
| `null-v1` overlay applied by hand with the manager's `flags` at 0 | loads as a partial image, static design untouched |

## Audio during a download

2026-12-31, `fm-v1` at 99.9 MHz while a 30.72 MSPS recording downloads at 24.5
to 25.1 MB/s.  Lateness is the arrival of an audio frame on the host against
the frames' own 40 ms clock; the browser's queue starts at 100 ms.  Downloads
of 14 s, except the release's first five, which took 20 s:

| Service | Runs | Median in a run | Worst in a run |
|---|---|---|---|
| release `467f2a1` | 10 | 14 to 27 ms, taken in 5 | 58 to 175 ms |
| audio threads kept on CPU 1 | 3 | 12 ms | 20 to 24 ms |
| the same with `tcp_nodelay` | 3 | 6 ms | 10 ms |
| release `12d1aa3`, which has both (`make fm-audio-test`) | 1 | not taken | 13 ms |
| `tcp_nodelay` alone | 3 | 7 to 20 ms | 44 to 150 ms |

- With no download: at most 2 ms, in every version
- Pings during the downloads took at most 19 ms, and no packet was sent twice
- Timed inside the service in two more runs: frames were at most 20 ms late at
  the sender, one write took up to 71 ms, and frames queued behind it for up
  to 116 ms
- Why, and what the service does about it:
  [`device-service.md`](device-service.md#layers), "Layers"

## Service crash measurements

2026-12-31, release `467f2a1`, the service killed with `SIGKILL` and left to
the boot script ([`device-service.md`](device-service.md#start-at-boot)).
`make crash-test` repeats it
([`verification.md`](verification.md#crash-test)):

| Killed while | Had run for | Answers again after |
|---|---|---|
| idle, `null-v1` and the spectrum streaming | over 1 min | 1.3 s |
| `fm-v1` playing | 11 s | 10.2 s |
| recording at 4 MSPS | 15 s | 10.6 s |
| recording at 30.72 MSPS | 9 s | 10.4 s |

After every restart:

- `null-v1` and the spectrum stream with no dropped frame and no DMA error
- The recorder's memory is free again, and the kernel log has no new error

`fm-v1`, loaded again after the idle, playing and last recording cases, sends
4 s of audio frames without a gap.

2027-01-01, a service that loads its module again after a crash and a boot
script that ends a hung one, both run from the board's memory on release
`12d1aa3` (`make crash-test`):

| Ended while | Had run for | Answers again after | Loaded then |
|---|---|---|---|
| `fm-v1` playing | 63 s | 1.3 s | `fm-v1` |
| `fm-v1` playing, again at once | 9 s | 10.2 s | `null-v1` |
| idle | 4 s | 10.2 s | `null-v1` |
| recording at 4 MSPS | 8 s | 10.3 s | `null-v1` |
| recording at 30.72 MSPS | 8 s | 10.4 s | `null-v1` |
| `fm-v1` playing, frozen with `SIGSTOP` | 62 s | 28.9 s | `fm-v1` |

- Release `38f11e5` on the SD card, which has both: the same times within 0.1 s
- `fm-v1` comes back at its station with the radio's settings unchanged, and
  sends 4 s of audio frames without a gap
- In headless Chromium the sound went on by itself 3.0 to 3.6 s after the
  kill, with no underrun counted; one run

With no card, and with the manifest cut in half, the service runs in
`DEGRADED` and names the reason; the page loads and the spectrum runs.  Both
were made in the board's memory, with the card left as it was.

## Power cut and lost client measurements

2026-12-31, release `467f2a1`, on the board.

Power cut by pulling the cable, once each.  After the start-up cuts the board
was started and checked once:

| Cut while | Result |
|---|---|
| idle; playing `fm-v1`; recording at 4 MSPS; loading modules in turn | starts by itself |
| playing nothing, cable put straight back | starts by itself |
| starting: boot menu, kernel loaded, kernel, start scripts, module load | starts by itself the next time |

After each of these starts:

- `null-v1` and the spectrum run with no error and the start-up radio settings
- The page answers 2 to 3 s after the network shows up on the host, except
  after the idle cut, which was made on the weak port in
  [`bring-up-log.md`](bring-up-log.md#2026-12-31-usb-network-frozen-after-a-cold-boot-automatic-recovery)
- All 16 files on the SD card have the same SHA-256 as before

Network cable pulled, with the board still powered by the DEBUG cable:

| Pulled while | Out for | Result |
|---|---|---|
| recording at 4 MSPS | 4.8 s | the recording goes on, no sample lost |
| recording at 4 MSPS | 24.8 s | ended as `client_closed` 9 to 13 s after the pull, its memory free |
| loading modules in turn | 11.7 s | the load in progress finishes, no error |
| playing `fm-v1` in a browser | 10.1 s | the page connects again and the sound comes back about 2 s later |

Browser killed with `SIGKILL`, and requests cut short; `make
lost-client-test` repeats these
([`verification.md`](verification.md#lost-client-test)):

| Case | Result |
|---|---|
| playing `fm-v1` | the page's connection is gone in 0.1 s, the decoder runs on |
| recording at 4 MSPS | ended as `client_closed` in 0.5 s, its memory free |
| loading a module, killed 0 to 250 ms after it began, 4 times | the load finishes, no error |
| 5 half-sent requests held open | others are answered in 4 ms; the service closes the 5 within 30 s |
| module request cut off halfway | nothing is loaded |
| client gone before the reply to a module request | the load finishes |

The service did not restart in any cable, browser or request case.

## Interrupted flash measurements

2026-12-31, release `12d1aa3` flashed over itself and interrupted, on the
board.  A reset here is an immediate restart of the board with nothing written
out first (`reboot -n -f`):

| Interrupted by | While |
|---|---|
| Ctrl-C; the tool killed, with and without a reboot after it | uploading the kernel |
| a reset | uploading the kernel |
| a reset | writing the uploaded files out to the card |
| a reset, twice | renaming `BOOT.bin` |
| a reset | renaming a module file |

Each time:

- All 16 files of the release on the card have the right SHA-256
- The board starts the release by itself, with no error.  After one kill it was
  left running, to run `make flash` again at once
- `make flash`, run again, repairs the card: the 16 files and nothing else

After the reset while writing out, 6 of the 12 `.new` files on the card could
not be read, and `make flash` first failed on them in its snapshot.  It leaves
them out and deletes them since then.

2027-01-01, a real power cut: the board's only cable pulled by hand while the
flash code of `make flash` wrote releases `12d1aa3` and `38f11e5` in turn.  Each cut
was aimed at another step.  Old is the release that was on the card, new the one
being written:

| Power lost while | On the card afterwards | The board starts |
|---|---|---|
| uploading `uEnv.txt` | the old release, nothing of the new one | as usual |
| writing the uploaded files out | the old release; 3 of the 7 `.new` files cannot be read | as usual |
| reading the uploaded files back | the old release and all 16 `.new` files | as usual |
| renaming `null_v1_partial.bit.bin` | 2 files new, 6 old | `DEGRADED` |
| renaming `authorized_keys` | 6 files new, 2 old | `DEGRADED` |
| renaming `BOOT.bin` | 6 files new, 2 old | `DEGRADED` |

The other 8 files are the same in both releases.  Each time:

- No file of either release is damaged or missing
- The board starts by itself.  With files of both releases it refuses modules
  built for the other static design and says so; the service and SSH run
- The next flash repairs the card: the 16 files of one release and nothing else

Before and after the six cuts `fsck.vfat` counts the same clusters in use, so no
space is lost.

Not covered: a cut while the card itself moves data internally, which cannot be
aimed at.

## Damaged file measurements

2027-01-01, release `38f11e5`, by hand.  The files the board starts from were not
touched.

Files damaged on the SD card, then a reboot:

| Damaged | After the start |
|---|---|
| `fm_v1_partial.bit.bin`, 4 KB of zeros in the middle | `null-v1` as usual; `fm-v1` is refused for its hash, `spectrum-v1` loads |
| `null_v1_partial.bit.bin`, cut in half | `DEGRADED`, the reason names the file; `fm-v1` loads and runs |
| `null_v1.dtbo` and `manifest.json`, all zeros | the same; the bundle's commit is not reported |
| `dfx-manifest.json`, all zeros | `DEGRADED`, the reason names the manifest; no module is listed |

Unreadable files, in a FAT32 image in the board's memory that the start script
reads instead of the card:

| Broken | After the start |
|---|---|
| cluster chain of `fm_v1_partial.bit.bin`, from its middle on | `null-v1` as usual; `fm-v1` is refused for its hash |
| cluster chain of `null_v1_partial.bit.bin` | `DEGRADED`, the reason names the file; `fm-v1` loads and runs |
| cluster chain of `dfx-manifest.json` | `DEGRADED`, the reason names the manifest |
| directory erased, or its chain pointing to itself | `DEGRADED`, the reason names the manifest; the start does not hang |
| boot sector and FAT header erased | the same |

Each time the page loads, the service does not restart, and the kernel logs no
fault.  The radio and the spectrum work in every card case, and with the manifest
or the file system gone.  In `DEGRADED` the page shows one line of advice
([`ui.md`](ui.md)).

With its files put back, the card holds the 16 files of the release again and the
board starts as usual.

Not covered: a card that stops answering while it is read, and damage to the
files the board starts from (`BOOT.bin`, `uEnv.txt`, kernel, device tree, root
filesystem), which need the card written again.

## Recorder measurements

`make recorder-test` and `make recorder-gap-test`, 2026-12-01, static
`5d97d075`, service `50d48e3` with this step's changes.  Every check passed.

| Sample rate | End | Samples (signal) | Recording | Download | Board CPU | Service CPU |
|---|---|---|---|---|---|---|
| 2.083 MSPS | limit | 20.8 M (10.0 s) | 10.1 s | 8.0 MB/s | 18 % | 14 % |
| 4 MSPS | limit | 40.0 M (10.0 s) | 10.3 s | 15.2 MB/s | 36 % | 21 % |
| 7.68 MSPS | limit | 76.8 M (10.0 s) | 10.1 s | 23.8 MB/s | 54 % | 32 % |
| 15.36 MSPS | limit | 153.6 M (10.0 s) | 10.1 s | 24.4 MB/s | 54 % | 29 % |
| 23.04 MSPS | buffer_full | 165.7 M (7.19 s) | 7.2 s | 24.5 MB/s | 50 % | 36 % |
| 30.72 MSPS | buffer_full | 151.0 M (4.92 s) | 4.7 s | 24.5 MB/s | 48 % | 31 % |
| 61.44 MSPS | buffer_full | 136.3 M (2.22 s) | 2.1 s | 24.3 MB/s | 52 % | 30 % |

- Board CPU is the share of both cores, service CPU the share of one, both
  while the capture ran.  Most of the service's share is sending: about
  1.2 % of a core per MB/s
- Every sample matched the count: 744 M samples (2.98 GB) in the sweep,
  260 M more in the switch recordings.  61.44 MSPS, which the copy of the capture path test could not keep up
  with, records cleanly: the ring is filled by the DMA alone
- Service resident memory 1.3 MiB.  Lowest MemAvailable while recording
  448 MiB, of which 122 MiB is the pool's unused part, which only movable
  pages can use
- Decoder switches: 100 in a 27 s recording at 4 MSPS, median 264 ms each;
  16 at 30.72 MSPS before the ring filled.  No sample lost in either
- Ring setup: idle 1392 to 1395 ms over 10.  With 250 MB lent into the
  pool (CmaFree 387 MiB): 1392 ms, except the first at 2430 ms, which moved
  the lent pages out
- Forced gap at 30.72 MSPS: the ring ran out at sample 165675008, 79 blocks
  in (5.39 s); 3605758 samples lost (117 ms), cause `ring_exhausted`; the
  count jumped by 460036, which is 3605758 modulo 1048574

## Radio limits measurements

`make radio-limits`, 2026-11-30, release `d9b93444`, device tree
compatible `adi,ad9361`.  Every counted check passed.

Data interface, PN9 bit exact on all four lanes for 10 s at every rate:

| Sample rate | Delay settings passing | Skew window | Driver's setting to the window edges |
|---|---|---|---|
| 2.083 to 15.36 MSPS | 165 of 256 | 18 steps | 3 and 14 |
| 30.72 MSPS | 157 | 14 | 2 and 11 |
| 40 MSPS | 134 | 10 | 2 and 7 |
| 50 MSPS | 99 | 6 | 2 and 3 |
| 56 MSPS | 86 | 5 | 2 and 2 |
| 61.44 MSPS | 80 | 4 | 2 and 1 |

- The window narrows as the bit time falls: 4.07 ns at 30.72 MSPS, 2.03 ns
  at 61.44 MSPS (2R2T LVDS, data clock 4 x the sample rate)
- The driver chose its setting at boot (register 0x006 = 0x01) to pass at
  25, 40 and 61.44 MSPS; at 61.44 MSPS one step of skew separates it from
  the failing edge

Tuning: 71 of 71 points locked and read back, no driver errors, each in
under 0.03 s: 6 of 6 from 70 to 300 MHz, 43 of 43 from 325 MHz to 3.8 GHz,
22 of 22 from 3.9 to 6 GHz.

Soak, 900 s at 61.44 MSPS and 56 MHz: PN9 clean in 30 of 30 intervals;
AD9363 28.9 C before, 30.7 to 31.6 C throughout, flat for the last 300 s
(the sensor reads in steps of about 0.9 C); Zynq 54.6 C before, peak 56.8 C;
the DMA kept 61.44 MSPS, longest block hold 0.3 ms.

Passband at 61.44 MSPS, level against the band centre in dB:

| Setting | 5 MHz | 10 MHz | 15 MHz | 20 MHz | 25 MHz | 30 MHz | -1 dB width | -3 dB width |
|---|---|---|---|---|---|---|---|---|
| 20 MHz | -0.4 | -2.6 | -8.8 | -15.6 | -14.5 | -12.1 | 15 MHz | 21 MHz |
| 30 MHz | -0.3 | -1.0 | -3.4 | -8.7 | -12.6 | -11.6 | 20.5 MHz | 28.5 MHz |
| 40 MHz | -0.2 | -0.2 | -0.9 | -2.6 | -6.4 | -9.2 | 32.5 MHz | 41 MHz |
| 50 MHz | -0.2 | -0.4 | -1.0 | -2.8 | -6.4 | -9.4 | 32 MHz | 40.5 MHz |
| 56 MHz | -0.2 | -0.3 | -0.6 | -1.3 | -3.2 | -5.8 | 39 MHz | 49 MHz |
| 56 MHz, 0 dB gain | 0.0 | +0.7 | +2.0 | +7.3 | +13.1 | +15.9 | | |

- The worst of the two sides at each offset; widths are between the -1 dB
  and -3 dB points, in 0.5 MHz steps; a repeat run agreed within one step
- At 70 dB the noise near DC is -69.2 dBFS per 15 kHz bin, 27 dB over the
  converter's own noise, which rises toward the band edges.  Past about
  25 MHz in the narrow settings the curve flattens on that floor, so the
  filter itself cuts deeper than the table shows there
- The analog filter is tuned by a divider of the 983.04 MHz BBPLL (AD9363
  register 0x1F8): 8, 6, 4, 4 and 3 for 20, 30, 40, 50 and 56 MHz.  40 and
  50 MHz land on the same divider, so on the same filter; the driver limits
  the baseband filter to 28 MHz, half of 56 MHz, so 3 is the widest

## Capture path measurements

`make capture-test` with 300 switches and 5-minute soaks at 30.72 and
23.04 MSPS, 2026-11-30, release `d9b93444`, default settings.  Every check
passed.  Copy CPU is the probe's share of one core.

| Sample rate | Into RAM | Copy CPU | Copy and send to the build host |
|---|---|---|---|
| 2.083 MSPS | 8.3 MB/s, lossless | 4 % | sends 8.0 MB/s, keeps up |
| 4 MSPS | 16.0 MB/s, lossless | 7 % | sends 15.4 MB/s, keeps up |
| 7.68 MSPS | 30.7 MB/s, lossless | 14 % | sends 22.8 MB/s; the ring grows, 154 MiB after 20 s |
| 15.36 MSPS | 61.4 MB/s, lossless | 26 % | sends 23.3 MB/s; 512 MiB ring full after 13.7 s |
| 23.04 MSPS | 92.2 MB/s, lossless | 40 % | sends 22.9 MB/s; full after 7.5 s |
| 30.72 MSPS | 122.9 MB/s, lossless | 54 % | sends 25.5 MB/s; full after 5.1 s |
| 61.44 MSPS | 245.8 MB/s, DMA alone lossless | 95 % | the copy loses samples: it tops out near 210 MB/s |

- Every sample sent was checked on the host and matched the count: up to
  839 MB in one run
- Soaks of 300 s, 0 pattern errors: 30.72 MSPS sending 11.3 MB/s, 23.04
  MSPS sending 20.2 MB/s, the board's two cores 51 % and 83 % busy
- 300 of 300 decoder switches in 78 s during a 30.72 MSPS copy: 0 pattern
  errors, longest block hold 33.6 ms
- The FM band: 99.9 MHz 36.6 dB over the quietest tenth of the channels,
  95.1 MHz 8.2 dB; the slow-attack AGC lets the strongest moments reach
  full scale

What the defaults rest on:

| Finding | Evidence |
|---|---|
| The ADC overflow flag cannot show loss in a capture: `cf_axi_adc_core.c` clears it on every block submit | a capture frozen for 1 s lost samples, and the flag read clear before and after |
| The DMA engine holds only a few transfers: this kernel feeds `axi_dmac` through its register queue, not scatter-gather, so its slack is a few blocks | 1 MiB blocks lost samples in 4 to 5 of 100 switches and in 3 of 3 sends at 23.04 MSPS; 4 MiB blocks did not |
| At normal priority network load starves the capture loop: CPU0 runs all network softirqs and tasklets beside the DMA interrupt | 2-minute soaks with 4 MiB x 8 blocks: 7 and 1 errors, longest hold 240 ms; real-time: 0 and 0, longest hold 36 ms; 4 MiB x 32 blocks: 398 errors at 30.72 MSPS |
| Reading DMA memory is slow: it is not cached | copy 54 % of a core at 30.72 MSPS; checking every sample on the board kept up with only 6.7 MSPS |
| Real-time capture costs the sender CPU when both cores are busy | soak at 30.72 MSPS sent 11.3 MB/s real-time against about 19 MB/s at normal priority |

## Phase 3 measurements

`make phase3-test` on 2026-11-16: service `f514716`, static build
`085d63bf`, 10 hours after boot, an antenna on RX1, radio at 2400 MHz and
30.72 MSPS.  100 of 100 switches completed, 217 of 217 pings answered, 306
new kernel lines with no fault.

| Measurement | to `null-v1` | to `spectrum-v1` |
|---|---|---|
| Partial `.bit.bin` | 479008 bytes | 809760 bytes |
| Switches timed | 50 | 50 |
| Switch time, request to `ACTIVE`, median | 0.153 s | 0.199 s |
| Switch time, range | 0.152 to 0.183 s | 0.197 to 0.235 s |
| Stream stopped, median | 0.086 s | 0.088 s |
| Stream stopped, range | 0.085 to 0.116 s | 0.085 to 0.123 s |
| `REQUEST`: hash check of the files, median | 67 ms | 112 ms |
| `LOAD_RM`: remove the previous module, median | 40 ms | 34 ms |
| `APPLY_OVERLAY`: partial load, median | 40 ms | 47 ms |
| `PROBE_AND_SELF_TEST`, median | 3 ms | 3 ms |
| `CONFIGURE`, median | 3 ms | 3 ms |
| Service CPU, one client, 10 frames/s | 1.9 % of one core | 1.8 % of one core |
| Service resident memory | 1324 kB | 1324 kB |

- `STOP_INGRESS`, `DRAIN` and `QUIESCED` took under 1 ms each
- `LOAD_RM` removes the module that was loaded before, so the 40 ms in the
  `null-v1` column is the removal of `spectrum-v1`
- The larger partial file costs 45 ms more to hash and 7 ms more to load
- Resident memory was 1324 kB before and after the 100 switches; the peak
  was the same
- CPU is of one of the two cores, at the default 10 rows or frames per
  second with one client.  Higher row rates and more clients were not
  measured
- Browser frame rate and waterfall latency: "Browser measurements"

## Browser measurements

`make ui-perf` on 2026-11-16, with the module `spectrum-v1`: service `f514716`
on the board, Chromium 159 headless
with software drawing on the build host (Xeon X3430, 4 cores), page of
1280 x 1000, an antenna on RX1.  Headless Chromium draws 60 frames per
second with no display attached.

Colors following the floor, the default:

| Bins | Rows/s | Frames/s | Longest frame | Frames over 25 ms | Row handling, median (longest) |
|---|---|---|---|---|---|
| 1024 | 10 | 60.0 | 16.8 ms | 0 | 1.8 ms (2.0 ms) |
| 4096 | 10 | 60.0 | 16.8 ms | 0 | 6.7 ms (7.2 ms) |
| 4096 | 20 | 60.0 | 16.8 ms | 0 | 6.7 ms (7.2 ms) |

The same, before the repaint of a new color range was spread over
animation frames (first run of the day, UI of `f514716`):

| Bins | Rows/s | Frames/s | Longest frame | Frames over 25 ms | Row handling, median (longest) |
|---|---|---|---|---|---|
| 1024 | 10 | 60.0 | 16.8 ms | 0 | 1.8 ms (20 ms) |
| 4096 | 10 | 58.0 | 83 ms | 8 of 580 | 6.7 ms (81 ms) |
| 4096 | 20 | 51.0 | 150 ms | 27 of 510 | 6.7 ms (151 ms) |

Colors at a fixed range:

| Bins | Rows/s | Frames/s | Longest frame | Frames over 25 ms | Row handling, median (longest) |
|---|---|---|---|---|---|
| 1024 | 10 | 60.0 | 16.8 ms | 0 | 1.6 ms (1.9 ms) |
| 4096 | 10 | 60.0 | 16.8 ms | 0 | 6.0 ms (11 ms) |
| 4096 | 20 | 60.0 | 16.8 ms | 0 | 6.0 ms (6.6 ms) |

Gain step to waterfall, 1024 bins, 40 steps, time from the request:

| Rows/s | Colors | To row arrival, median (range) | To animation frame, median (range) |
|---|---|---|---|
| 10 | following | 53 ms (14 to 103) | 70 ms (30 to 124) |
| 20 | following | 28 ms (8 to 61) | 45 ms (23 to 78) |
| 10 | fixed | 60 ms (10 to 102) | 69 ms (21 to 112) |
| 20 | fixed | 37 ms (6 to 56) | 42 ms (11 to 61) |

- No step was missed in any run
- The path itself takes 10 to 20 ms from the radio to the screen.  The rest
  of the latency is the wait for the next row: up to 100 ms at 10 rows per
  second, up to 50 ms at 20
- The long frames of the earlier run came from the color range that
  follows the floor: when the floor moved, the page repainted all 256 kept
  rows at once, which at 4096 bins is about a million pixels and took 80 to
  150 ms.  The repaint is now spread over animation frames, and no frame
  is late
- The frame rate runs do not force a floor move; they rely on the antenna
  signal moving it, as it did in the earlier run.  The gain steps do force
  one, at 1024 bins
- The service sends one client at most 20 frames per second, so 20 rows
  per second is the fastest the page can be given
- Not measured: a browser with a display and a GPU, and a laptop

## Test runs

Browser test (`make ui-test`, `make ui-board-test`):

- Run on 2026-12-21 with the tuning checks, service `2ba0039` on the
  board: all checks passed on the mock, and on the board through the dev
  server starting from No decoder
- Run on 2026-12-01 against the mock and the board (service
  `0946c24`, static `5d97d075`): all checks passed
- Run on 2026-11-26 against the mock (three runs) and the board,
  service of the working tree on static build `f2c0d908`: all checks passed
- Run on 2026-11-16 with the mode and spectrum checks against the mock and
  the board: all checks passed
- Run on 2026-11-15 against the mock, the board, and the dev server proxying
  to each: all checks passed with the same bundle (UI-02)
- By hand on the board, 2026-12-01, a recording the link cannot keep up with:
  at 30.72 MSPS the card showed the buffer filling and when it would be full,
  then `buffer_full` in amber with no sample missing

Phase 2 exit test (`make phase2-test`):

- Run on 2026-11-15, service and static build as flashed, 9 minutes after a
  power cycle: 7 of 7 steps passed; 3 switches at 0.16 to 0.17 s each

DFX exit test (`make exit-test`):

- Run on 2026-11-14, direct form, static build `085d63bf`: 3 loads, ping
  17/17, 18/18 and 17/17, static state kept, smoke and shell test pass, no
  kernel fault
- Run on 2026-11-15, through the service, static build `085d63bf`: 20 loads at
  0.16 to 0.18 s each from request to `ACTIVE`, ping 4/4 in each, the damaged
  partial refused, static state kept, smoke and contract test pass, no kernel
  fault.  `DECOUPLED_ACCESSES` did not change, and the service's resident
  memory was 3344 kB afterwards

## Phase 1 measurements

Baseline for PRF-01, release build of commit `085d63b`, measured or read on
2026-11-14.  Nothing has been optimized.

| Measurement | Value |
|---|---|
| RF configuration | RX LO 2400 MHz, 30.72 MSPS, RF bandwidth 18 MHz, gain mode `slow_attack` |
| Sample rate seen by the shell | 30.8 M beats per second over 2 s, hand timed, 2026-11-12 build |
| Whole design | 13567 of 53200 LUTs (25.5 %), 22732 of 106400 flip-flops (21.4 %), 9.5 of 140 block RAM tiles, 28 of 220 DSP blocks |
| Timing, static with `null-v1` | met, WNS +0.343 ns, WHS +0.029 ns |
| Partition with `null-v1` | 564 of 14000 LUTs (4.0 %), 785 of 28000 flip-flops (2.8 %), 0 of 40 block RAM tiles, 0 of 60 DSP blocks |
| Full bitstream | 2114380 bytes |
| `null-v1` partial `.bit.bin` | 479008 bytes, compressed |
| Partial load time | 0.05 to 0.06 s over 8 loads |
| Shell test | 8 frames out of 8, 21863155 input beats, none dropped, no framing error outside the `framing` step, no CDC overflow |
| Partial loads | 12 on 2026-11-14, none failed |
| Static bitstream SHA-256 | `ed1e6edd...` |
| `null-v1` partial SHA-256 | `1d157f9d...` |
| `null-v1` overlay SHA-256 | `127e2826...` |
| Kernel | `6.1.0-23073-gf3da30df6004` |

The full hashes are in `build/dfx/manifest.json`.  The utilization and
timing numbers are from `build/dfx/static/reports/`.

The load time is what `tools/load-rm.py` prints: the time the overlay apply
takes on the board, from `/proc/uptime`, so in steps of 10 ms.  It covers
programming the partition and probing the RM device, not the file copy
over SSH.

## DFX build measurements

DFX build of commit `879a4fa`, 2026-11-12, from a clean tree:

| Check | Result |
|---|---|
| DFX design rules, routed design | no errors; warnings and advisories only, all in ADI and Xilinx IP |
| Timing, static with `null-v1` | met, WNS +0.279 ns, WHS +0.022 ns |
| Static logic inside the partition | none (checked on the trial build with the same floorplan) |
| `make dfx-check` | timing met, WNS +0.279 ns, WHS +0.014 ns; `pr_verify`: compatible, 294 partition pins and 39653 static cells compared |
| `BUILD_ID` | the RM register reads 0x879A4FA4 on the board, the first 8 digits of the commit |
| Static build ID | `axi_sysid` on the board reports the commit, clean flag and commit time recorded in the manifest |
| Full bitstream on the board | `make smoke` and `make shell-test` pass |
| Manifest | static commit and clean flag, bitstream hash, `null-v1` ID 1, version 1.0.0, ABI 1.0, partial hash |
| Implementing the static design twice from one synthesized netlist (an earlier build) | identical configuration data; the two `.bit` files differ only in the time stamp in their header |

`spectrum-v1` and `fm-v1` have since passed the same `pr_verify` check, and a
second build host reproduced the static design from source
([`build.md`](build.md#second-build-host), "Second build host").  The manifest
hash covers the `.bit` file with the date in its header, so two identical builds
have different hashes.

## Static shell build checks

Done once on the 2026-11-12 build with the static shell and `null-v1`
instantiated directly, before the DFX flow, from the routed design and the
exported hardware description:

| Check | Result |
|---|---|
| Block design validation | no errors or critical warnings |
| Timing | met, WNS +0.279 ns, WHS +0.044 ns |
| Address map in `system.hwh` | the five shell addresses in [`static-shell.md`](static-shell.md), with the sizes given there |
| Interrupt wiring in the generated netlist | ps-11 egress DMA, ps-10 `shell_ctrl`, ps-9 RM |
| PS init code | `ps7_init.c` identical to the previous build, so the vendor FSBL still fits with HP0 enabled |
| `report_cdc` on `rm_ingress_cdc` | reset synchronizers recognized with `ASYNC_REG`; FIFO read path covered by the macro's max-delay constraint; nothing critical |
| Build ID ROM | commit hash, clean flag and commit time as expected in the build log |

Not checked: the design-wide `report_cdc` lists critical crossings between
`clk_fpga_0` and the ADC sample clock.  They were not compared against a
build without the shell, so it is not shown that all of them predate it.
