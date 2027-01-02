# PlutoSky verification

How a build and a booted board are checked: each check, how to run it and its
pass condition.  Dated results are in [`measurements.md`](measurements.md); the
mapping from these checks to requirements is in
[`requirements.md`](requirements.md).

## Build-time checks

| Check | Command | Pass condition |
|---|---|---|
| Pinned downloads | `make fetch` | every file matches its SHA-256 in `third_party/downloads.lock` |
| Device tree round trip | `make check-dts` | pristine decompilation recompiles to the vendor DTB byte for byte |
| Kernel config drift | `make check-defconfig` | `olddefconfig` + `savedefconfig` reproduces the committed defconfig |
| Boot header | `make boot` | `fsbl_length` is `0x18008`, checked by `tools/make-boot.sh` |
| Vivado build | `make bitstream` | no `^ERROR` lines in `hw/plutosky/plutosky_vivado.log`, `.bit` present, timing met |

Anchor the error grep with `^`: the Vivado log echoes script source that
contains the word ERROR.  Trust the `.bit` artifact over the exit code.

## On-board checks, weakest to strongest

A pass at step 2 with a failure at step 3 points at the DMA or packing IP; a
failure at step 2 points at LVDS timing or `ADC_INIT_DELAY`.

1. Everything probed:

        dmesg | grep -E 'ad9361|cf_axi'

   Want `AD936x Rev 0 successfully initialized` plus both `cf_axi_adc` and
   `cf_axi_dds`, with no `Calibration TIMEOUT` and no `deferred probe pending`.

2. Digital interface is bit exact.  Resolve devices by name, because the IIO
   index order changes with probe order:

        PHY=$(dirname $(grep -l '^ad9361-phy$'    /sys/bus/iio/devices/iio:device*/name))
        ADC=$(dirname $(grep -l '^cf-ad9361-lpc$' /sys/bus/iio/devices/iio:device*/name))
        echo 2 > /sys/kernel/debug/iio/$(basename $PHY)/bist_prbs
        cat /sys/kernel/debug/iio/$(basename $ADC)/pseudorandom_err_check > /dev/null
        cat /sys/kernel/debug/iio/$(basename $ADC)/pseudorandom_err_check
        echo 0 > /sys/kernel/debug/iio/$(basename $PHY)/bist_prbs

   Read twice; the first read clears latched errors.  `bist_prbs` is 0 for off,
   1 for TX injection, 2 for RX injection.  Want `In Sync : OK` on all four
   channels.

   Outside PRBS injection this attribute always reports
   `Out of Sync : PN Error`.  That is expected: `ad9361_conv.c` leaves the
   selector on `ADC_PN9` after digital tuning, and real I/Q does not match PN9.

3. Full datapath, DDS through the AD9363 internal loopback to DMA.  Set
   `loopback` to 1 on the phy, drive a tone from the DDS device, capture with
   `iio_readdev`, then clear `loopback`.  Interpret the capture as interleaved
   little-endian int16.  Want the tone at the requested frequency and
   amplitude.

The board has no `sftp-server`, and OpenSSH 9 `scp` uses SFTP by default, so
plain `scp` fails with `Connection closed`.  Use `scp -O` (legacy SCP
protocol), e.g. `scp -O <board>:/tmp/cap.bin .`, or
`ssh <board> 'cat /tmp/cap.bin' > cap.bin`.

Writing to a sysfs path that does not exist reports `Permission denied`, not
`No such file`, because sysfs will not create files.  A stale `iio:deviceN`
index is the usual cause.

## DFX kernel checks

    uname -a                          # build identity
    ls /sys/kernel/debug/fpga/fpga0/  # FPGA manager debugfs
    ls /sys/kernel/config/device-tree/overlays/
    ls /sys/class/fpga_region/

## Smoke test

`make smoke` (`tools/smoke-test.py`) runs on-board checks 1 to 3 and the DFX
kernel checks over SSH to `PLUTO_HOST`, and prints pass or fail per step.

| Step | Pass condition |
|---|---|
| `probe` | check 1 markers in dmesg, all four IIO devices present |
| `prbs` | check 2: `In Sync : OK` on all four channels |
| `loopback` | check 3: tone within 1 kHz of the DDS frequency, amplitude within 5 % of 0.25 FS, SNR at least 40 dB |
| `dfx` | `fpga0` debugfs, overlays directory and `region0` present |

| Exit status | Meaning |
|---|---|
| 0 | every step passed |
| 1 | at least one step failed |
| 2 | board not reachable over SSH |

Options, passed through `SMOKE_ARGS` when run from make:

- `--wait SECONDS`: retry SSH until the board answers, for use right after
  power-on
- `--log FILE`: append one JSON line per run with time, kernel, uptime and
  per-step results

Behavior and limits:

- the board needs only SSH, busybox and `iio_readdev`; the tone is analyzed
  on the host in plain Python
- `bist_prbs`, `loopback`, TX attenuation and the four TX1 DDS channels are
  saved before the run and restored afterwards, even when a step fails
- the TX1 DDS scales are the exception: every run ends with them at 0, and
  the `loopback` line notes when a tone was on before the run
- both TX outputs sit at 89.75 dB attenuation during the `loopback` step, so
  the test tone stays off the air
- loopback mode 1 is the AD9363 data port loop test, ahead of the analog TX
  path: it passes at full attenuation, verified 2026-10-04
- the `probe` step reads dmesg.  After many module switches the ring buffer
  has dropped the boot lines; the step then checks only that the four IIO
  devices are present, and its line says so.  Run it after a boot for the
  full check
- baseline on 2026-10-04: 2000157 Hz against a DDS readback of 2000186 Hz,
  0.250 FS, SNR 57 to 58 dB, about 19 s per run
- offline checks of the tone analysis: dropped samples give an SNR near 0 dB,
  swapped I/Q a negative frequency, sparse bit errors an SNR near 17 dB

Use it:

- after every `make bundle` deployed to the card, before relying on the new
  image
- for each boot of the ten-cold-boot run (PLT-04), with `--wait` and `--log`
- before and after any kernel, device tree or bitstream change, including
  every Phase 1 static shell build
- when the board behaves oddly, to separate LVDS (`prbs`) from DMA and
  packing (`loopback`) faults

Cold-boot run, one power cycle per iteration:

    make smoke SMOKE_ARGS="--wait 180 --log build/cold-boot.jsonl"

The `uptime_s` field in each record confirms the board really rebooted.

The board is powered from the DEBUG USB-C port, so a power cycle also drops
the console UART.  Log the console with a loop that reopens the port when it
returns, e.g. `picocom -q -b 115200 -g <log> <port>` restarted in a shell
loop; the first second of each boot, often the U-Boot banner, may be missed.

## Shell test

`make shell-test` (`tools/shell-test.py`) drives the static shell, `null-v1`
and the egress DMA over SSH to `PLUTO_HOST` with busybox `devmem`.  No kernel
driver is involved: the DMA writes into the `rm-egress-test` reserved-memory
region, whose address the script reads from the running device tree.

| Step | Pass condition |
|---|---|
| `identity` | shell `MAGIC`, `VERSION`, `RM_ABI` and the DMA identification as documented; after `RM_RESET` is released the RM's `MAGIC`, `ABI_VERSION`, `MODULE_ID`, `SCRATCH` read-back and self-test signature are correct |
| `frames` | 8 frames captured in the service start order; every header field and every payload word correct, `sequence` 0 to 7, `first_sample_index` rising, `DISCONTINUITY` on frame 1 only, the first after the ingress gate opens; `EGRESS_FRAMES` and `FRAMES_OUT` equal the frames sent; RM `INPUT_BEATS` equals the shell's `INGRESS_BEATS`; nothing dropped, no framing error, no CDC overflow; the RM reaches `IDLE` and `EGRESS_ACTIVE` clears in the stop order |
| `framing` | with `EGRESS_FRAME_BYTES` set to twice the RM's frame size: the DMA transfer still completes, the buffer holds the frame followed by zeros, `EGRESS_FRAMING_ERRORS` rises by 1, `EGRESS_FAULT` and the interrupt cause are set and `EGRESS_OPEN` reads 0 |

Exit status is as for the smoke test.  Options, passed through
`SHELL_TEST_ARGS` when run from make:

- `--frames N`: frames captured by `frames`, at most 15
- `--payload-words N`: `null-v1` `PAYLOAD_WORDS` for `frames`, to test
  another frame size

Behavior and limits:

- each buffer's first and last word are overwritten before a run, so frames
  left in memory by an earlier run cannot pass
- the capture loop runs on the board in one SSH session; it re-arms the DMA
  well inside the 100 ms between `null-v1` frames
- memory is read back one word per `devmem` call: about 1000 calls per
  4096-byte frame
- interrupts are not checked: no driver is bound, so only the status
  registers are read
- afterwards the DMA is disabled, both gates are closed and the RM is back
  in reset.  `STATUS.EGRESS_FAULT` stays set from the `framing` step until
  the egress gate is next opened

## DFX exit test

`make exit-test` (`tools/dfx-exit-test.py`) is the DFX-13 test.  It loads
`null-v1` as a partial image several times through the device service that
`make deploy` started or `make svc-attach` found, then runs the board checks.  The board must already
run the static build named in the manifest.

`make exit-test EXIT_TEST_DIRECT=1` is the Phase 1 form: the loads are made
by `tools/load-rm.py` with the service stopped, and the board checks are the
smoke test and the shell test.

| Step | Pass condition |
|---|---|
| `load N` | a mode request for `null-v1` ends in `ACTIVE` with the manifest's build ID, a new stream epoch with frames counted, and no new DMA, framing or switch error; a host ping every 0.2 s during the switch loses no reply.  Direct form: `load-rm` passes |
| `bad partial` | with one byte appended to the service's copy of the partial bitstream, a mode request is refused with 409 and the state does not change; the file is then put back (DFX-07).  Not in the direct form |
| `contract` | the service contract test passes against the board.  Direct form: `shell-test` instead |
| `static kept` | a random value written to the shell's `SCRATCH` before the first load reads back unchanged, the kernel boot ID is unchanged, and `INGRESS_BEATS` and `EGRESS_FRAMES` have not gone back.  A full PL load or a reboot would reset all three |
| `smoke` | `make smoke` passes: drivers, PRBS, DDS loopback through the IIO DMA |
| `shell-test` | direct form only: `make shell-test` passes: RM counters and the egress DMA |
| `kernel log` | no new kernel line reports an oops, bug, warning, error or timeout |

The kernel logs `OF: overlay: WARNING: memory leak will occur if overlay
removed` for each property the overlay adds to `rm-region`.  This is
expected for an overlay on a base-tree node and is not counted as a fault.

Options, passed through `EXIT_TEST_ARGS`: `--cycles N` partial loads, 3 by
default.  Exit status is as for the smoke test.

Limits:

- the full bitstream already holds the same `null-v1` build, so the RM
  registers cannot show the partition was rewritten.  The evidence is the
  manager reaching `operating` after a load with the partial flag, and the
  earlier failure mode: a load without the flag erased the PL
- the test provokes no failed load on the board.  Rollback is tested on the
  build host, and once by hand on the board; see the service contract test

## Service contract test

`make svc-test` builds the device service for the build host and checks it
against [`api.md`](api.md) with `tools/svc-contract-test.py`.  No board is
needed.

- the service runs with the fake hardware layer, AddressSanitizer and
  UndefinedBehaviorSanitizer, on a free local port
- inputs are the fixtures in `sw/service/test/fixtures/`: a DFX manifest with
  placeholder files for `null-v1` and `spectrum-v1`, and a one-page UI bundle
- a sanitizer report makes the service exit non-zero, which fails the test

| Group | Checks |
|---|---|
| `GET /api/v1/status` | every field in SVC-07 and counter in SVC-08 present with the right type; radio settings inside the reported limits; no transmit capability |
| `GET /api/v1/profiles` | name format, identity, `loadable` and `offered` flags, parameter schema; `null-v1` listed, offered and titled "No decoder"; `spectrum-v1`, where listed, not offered; the static spectrum's schema with `avg_auto` as a boolean; the loaded module is a listed profile |
| `PUT /api/v1/radio`, accepted | all six settings, one setting alone, an empty request; the reply and the next status reply both show the read-back (RAD-01, RAD-04) |
| `PUT /api/v1/radio`, flagged | frequency below and above the guaranteed range, bandwidth above 20 MHz, rate above 30.72 MSPS, bandwidth wider than the sample rate: accepted with a warning each; the lowest rate accepted without one (RAD-03, RAD-07) |
| `PUT /api/v1/radio`, adjusted | a frequency move into a band with a narrower gain range, with the gain held and with a gain in the request: the gain lands on the nearest allowed value with an `adjusted` warning, which the status reply does not repeat.  A rate below the RF bandwidth narrows it to the rate, higher rates widen it up to the one held before, each with an `adjusted` warning; a bandwidth set by hand is taken and a higher rate leaves it alone |
| `PUT /api/v1/radio`, rejected | each hard limit crossed by one, wrong types, unknown mode, unconnected port, a transmit setting, a filesystem path, bad JSON, an oversized body.  After each one the status reply must show the radio unchanged (RAD-02, RAD-05, SVC-06) |
| `PUT /api/v1/radio`, driver fault | mock only: the fake driver refuses one write partway; the reply is `hardware_error` and the earlier settings are back |
| Transmit | no transmit capability and no `tx_enabled` warning in status (RAD-05) |
| Stream | start and stop through `PUT /api/v1/stream`: state, epoch number, no frames while stopped, a repeated start changes nothing |
| WebSocket events | `hello` with the full status first; `epoch` describing the stream; `status` once a second; `stream_end` with the reason; a client joining mid-stream gets `hello`, then `epoch`, then `spectrum_epoch` (SVC-04) |
| WebSocket frames | header fields, epoch, rising sequence, payload length, and every payload word against the `TEST_U64` pattern (SVC-05) |
| Parameters | new values end the epoch and start the next with the new frame size; unknown names, wrong types and out-of-range values change nothing (SVC-06) |
| Rate limit | a module set to 200 frames/s reaches the client at about 20 per second, flagged `RATE_LIMITED` |
| Radio and stream | a sample-rate change ends the epoch with `radio_change` and starts the next |
| Overload | with 64 KiB frames, one client stops reading: the other keeps at least half its frame rate with intact payloads, `ws_frames_dropped` keeps rising, status requests answer within 1 s (SVC-09) |
| Memory under overload | host only: once the stalled client's queue is full, memory grows by less than a quarter of what buffering its frames would add |
| Client limit | a fifth WebSocket is refused with 409 |
| Errors | 404 for unknown paths, 405 for a wrong method, each with the common error body |
| Capture requests | 404 for an unknown or malformed capture ID and an unknown path below one, 405 for a wrong method; a POST with an unknown field, a client_time that is not UTC ISO 8601 or not a real day, a negative or fractional `max_samples`, a description over 200 characters or with a line break, a file name that is a path, empty, over 120 characters or holds a refused character, or a body that is not JSON is refused with the field named.  A file name taken is the download's |
| A recording, stopped | POST gives an armed capture whose file name carries the laptop time, frequency and rate; a second POST is `busy`, a radio change `wrong_state`, the metadata `wrong_state`; the download starts with the file name and a second one is `busy`; the capture records and counts while the download runs; after DELETE the download ends, the capture is done with `stopped`, the file holds every captured sample with none lost, and the `capture` events run armed, recording, draining, done.  The metadata is SigMF with the rate, frequency, sample count, end reason and description, and a date of the laptop time plus the wait for the download.  Mock only: every sample follows the counting pattern from 0 |
| Recording ends | `max_samples` ends the file at exactly that sample as `limit`; DELETE before the download ends as `stopped` with no samples, and its download is then `wrong_state`; no download for 10 s ends as `not_downloaded`; a closed download ends as `client_closed`.  Mock only: a client that stops reading ends as `buffer_full` with no gap in the count |
| Capture faults | mock only: a ring the pool cannot supply gives 500 `hardware_error` and the next POST works; an injected gap with no block before the third block ends the file at sample 131072 with 4096 lost, cause `refill_late`; slow memory in the middle of the second block ends it at sample 98304, cause `memory_slow`; the metadata places each and splits the dropped count |
| Static files | `/` serves `index.html`; a missing file gives 404; a path climbing out of the bundle is not served |
| Keeping the FM station in range | with `fm-v1` at 95.1 MHz, 3.84 MSPS is taken, the RF bandwidth narrows to it and the center moves to the quietest spot in range, with an `adjusted` warning each; 99.9 MHz is then tuned with a new center and no new epoch, and 95.1 MHz again together with a parameter that restarts the stream; RF bandwidths of 1 MHz and 200 kHz keep the station in range; a stream started after the radio went to 433 MHz and 5 MSPS brings it back to 4.8 MSPS and a center that reaches the station.  A center that would lose the station is refused |
| A different module | where `spectrum-v1` is installed: a switch from `null-v1`, the epoch and status of the new module, `SPEC_AVG_PEAK_U16` rows at about 10 per second with no peak below its average, an FFT size change to 4096, a size above the limit refused, and the switch back to `null-v1`.  Mock only: the fake's tone in bin N/8 at its exact value in both halves, and its burst in bin 3N/8 at its exact peak value |
| Static spectrum | where the static design has one: with `avg_auto` `avg_count` is the most FFTs per row that fit the row period, by the test's own copy of the rule, and the rows come at about 10 per second; without it `avg_count` takes any count, and `avg_log2` named alone sets `avg_count` to 0; identity and build ID against the booted static commit; with fixed averaging a `spectrum_epoch` event and type 2 rows at about 10 per second beside the module's frames; bad requests change nothing, including `avg_auto` that is not a boolean, `avg_log2` or `avg_count` while `avg_auto` is true and `avg_count` above 65535; an FFT size change, a stop and a start with parameters each end and start the right epochs; a sample-rate change starts a new epoch with the averaging chosen again for the new rate; a center-frequency change starts a new epoch with the new center; the module's stream is untouched by all of them |
| Static spectrum through a switch | rows keep one epoch and a rising sequence across a module switch.  On the board none may be lost; the mock's switch is stretched to 400 ms, so it may lose two |
| Static spectrum fails its self-test | mock only: state `FAILED` with the reason, requests refused with `wrong_state`, no rows, modules load and stream |

`make svc-board-test` runs the same script against the board, at the URL
`make deploy` recorded (BLD-11), or `make svc-attach` for the service the
root filesystem started at boot (PLT-09).  The service there uses the board hardware
layer, so the reply values come from the shell registers, the `axi_sysid`
ROM, the FPGA manager and the radio driver.

- a board with no module loaded since boot reports `"module": null`; the
  module checks are then printed as `skip`.  `--require-module` turns that
  into a failure
- to test with a module: `make load-rm RM=null_v1`, then `make deploy`
- the radio checks change the receive settings on the board and finish by
  putting back the ones they found
- the stream and mode checks stop, start and reload the module, and load
  `spectrum-v1` once; they end with `null-v1` running with default
  parameters, and take about a minute
- the mode checks cover the refusals (unknown profile, bad parameter, a path
  as a name), one switch followed event by event over the WebSocket, a
  second request and a status read during it, a stream request queued
  behind it, and a switch followed by polling status
- with `--spawn` the service is then started once more per injected fault,
  since only the fake hardware layer can make a load fail; see the table
  below
- WebSocket client counts are checked relative to the clients connected
  when the test starts, so an open UI page does not fail the test
- the memory check cannot run against the board, since the test only speaks
  HTTP.  Measured by hand on 2026-11-14 over SSH: with one stalled client and
  64 KiB frames for 90 s, the service's resident memory stayed at 3256 kB and
  it used about 8 % of one CPU core
- the static file checks run against the fixture page on the build host and
  against the real UI bundle on the board

Fault runs, build host only:

| Injected fault | Expected |
|---|---|
| the load fails | stops at `APPLY_OVERLAY`, then `ROLLBACK`; the module that ran before is back with the parameters it had, streaming under a new epoch, `ACTIVE`; the next request succeeds and the error stays on record (DFX-09) |
| the old module cannot be removed | the same, at `LOAD_RM` |
| wrong build ID after the load | the same, at `PROBE_AND_SELF_TEST`, `identity_mismatch` |
| self-test fails | the same, `self_test_failed` |
| the module refuses its configuration | the same, at `CONFIGURE` |
| the load and the restore of the prior module both fail | `null-v1` is started with its defaults, `ACTIVE`; the message names both failures |
| the load and both restores fail | `DEGRADED` with no module; the message is whole and gives a shared reason once; a later mode request leaves `DEGRADED` |
| a load the kernel cannot undo | `DEGRADED` with no module and no restore tried; a further request fails at `LOAD_RM` and says the board must be reset |
| the module does not go idle | the switch completes, `recoverable_errors` goes up by one |
| the default profile's load fails at start | `null-v1` started by the rollback, `ACTIVE`, the error reported |
| a load of 6.5 s | a stream request queued behind it is answered `busy` after 5 s and not applied |
| a load of 24 s | the status is answered while it runs, with 500 once it has run for 20 s, and again when it has ended |
| a different static design | no module loaded, every profile not loadable, mode requests refused |
| the partial bitstream changed on disk | the mode request is refused, the running stream is untouched |
| the default module's partial bitstream damaged before the start | `DEGRADED` with no module, the message names the hash; the other module loads (OPS-07) |
| the manifest truncated, empty, with an incomplete entry, or missing | the service runs in `DEGRADED` with an empty module list and the reason; the radio and the spectrum work (OPS-07) |

Each failed switch is also checked for one more `switch_failures` and for
`profile` and `restored` in the error.  In every `DEGRADED` case the test
also checks that the stream cannot be started (DFX-10).

The service is also killed and started again with `--resume-file`:

| Resume file | Expected |
|---|---|
| left by a service killed while `fm-v1` ran | `fm-v1` is loaded with its parameters, a station tuned later included |
| missing, empty, cut in half, for an unknown profile, without the station | `null-v1` is loaded, no error |

On the board the faults above cannot be injected.  Switches that fail there are
checked by "Failed switch on the board", and one was provoked by hand ("Failed
switch measurements" in
[`measurements.md`](measurements.md#failed-switch-measurements)).

The script proves the shape of the replies.  That the board values are the
right ones was checked by hand against `devmem` and sysfs reads on
2026-11-14: static commit, module identity, frame size, parameters, radio
settings and limits all matched.

## UI browser test

`make ui-test` loads the built UI in headless Chromium and drives it like a
user, with `sw/ui/test/ui-test.mjs`.  It reads the API directly as well and
compares the two.  `make ui-board-test` runs the same script against the
board, and `make ui-test URL=<base-url>` against a dev server.

| Check | Requirement |
|---|---|
| the page loads, its WebSocket opens, and it logs no errors | UI-01 |
| the mock banner is shown for the mock and hidden for the board | |
| kernel, static design, backend, module, DFX state, stream epoch and FPGA manager state match the status reply | UI-03, SVC-07 |
| all twelve counters are shown; the page counts itself as a client | UI-03, SVC-08 |
| the radio form shows the device's settings; Apply is off until an edit | |
| a typed frequency reaches the radio and the form shows the read-back | RAD-01 |
| an out-of-range frequency shows the service's error at its field and changes nothing | RAD-02 |
| text that is not a number is refused on the page; Revert restores the value | |
| with `fm-v1` not loaded: a click on the spectrum centers the radio on the round frequency the pointer line offers, near the pointer; + beside the center steps it to the next whole MHz and sends it | |
| Start stream gives `ACTIVE`; frames arrive and every test pattern is right | SVC-04 |
| a typed module parameter is applied, the epoch goes up, the frame rate follows | |
| an out-of-range parameter shows the service's error and changes nothing | SVC-06 |
| mock only: a failed switch shows one line with what is running now, and the stage and the reason in its details; the stream runs again; the message goes after the next successful switch | UI-06 |
| mock only, on services of their own: with no module restored the page says so and what to do in one line, gives the stage, the whole reason and the log reference in its details, and shows the line again after a reload; a decoder chosen on the page loads and the message goes | UI-06 |
| mock only: with an unusable manifest the page says to restart or write the card again, the decoder card shows no list, and the spectrum gains rows | UI-06, OPS-07 |
| the spectrum card shows the static spectrum with no spectrum module loaded; the waterfall has one column per bin and gains rows | SPEC-02 |
| the waterfall has one row per pixel of its height, more than 256 in the test's window of 1000 pixels | |
| the averaging reads automatic with the count the service chose; the FFT sizes are listed with their bin widths at the radio's sample rate; the row times are listed with the one in use chosen | |
| an FFT size chosen on the page is applied with the averaging chosen again; the new spectrum epoch starts the waterfall again at the new width; a chosen row time is applied | UI-05 |
| over 4 s of one spectrum epoch, the share of samples used and the rows per second on the page are within 2 points and 1 row per second of the spectrum counters | |
| averaging fixed through the API is shown as fixed, and the next change on the page makes it automatic again | |
| with fixed averaging, 16 FFTs per row: the line reports the strongest bin's frequency and peak; the pointer reads both for one bin | SPEC-02 |
| mock only: the strongest bin is the fake's tone at -12.0 dBFS in both, at its frequency; the newest waterfall row is red there and not at the noise floor | |
| mock only: the waterfall starts on the peak, its color range on the peak's noise floor, -75 to -25 dBFS, and the floor is dark blue; a typed range repaints the rows already shown and an unusable one is refused with a message; it stays while rows arrive; Fit to noise floor keeps the span, cut short at 0 dBFS | |
| mock only: the average in the waterfall is fitted to the average floor, -80 dBFS, and the peak can be chosen again; the pointer on the fake's burst reads -30 dBFS in the peak and 12 dB less in the average of 16 blocks | |
| a retune starts the waterfall again under a new spectrum epoch; mock only: the fake's tone then reads at its new frequency | UI-05 |
| the eight spectrum counters are shown | |
| live numbers change at most twice a second while audio plays | |
| the waterfall keeps its picture when its height changes | |
| Max hold adds its line and its level, never under the peak, and turns off again; Pause keeps the rows, the lines and the reading; Resume counts on with the rows that came meanwhile | UI-11 |
| Save picture, while paused: the PNG has the name typed, the size of the plot with its heading and color scale, and the waterfall's colors, on the mock with its tone in red | UI-11 |
| mock only, on a service of its own, with a burst put into single rows on their way to the page: Max hold keeps its -10 dBFS after the row is gone and through a new row time; Clear and a new FFT size start it again; a paused picture stays through a retune and a new decoder, at the frequencies it was taken at; after Resume the burst that came meanwhile is in the waterfall | UI-11 |
| a tooltip shows and goes; every setting beside the spectrum has one; none is longer than 70 characters | |
| with `fm-v1` loaded the spectrum shows only 88 to 108 MHz, with the station mark at its frequency and the axis labelled at station frequencies; the full span is back once another decoder is loaded | |
| the decoder card is titled Decoder and lists every installed decoder and no test module; `null-v1` reads "No decoder" in the list and the header | UI-08 |
| Reload from the page loads the module again and starts its stream; mock only: during the switch the page shows the switching state and its stage, says the spectrum keeps running, and the controls are off | UI-05 |
| the spectrum keeps its epoch and its waterfall through that switch; the module and stream state are as before | |
| where `fm-v1` is installed: the FM card is hidden until it is loaded; the decoder card asks for the station and loads it at the station typed; the decoder settings card shows it in MHz | UI-08 |
| Play: mock only, the level meter reads the fake's tone at -4.1 dBFS peak and -7.1 dBFS RMS within 0.1 dB, signal -20.0 dBFS, swing 75.0 kHz, offset +250 Hz; on the board, all three meters read.  No underrun, the queue near 100 ms | NBFM-03 |
| holding the page's thread 400 ms counts one underrun and raises the target to 140 ms; the frames held up do not leave the queue more than 150 ms over its target | NBFM-03 |
| suspending the page's audio context for 1 s, which stops its clock while frames keep coming: the backlog is dropped and shown, no underrun is counted and the level meter reads on | NBFM-03 |
| a new `frame_samples` while playing restarts the stream under a new epoch: the level meter clears, no underrun is counted and the audio plays on | UI-05 |
| the spectrum marks the station; a click on the spectrum tunes the nearest 100 kHz and the mark follows; + beside the station steps it 100 kHz and tunes; Enter in the field tunes | |
| Next station skips to a station received, on the mock to its tone at 101.3 MHz, and Previous station the other way; mock only, with the spectrum's rows held back: with no station received the card says so and nothing is tuned | |
| a preset is saved under a name, renamed, and shown by its frequency alone once the name is taken away | UI-09 |
| Tune sets the station with no new epoch; a saved preset tunes back; Reduce interference moves the center, on the mock to its quietest spot; Stop ends playback | UI-09 |
| "Record audio" on the FM card: the recording goes on when playback stops and is saved as a WAV file, named after the station, when another decoder loads | NBFM-04 |
| mock only, on a service of its own, with Play off and the volume at 0: the card shows the length and size; a reload of the page asks first; the file holds the fake's tone at -4.1 dBFS | NBFM-04 |
| mock only, same page: five audio frames lost on the way are 200 ms of silence in the file, every sample after them is at its place in the tone, and the card says so; a recording goes on through a closed WebSocket and a new stream epoch | NBFM-04 |
| mock only, same page: the window refuses a length that is no number, 0 or over 240 minutes, and records nothing when cancelled; a recording of 0.02 minutes ends by itself with 57600 samples, under the general name; one under a typed name is saved at Stop, with characters a file system refuses replaced | NBFM-04 |
| at 95.1 MHz, 3.84 MSPS typed on the radio card is applied: the center moves into range of the station, the RF bandwidth narrows to 3.84 MHz, the station stays, and the card says so; the rate from before brings the bandwidth back | |
| loading another decoder hides the card; choosing `fm-v1` again fills in the last station used | |
| Record raw signal opens a window that states the radio's data rate and refuses a length below 0; closed with Escape, nothing is recorded | NET-08 |
| with a link said to carry 12 MB/s, at 4 MSPS: with no length, and with 130 s, the window says the recording ends early and offers a rate that fits; with 1 s it does not.  With the box ticked the recording runs at that rate for 130 s, and is stopped; then the rate, bandwidth and center are those from before, and the card says so | UI-10, NET-08 |
| mock only, with `fm-v1` at 95.1 MHz and 30.72 MSPS: a recording at 5.28 MSPS moves the center to keep the station, and both go back after it; when the service refuses that center, the rate and bandwidth still go back | UI-10 |
| board only: a recording the link keeps up with leaves no link rate behind | NET-08 |
| mock only: a 1 s recording meets the fault before the third block; the card says in red that samples were lost, the diagnostics how many and why; the saved file ends before the gap and the metadata places the gap | UI-10, IQ-08 |
| a recording of 0.25 s: the browser saves the data under the capture's file name; it ends at its length and the card says so; the file holds every sample.  Both files have the name typed, with characters refused in a name replaced | UI-10, IQ-02 |
| the metadata is saved by itself under its file name, with the note, the rate and the sample count; a Save metadata link stays in the diagnostics | IQ-03 |
| a recording with no length: while it runs the radio card shows the hold and Apply stays off, even with a field edited; the card shows the time and size recorded and no table, the diagnostics the signal captured, bytes sent and the buffer | UI-10 |
| Stop ends it and the card says so; the file holds every captured sample; afterwards the radio card is free and Record is on.  A second page says nothing of it on the card, its diagnostics do | UI-10, IQ-02 |

- The script puts back the frequency, the parameter, the module and the
  stream state it found, and leaves the static spectrum at its service
  defaults.  After the `fm-v1` checks it puts the radio back too: loading
  `fm-v1` sets it
- The spectrum checks are skipped where the static spectrum is not
  running; where it failed, the banner naming the reason is checked instead
- The mock the script starts takes 0.8 s per module load, so the switching
  state can be read from the page; a switch on the board is too short for
  that.  It also refuses samples before its third capture block, which
  the first recording meets, and records in 256 KiB blocks
- The recorder checks set the radio to 4 MSPS, which the link keeps up
  with, so each recording ends where the test says, and put the rate back
- Not covered: the look of the page, the polling fallback when the WebSocket is
  refused, and access through an SSH port forward (NET-04, NET-05), which was
  checked by hand ("Laptop run" in
  [`measurements.md`](measurements.md#laptop-run))

## Phase 2 exit test

`make phase2-test` (`tools/phase2-test.py`) runs the control plane checks in
one pass.  The board must have booted the service from its root filesystem:
the test deploys nothing.

| Step | Pass condition | Requirement |
|---|---|---|
| contract test, mock | `make svc-test` passes | SVC-10 |
| UI test, mock | `make ui-test` passes | UI-02 |
| boot service | the service process on the board runs `/opt/plutosky/bin/plutosky-service` | PLT-09 |
| attach | `make svc-attach` finds the service at the address in `/etc/plutosky.conf` | NET-06 |
| contract test, board | `make svc-board-test` passes | SVC-03 |
| UI test, board | `make ui-board-test` passes | UI-02, UI-03 |
| UI test, dev server | a dev server proxying to the board passes `make ui-test`, and refuses a connection on the build host's address on the board link | UI-02, NET-05 |
| DFX exit test | `make exit-test` passes | DFX-11 |

Exit status: 0 all passed, 1 a step failed, 2 the board was not reachable.

Not covered: a browser on another machine.  The Phase 2 exit criterion also
needs a laptop to configure the receiver and see live status, through the build
host and connected to the board's USB port.  That part is done by hand: "Laptop
run" in [`measurements.md`](measurements.md#laptop-run).

## Phase 3 exit test

`make phase3-test` (`tools/phase3-test.py`) is the DFX-14 test.  It
switches between `null-v1` and `spectrum-v1` through the device service
that `make deploy` started, 100 times by default, and takes the PRF-04 and
PRF-05 measurements on the way.  Both modules must be in the manifest.

| Step | Pass condition | Requirement |
|---|---|---|
| `switches` | every switch passes through all seven stages and ends `ok` and `ACTIVE` with the manifest's build ID; the stream epoch goes up by one; three frames of the new epoch, from the new module, arrive within 2 s; no new DMA error, framing error, overrun or failed switch | DFX-14 |
| `network` | a host ping every 0.2 s over the whole run loses no reply | DFX-11 |
| `static kept` | the shell's `SCRATCH` value and the kernel boot ID are unchanged, and the service is the same process | DFX-14 |
| `memory` | reported only: resident memory of the service before and after the switches | PRF-05 |
| `use <profile>` | reported only: CPU time and resident memory of the service over 10 s in that mode, with one WebSocket client receiving the stream | PRF-05 |
| `kernel log` | no new kernel line reports an oops, bug, warning, error or timeout.  The log is read after every 10 switches | DFX-14 |

- Times are taken on the build host from the WebSocket `transition`
  events, so each includes the network delay of one event, under 1 ms on
  the USB link
- `REQUEST` is the time the service takes to answer the mode request.  In
  it the service hashes the partial bitstream and the overlay, while the old
  stream still runs.  The stream is stopped from `STOP_INGRESS` to the end
- `APPLY_OVERLAY` is the partial load: the kernel programs the partition
  and probes the module's device
- Option, passed through `PHASE3_TEST_ARGS`: `--switches N`.  Exit status
  is as for the smoke test

The kernel log is a ring that holds a few hundred lines.  Every switch adds
about three, so after some hundred switches the boot messages are gone and
the number of lines stops growing.  The tests therefore write a marker line
to the log and read what follows it, and the smoke test's `probe` step
skips its boot message checks, and says so, once the first boot line has
left the log.

## Browser performance test

`make ui-perf` (`sw/ui/test/ui-perf.mjs`) loads the page from the deployed
service in headless Chromium on the build host and measures the spectrum
view.  It reports numbers only and has no pass condition.  It drives
the static spectrum, with fixed averaging of 16 FFTs per row, and
stops the module's stream meanwhile.

| Measurement | How |
|---|---|
| frame rate | animation frames per second over 10 s while rows arrive, the longest frame, and the number of frames over 25 ms |
| row handling | time the page takes to convert and paint one row into the waterfall |
| arrival to frame | time from a row's WebSocket message to the next animation frame, which is the one that shows it |
| gain step | the page sets the manual gain to 60 or 20 dB and waits for the first row whose median level has crossed the middle between the two floors; 40 steps at random points of the row period |

- The gain step time runs from the moment the request is sent.  The gain
  changes before the answer, which comes about 6 ms later
- A step falls anywhere in a row period, so it waits between nothing and
  one whole period for the next row.  The shortest times show the path
  itself: FFT, DMA, service, network and page
- Options, passed through `UI_PERF_ARGS`: `--seconds N` per frame rate run,
  `--steps N` gain steps
- The spectrum settings, the module's stream and the radio settings are put
  back at the end

## DFX build checks

Every implementation run (`hw/dfx/dfx_common.tcl`) stops with an error
unless all nets are routed and setup and hold slack are not negative.

`make dfx-check` implements `null-v1` a second time, against the locked
static checkpoint, the way every later module is built, and runs Vivado's
`pr_verify` against the static build's own configuration.  `pr_verify`
compares the partition pins and all static placement and routing of the
two checkpoints; a partial bitstream is only written to stay if they match.

## RTL simulation

`make sim` lints the custom RTL in `hw/ip/` with Verilator and runs its
self-checking test benches: Icarus Verilog for everything except
`ingress_cdc` and `capture_counters`, which contain Xilinx XPM macros and
so run in Vivado's simulator, xsim.  No board needed.  Logs go to
`build/sim/`.

| Test bench | Covers |
|---|---|
| `hw/ip/null_v1/tb/null_v1_tb.sv` | `null_v1` with the common control block `rm_ctrl` |
| `hw/ip/shell/tb/shell_tb.sv` | `shell_top` (`shell_ctrl`, `rm_decoupler`, `ingress_gate` and `egress_gate`) around a real `null_v1` |
| `hw/ip/shell/tb/ingress_cdc_tb.sv` | `ingress_cdc` with the real XPM FIFO, two unrelated clocks |
| `hw/ip/spectrum_v1/tb/spectrum_v1_tb.sv` | `spectrum_v1` against its integer model, see [`spectrum-v1.md`](spectrum-v1.md) |
| `hw/ip/fm_v1/tb/fm_v1_tb.sv` | `fm_v1` against its integer model, every audio word of every frame, see [`fm-v1.md`](fm-v1.md) |
| `hw/ip/shell/tb/spectrum_static_tb.sv` | `spectrum_static` behind a `shell_top` of its own, beside a second `shell_top` on the same sample stream, see [`static-spectrum.md`](static-spectrum.md) |
| `hw/ip/capture/tb/capture_counters_tb.sv` | `capture_counters` on ADI's own `axi_dmac_transfer`, two clocks as on the board: a clean run, no transfer, memory stalled across a block boundary, refusals before the first transfer, snapshots back to back; every count against the words that reached memory, see [`recorder.md`](recorder.md) |

What the `null_v1` bench checks, against [`rm-interface.md`](rm-interface.md):

| Area | Checks |
|---|---|
| Identity and reset | every common and extension register's reset value |
| Reserved space | reserved registers read 0 and ignore writes; offsets 0x1000 to 0xFFFF do not alias the common block or the extension |
| Access rules | every access answers OKAY within 16 cycles, also when the write data arrives after the address |
| Frames | all header fields, every payload word, `tlast` on the `FRAME_BYTES` boundary, `sequence` progression, output held stable under backpressure, a 65536-byte frame |
| Timing | frame period equals `FRAME_PERIOD_US` |
| Counters | `INPUT_BEATS` and `FRAMES_OUT` equal the bench's own counts, read by the high, low, high rule |
| Stalled output | frames skipped whole, `FRAMES_DROPPED` counter, header flag on exactly the next frame, interrupt cause |
| Quiesce (RM-06) | `s_axis_tready` drops in the cycle `RUN` clears, the frame in progress completes, no frame starts afterwards, `IDLE` and `IDLE_REACHED` |
| Interrupt | line follows `IRQ_STATUS` AND `IRQ_ENABLE`; write-1-to-clear |
| Self-test (RM-07) | pass, signature equal to an independent model, no activity on the streams, refused while running |
| Errors | each invalid configuration gives `ERROR_CODE` 0x0001 and leaves the module idle |
| Reset | `rm_resetn` restores every reset value and clears counters and errors; outputs quiet during reset |

The bench stands in for the ingress gate: it offers a beat for one cycle and
drops it when `s_axis_tready` is low.

What the shell bench checks, against [`static-shell.md`](static-shell.md):

| Area | Checks |
|---|---|
| Registers | reset values, reserved space, no aliasing above 0xFFF, `IRQ_STATUS` and the interrupt line |
| Decoupled answers | OKAY with 0xFFFFFFFF on reads, writes dropped, each access counted |
| Release order | `rm_resetn` low at least 16 cycles, coupling at least 16 cycles after it rises, never coupled while in reset |
| Bridge register | the Xilinx PR decoupler contract at offset 0; rest of the page inert |
| Kernel load | a bridge decouple latches `RM_RESET` and closes both gates; `RM_RESET` cannot clear under the bridge; the RM stays held after the kernel couples |
| Isolation | with every RM output driven with random values, nothing reaches the DMA, the RM interrupt stays 0 and the PS is answered |
| Silent RM | an access the RM never answers is completed by the decoupler when the service resets the RM |
| Access timeout | a read and a write the RM never answers complete after 256 cycles with the decoupled answer; the RM stays decoupled, with `RM_TIMEOUT` and its interrupt cause, until `RM_RESET` |
| Start and switch | the service sequences run as written; RM `INPUT_BEATS` equals `INGRESS_BEATS` |
| Ingress | `sample_index` from 0 and tracking the input, `discontinuity` on the first beat and after every drop or overflow, `channel_valid`, zeroed lanes, one beat per cycle, counters equal the bench's own |
| Egress sizes | 0, 32, 44 and 65544 bytes refused with `EGRESS_BAD_SIZE`; 40 accepted |
| Egress close | a close inside a frame finishes it unpadded; a forced close pads it with zeros and is not a fault |
| Framing errors | early and missing `tlast`: frame at the DMA still the latched size, fault set, gate shut until reopened, counter and interrupt cause |
| Stalled DMA | padding waits; a new open abandons it and frames realign |

The bench stands in for the CDC FIFO (one beat every 1 or 3 cycles) and for
the egress DMA (ready, randomly stalled or stopped).

What the `ingress_cdc` bench checks:

| Area | Checks |
|---|---|
| 61.44 MSPS | every word arrives, in order, with no lost mark |
| 2.083 MSPS | the same with one sample every 59 cycles of a 123 MHz clock |
| Writer faster than `rm_clk` | words are lost; every gap in the delivered sequence carries the mark, and no word without a gap does |
| Recovery | after the overflow ends, no further mark |
| ADC-clock reset | the stream resumes; the first word afterwards carries no mark |

Simulation exercises the FIFO's logic, not metastability.  The crossing
itself is covered by the XPM macro's built-in synchronizers and constraints,
and by the timing and CDC reports of the build.

Requires `verilator` and `iverilog` on the build host, Python 3 with numpy for
the `fm_v1` model, and Vivado on `PATH` or `VIVADO_SETTINGS` set for the xsim
runs.  Verilator 5.020 and 5.049 and Icarus Verilog 11.0 and 12.0 pass.  Ubuntu
22.04 packages Verilator 4.038, which fails the lint of `capture_counters.v`:
use a newer one there, for example from OSS CAD Suite.

`ingress_cdc.v` is not linted: Verilator cannot read the XPM sources.

## Capture path test

`make capture-test` (`tools/capture-test.py`) measures the raw IQ capture
path, the one a recording uses, stage by stage at each sample rate.  It runs
the probe `tools/capture-probe.c` on the board, built by
`make capture-probe` against the root filesystem's libiio, through the
service `make svc-attach` or `make deploy` found.

Path: `axi_ad9361` -> `util_wfifo` -> `util_cpack2` -> `axi_dmac` on HP1
-> the kernel's IIO DMA buffer -> libiio, which maps the blocks (no copy)
-> the probe.  RX1 only, 4 bytes per sample.

| Stage | What the probe does with each block |
|---|---|
| `dma` | gives it back |
| `copy` | copies it into a 512 MiB RAM ring that wraps |
| `send` | copies it into the ring, which a second thread sends over TCP to the build host; the capture ends when the ring is full, as a recording would |
| `soak` | copy and send without end: the ring wraps and the sender skips ahead to the newest data when it falls behind |
| `pattern` | reads nothing: runs only the loopback count below until stopped, while the service records (`make recorder-test`) |

Signals:

- Counting pattern: the ADI core's loopback (each ADC channel's register
  0x18, bits 3:0 = 1) takes the RX data from the TX channel of the same
  number inside the FPGA, after the LVDS interface, so the timing and every
  stage after it are the real ones.  The TX DMA loops a count in hardware:
  I in the low 12 bits, Q in the next 12, period 1048574 samples.  The
  probe checks the first and last sample of every block; in the send stage
  the host checks every sample.  The probe refuses the pattern unless the
  TX LO is powered down and both TX channels are at -89 dB or less, and it
  reports the TX underflow flag (DDS core 0x88 bit 0)
- Real radio input: the same stages.  Loss shows only as a rate off its
  setting or a block held longer than the queue lasts, a weaker check: the
  ADC overflow flag cannot be used (below)

Defaults: blocks of 1048576 samples (4 MiB), 8 queued, the capture loop
real-time (`SCHED_FIFO` 50, memory locked); 20 s per dma and copy run; 100
switches; a 60 s soak at 30.72 MSPS.  `CAPTURE_TEST_ARGS` passes `--rates`,
`--seconds`, `--stages`, `--switches`, `--soak`, `--soak-rates`, `--skip`
and `--probe-args`.

| Check | Pass condition |
|---|---|
| `<rate> pattern dma`, `copy` | no pattern error, at every rate up to 30.72 MSPS; 61.44 MSPS is measured, not required |
| `<rate> real dma`, `copy` | the measured rate within 0.05 % of the setting, plus twice the queue time over the run; no block held longer than the queue lasts |
| `<rate> pattern send` | no pattern error on the board or in the host's check of every sample; every byte captured arrives |
| `<rate> soak` | no pattern error |
| `switches` | the copy stage at 30.72 MSPS through decoder switches between `null-v1` and `spectrum-v1`: no pattern error |
| `fm band` | 2 s of the FM band at 98 MHz and 7.68 MSPS, saved in `build/capture` with SigMF metadata: the strongest 200 kHz channel is 99.9 MHz, above the center, and 95.1 MHz stands 5 dB clear of the quietest tenth of the channels |
| `restore` | radio settings, loopback select and `null-v1` as before |

## Recorder board test

`make recorder-test` (`tools/recorder-test.py`) checks the recorder in the
service `make deploy` installed, recording the counting pattern of the
capture path test above.  The probe's `pattern` stage runs the loopback
while the service records, and the host checks every downloaded sample
against the count.

| Check | Pass condition |
|---|---|
| `<rate> MSPS` | a recording at each rate from 2.083 to 61.44 MSPS, limited to 10 s of signal: the download ends with its last chunk; every sample follows the count; no sample lost; the samples and bytes downloaded equal the capture object's; the metadata agrees; no TX underflow.  It ends at its limit or with a full ring, and with a full ring at 30.72 MSPS and above |
| `memory free` | the board's lowest MemAvailable while recording is at least 128 MiB, the limit in [`requirements.md`](requirements.md) |
| `switches 4` | 100 decoder switches between `null-v1` and `spectrum-v1` during a 4 MSPS recording, which the link keeps up with, then `DELETE`: ends `stopped`, every sample follows the count, the metadata counts every switch (IQ-07) |
| `switches 30.72` | switches during a 30.72 MSPS recording until its ring fills: ends `buffer_full`, the same checks |
| `ring setup, idle` | 10 recordings created and stopped: every ring allocates.  The times are reported |
| `ring setup, pool lent` | the same with 250 MB of tmpfs data placed in the DMA pool first, which the kernel moves out as the ring needs the pages |
| `restore` | radio settings, loopback select and `null-v1` as before |

`<rate> MSPS load` lines report the board's CPU over both cores, the
service's share of one core, the service's resident memory, and the
board's lowest MemAvailable and CmaFree while the capture runs, sampled
twice a second.  They have no pass condition.  The resident memory leaves
out the ring: its blocks are device memory mapped from the IIO driver, and
show in CmaFree.

`RECORDER_TEST_ARGS` passes `--rates`, `--seconds`, `--skip sweep switch
setup` and `--setup-tries`.

`make recorder-gap-test` checks a real gap.  It deploys a test build of
the service, compiled with `CAPTURE_FORCE_GAP`, whose recordings never stop
at the reserve, so at 30.72 MSPS the ring runs out.  That build also waits
for the block after the gap and logs its first sample.  Then it deploys
`make svc`'s build again, whatever the result.

| Check | Pass condition |
|---|---|
| `forced gap 30.72` | ends `samples_lost`, cause `ring_exhausted`; every sample in the file follows the count; the file ends at the sample where the counters place the gap; the jump in the count from the file's last sample to the first logged after the gap equals the lost count modulo the count's period; the metadata places the gap and puts every lost sample under no block |

## Radio limits test

`make radio-limits` (`tools/radio-limits.py`) measures what this board's radio
does beyond the AD9363 datasheet ([`hardware-design.md`](hardware-design.md)),
through the service `make svc-attach` or `make deploy` found.  Only results
inside the guaranteed range count toward the exit status; beyond it they are
measurements, marked `meas*`.

| Part | Method |
|---|---|
| `prbs` | at each sample rate: the driver's 16 x 16 scan of the RX clock and data delays (`bist_timing_analysis`), then the AD9363 sends PN9 over the LVDS pins (`bist_prbs` = 2) and the ADI core's checker watches all four lanes for `--pn-seconds` (default 10) |
| `tuning` | the RX LO through the service at 71 points from 70 MHz to 6 GHz: the answer, the sysfs readback, VCO lock (AD9363 register 0x247 bit 1) and new `ad9361` timeout or failure lines in the kernel log |
| `soak` | 61.44 MSPS, 56 MHz bandwidth, PN9 on the pins and the capture probe's `dma` stage running for `--soak` seconds (default 900); every 30 s the PN checker and both temperatures (AD9363 `in_temp0_input`, Zynq XADC) |
| `filter` | antenna disconnected, `--antenna-off`: LO 1 GHz, 61.44 MSPS, manual gain 70 dB, one contiguous capture of 2^20 samples per analog bandwidth setting; the averaged spectrum of the receiver's own noise in 0.5 MHz groups against its level 0.5 to 2 MHz from DC.  A last run at 0 dB gain shows the converter's noise alone |

- The delay window is counted in skew, data delay minus clock delay: the
  scan passes along diagonals, so the skew is what sets the sampling point
- Noise from the front end passes through the same filters as a signal,
  so the shape of the noise is the shape of the passband.  It does not
  give sensitivity or image rejection: those need a tone, see "Planned"
- Results go to `build/radio-limits/radio-limits-<UTC time>.json`,
  including each delay scan and each passband profile
- Ends with the radio settings and PRBS injection as they were

## Long runs

PRF-03: long runs of the spectrum, the FM decoder and the recorder must meet the
acceptance limits in [`requirements.md`](requirements.md).  Two runs cover the
three modes, since the static spectrum runs beside whatever module is loaded:

| Run | Command | What runs |
|---|---|---|
| FM and spectrum | `make long-run`, `LONG_RUN_MINUTES` 60 by default | `fm-v1` at 99.9 MHz playing in headless Chromium, with the spectrum view open at its defaults, 10 rows per second (`sw/ui/test/long-run.mjs`).  A line of progress each minute; a CSV log in `build/long-run` |
| Recorder | `make recorder-long-run`, the same variable | one recording of the loopback count at 4 MSPS, 16 MB/s, under the link's 24.5 MB/s, every sample checked against the count (`tools/recorder-test.py --long`) |

`make long-run` checks, over the counted span, which starts after its
settings and holds one stream epoch and one spectrum epoch:

| Check | Limit |
|---|---|
| module and spectrum overruns, dropped frames, DMA and framing errors | 0 |
| spectrum rows reaching the page against the rows the spectrum produced | at most 0.1 % short |
| audio frames: sequence numbers skipped on the page | 0 |
| audio underruns on the page | at most 1 per hour |
| spectrum latency, a gain step to the animation frame that shows it, 20 steps at the start and 20 at the end, 400 to 800 ms apart at random, at 16 FFTs per row as `make ui-perf` measures | median 100 ms, worst 250 ms |
| spectrum latency, the same steps at the default automatic averaging, the view a user sees | worst 250 ms; the median is not judged |
| audio latency: from Apply of a squelch above the signal in the page's form to the FM card showing muted audio playing, both timed in the page; ten at the start, one every 10 minutes, ten at the end | median 200 ms, worst 250 ms.  The audio device's own output latency is not included |

- The two spectrum checks see different things.  At 16 FFTs a row holds
  0.53 ms of signal at 30.72 MSPS, so a step waits only for the next row:
  the readings measure the command and the delivery, where faults show.
  At the default a row averages its whole 100 ms in linear power: a step
  up shows in the row in progress, a step down only in the next full row.
  The readings fall in two groups by direction, so only the worst is
  judged: about one row plus the command and the delivery
- A fixed wait between steps would send each at the same point of the
  100 ms row period and sample one wait, not the range
- The service's longest frame wait is reported with every progress line
- Each audio reading waits 0.5 s after it opens the squelch again.  Its
  muted frames stay queued for up to 200 ms, and a reading started before
  they play would see one of them and read short

`make recorder-long-run` checks that the recording ends at its sample
limit, not with a full buffer, with no sample lost and every sample in
order, and reports the board's CPU and memory over it.

## Failed switch on the board

`make failed-switch-test` (`tools/failed-switch-test.py`), scenario S7 and
DFX-09.  It deploys the service with a test manifest,
`build/dfx/manifest-faults.json`, that adds three modules that cannot load,
and deploys the normal manifest again at the end:

| Module | How it fails |
|---|---|
| `broken-overlay` | its overlay targets a node that does not exist, so the kernel refuses it before it loads anything |
| `broken-partial` | `null-v1`'s partial bitstream with the XC7Z010's IDCODE in place of the XC7Z020's, cut after its first frame data packet and ended with a desync command.  The configuration logic refuses frame data after a failed ID check (UG470, `ID_ERROR`), so nothing reaches the partition; the cut leaves no multi-frame write that could copy a stale frame.  The test manifest holds the hash of this copy, so the service passes it to the kernel |
| `broken-checksum` | `null-v1`'s partial bitstream with one bit of its last checksum changed.  Every frame is good, so nothing wrong is written, but the FPGA reports the load as damaged ([`hardware-design.md`](hardware-design.md#errors-during-a-partial-load)) |

All carry a build ID that no module reports, so a load the kernel lets
pass in silence is still caught by the identity check.

| Case | Start |
|---|---|
| `broken-overlay` from `null-v1` | `frame_period_us` 50000 |
| `broken-overlay` from `spectrum-v1` | `fft_log2` 12 |
| `broken-overlay` from `fm-v1` | 99.9 MHz, de-emphasis 50 us, playing |
| `broken-overlay` from `null-v1` during a recording | 4 MSPS, drained by the test |
| `broken-partial` from `null-v1`, only with `FAILED_SWITCH_ARGS=--partial` | `frame_period_us` 50000 |
| `broken-checksum` from `null-v1`, from `fm-v1`, and from `null-v1` during a recording, only with `--partial` | as above |

Pass, each case: the switch ends `rolled_back` in `ACTIVE`; the error names
the profile asked for, the stage and a kernel log reference, and `restored`
is the module that ran; that module runs with its parameters under a new
stream epoch and its frames arrive; the static spectrum keeps its epoch;
`switch_failures` counts it; the kernel logs no fault; a switch back
succeeds; a recording ends `stopped` with no sample lost.  For
`broken-checksum` the load itself must fail, at `APPLY_OVERLAY` with
`load_failed`, and the kernel must log it.

The two broken bitstreams run without the other cases, with someone at the
board: if a load leaves the kernel unable to load another module, the service reports it
and the board needs a power cycle (scenario S7, "If nothing can be
restored").

## Crash test

`make crash-test` (`tools/crash-test.py`) kills the service with `SIGKILL`, or
freezes it with `SIGSTOP`, and checks the one the boot script starts next
(OPS-07).  It needs the
service the board started at boot: a deployed one is not started again, and
the test refuses it.

| Ended while | Before the next start | Loaded then |
|---|---|---|
| `fm-v1` plays, after running for over a minute | 1 s | `fm-v1` |
| `fm-v1` plays, again at once | 10 s, the wait after a short run | `null-v1` |
| idle | 10 s | `null-v1` |
| recording at 4 MSPS | 10 s | `null-v1` |
| recording at 30.72 MSPS | 10 s | `null-v1` |
| `fm-v1` plays, after over a minute; frozen, not killed | 25 to 41 s until it is given up, then 1 s | `fm-v1` |

Pass, each case:

- the service answers within 5 s after that wait, as the only service process
- the module named above is `ACTIVE` with no error, and no recording is left
  over
- `fm-v1` has the parameters it had, and the radio its settings, with a center
  that loading `fm-v1` would not pick
- the module and the static spectrum stream with no error counted
- the recorder's memory is free again, within 8 MiB, and the kernel logs no
  fault
- a client's download ends instead of hanging
- `fm-v1`, back by itself, sends 4 s of audio frames without a gap

## Lost client test

`make lost-client-test` runs two checks of clients that vanish (OPS-07).

`tools/half-request-test.py`:

| Case | Pass condition |
|---|---|
| five half-sent requests held open | other requests are answered within 0.5 s, and the service closes the five by itself within 40 s |
| half of a module request, then the client leaves | nothing is loaded |
| a whole module request, and the client leaves before the reply | the module loads |

`sw/ui/test/killed-browser.mjs`, headless Chromium killed with `SIGKILL`:

| Killed while | Pass condition |
|---|---|
| the page plays `fm-v1` | the service drops the client, and the decoder runs on |
| the page records at 4 MSPS | the recording ends `client_closed`, marked as ended early, and its memory is free |
| a module loads: 0, 40, 120 and 250 ms after the load began | the load finishes with no error |

Cable pulls and power cuts need someone at the board; their results are in
[`measurements.md`](measurements.md#power-cut-and-lost-client-measurements).
Damaged files on the SD card are tested by hand as well, because the test writes
to the card: [`measurements.md`](measurements.md#damaged-file-measurements).

## Board test

`make board-test` (`tools/board-test.py`) runs the on-board checks in one go
and prints one line for each, with the failures below it.  It checks the
release the board started by itself: nothing is deployed, and the SD card is
only read.

| Order | Check | Also covers |
|---|---|---|
| 1 | `exit-test` | `smoke` and `svc-board-test` |
| 2 | `ui-board-test` | |
| 3 | `spectrum-test` | |
| 4 | `fm-test` | |
| 5 | `fm-audio-test` | |
| 6 | `recorder-test` | |
| 7 | `phase3-test` | |
| 8 | `shell-test` | the service is stopped for it and started again |
| 9 | `lost-client-test` | |
| 10 | `crash-test` | |

- It refuses to start while a page or another client is connected, while the
  board records, or when the service was deployed
- After each check the board must be idle again with `null-v1` loaded, no
  client and no recording; if it is not, the check fails and the run stops
- Each check's whole output is in `build/board-test/<start time>/`
- The build's module files must be those of the release on the board: several
  checks compare build IDs with `build/dfx/manifest.json`

Options, passed through `BOARD_TEST_ARGS`:

- `--only <check> ...`: only these checks
- `--deploy`: also `failed-switch-test` and `recorder-gap-test`, which replace
  the service with builds of the working tree.  The board is rebooted after
  them, and must start the release by itself

Not in it: the long runs, `ui-perf`, `capture-test` and `radio-limits`, which
measure, and everything that needs someone at the board.

Exit status: 0 all passed, 1 a check failed or did not run, 2 the board was
not reachable.

## Planned

- on-board checks of the shell's interrupts and of a forced close inside a
  frame
- a tone swept across the wide band, from TX to RX through a cable:
  flatness, image rejection and spurs out to +-28 MHz, to add to `make
  radio-limits`.  The RX input is rated to +2.5 dBm and the TX gives up
  to about +18 dBm with the PA variant, so the tool holds the AD9363's TX
  attenuation at 40 dB or more, ramps the tone up from 89.75 dB, and on
  any exit returns both TX channels to 89.75 dB with the DDS silent.  A
  fixed attenuator of 30 dB or more may be added but is not required
