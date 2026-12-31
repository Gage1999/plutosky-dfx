# PlutoSky verification

How a build and a booted board are checked.  The mapping from these checks to
requirements is in `requirements.md`.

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

Run on 2026-11-14, direct form, static build `085d63bf`: 3 loads, ping
17/17, 18/18 and 17/17, static state kept, smoke and shell test pass, no
kernel fault.

Run on 2026-11-15, through the service, static build `085d63bf`: 20 loads at
0.16 to 0.18 s each from request to `ACTIVE`, ping 4/4 in each, the damaged
partial refused, static state kept, smoke and contract test pass, no kernel
fault.  `DECOUPLED_ACCESSES` did not change, and the service's resident
memory was 3344 kB afterwards.

## Service contract test

`make svc-test` builds the device service for the build host and checks it
against `api.md` with `tools/svc-contract-test.py`.  No board is needed.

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
| `PUT /api/v1/radio`, adjusted | a frequency move into a band with a narrower gain range, with the gain held and with a gain in the request: the gain lands on the nearest allowed value with an `adjusted` warning, which the status reply does not repeat |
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
| Capture requests | 404 for an unknown or malformed capture ID and an unknown path below one, 405 for a wrong method; a POST with an unknown field, a client_time that is not UTC ISO 8601 or not a real day, a negative or fractional `max_samples`, a description over 200 characters or with a line break, or a body that is not JSON is refused with the field named |
| A recording, stopped | POST gives an armed capture whose file name carries the laptop time, frequency and rate; a second POST is `busy`, a radio change `wrong_state`, the metadata `wrong_state`; the download starts with the file name and a second one is `busy`; the capture records and counts while the download runs; after DELETE the download ends, the capture is done with `stopped`, the file holds every captured sample with none lost, and the `capture` events run armed, recording, draining, done.  The metadata is SigMF with the rate, frequency, sample count, end reason and description, and a date of the laptop time plus the wait for the download.  Mock only: every sample follows the counting pattern from 0 |
| Recording ends | `max_samples` ends the file at exactly that sample as `limit`; DELETE before the download ends as `stopped` with no samples, and its download is then `wrong_state`; no download for 10 s ends as `not_downloaded`; a closed download ends as `client_closed`.  Mock only: a client that stops reading ends as `buffer_full` with no gap in the count |
| Capture faults | mock only: a ring the pool cannot supply gives 500 `hardware_error` and the next POST works; an injected gap with no block before the third block ends the file at sample 131072 with 4096 lost, cause `refill_late`; slow memory in the middle of the second block ends it at sample 98304, cause `memory_slow`; the metadata places each and splits the dropped count |
| Static files | `/` serves `index.html`; a missing file gives 404; a path climbing out of the bundle is not served |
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
| the load and both restores fail | `DEGRADED` with no module; a later mode request leaves `DEGRADED` |
| a load the kernel cannot undo | `DEGRADED` with no module and no restore tried; a further request fails at `LOAD_RM` and says the board must be reset |
| the module does not go idle | the switch completes, `recoverable_errors` goes up by one |
| the default profile's load fails at start | `null-v1` started by the rollback, `ACTIVE`, the error reported |
| a load of 6.5 s | a stream request queued behind it is answered `busy` after 5 s and not applied |
| a different static design | no module loaded, every profile not loadable, mode requests refused |
| the partial bitstream changed on disk | the mode request is refused, the running stream is untouched |

Each failed switch is also checked for one more `switch_failures` and for
`profile` and `restored` in the error.  In every `DEGRADED` case the test
also checks that the stream cannot be started (DFX-10).

On the board the faults above cannot be injected.  One was provoked by hand
on 2026-11-15, on the kernel with `sw/linux/patches/`: a second manifest
entry whose overlay names a label that does not exist, so its apply fails.

| Check on the board | Result |
|---|---|
| the failing overlay written to a spare configfs slot | refused, `status` reads `unapplied`, `rmdir` succeeds, no kernel fault, a further slot can be made and removed |
| `POST /api/v1/mode` for that entry | fails at `APPLY_OVERLAY`; `null-v1` is restored and streaming, `ACTIVE`, `restored` names it, `switch_failures` up by one |
| `null-v1` overlay applied by hand with the manager's `flags` at 0 | loads as a partial image, static design untouched |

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
| mock only: a failed switch shows a message with the stage, the reason and the restored module; the stream runs again; the message goes after the next successful switch | UI-06 |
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
| a tooltip shows and goes; every setting beside the spectrum has one | |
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
| Tune sets the station with no new epoch; a saved preset tunes back; Reduce interference moves the center, on the mock to its quietest spot; Stop ends playback | UI-09 |
| loading another decoder hides the card; choosing `fm-v1` again fills in the last station used | |
| the recorder offers Record, Stop off, and states the radio's data rate | NET-08 |
| mock only: a 1 s recording meets the fault before the third block; the card names the samples lost, the cause and where the file ends, in red; the saved file ends there and the metadata places the gap | UI-10, IQ-08 |
| a recording of 0.25 s: the browser saves the data under the capture's file name; it ends at its length and the card says so; the file holds every sample | UI-10, IQ-02 |
| the metadata is saved by itself under its file name, with the note, the rate and the sample count; a Save metadata link stays on the card | IQ-03 |
| a recording with no length: while it runs the radio card shows the hold and Apply stays off, even with a field edited; the card shows the signal captured, bytes sent and the buffer | UI-10 |
| Stop ends it and the card says so; the file holds every captured sample; afterwards the radio card is free and Record is on | UI-10, IQ-02 |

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
- Not covered: the look of the page, the polling fallback when the WebSocket
  is refused.  Access through an SSH port forward (NET-04, NET-05) was
  checked by hand, see "Laptop run".  A recording the link cannot keep up with was
  checked on the board by hand, 2026-12-01: at 30.72 MSPS the card showed
  the buffer filling and when it would be full, then `buffer_full` in
  amber with no sample missing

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

- Run on 2026-11-15, service and static build as flashed, 9 minutes after a
  power cycle: 7 of 7 steps passed; 3 switches at 0.16 to 0.17 s each
- Not covered: a browser on another machine.  The Phase 2 exit criterion
  also needs a laptop to configure the receiver and see live status, once
  through an SSH port forward to the build host and once connected to the
  board's USB port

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
- Browser frame rate and waterfall latency: next section

## Browser measurements

`make ui-perf` (`sw/ui/test/ui-perf.mjs`) loads the page from the deployed
service in headless Chromium on the build host and measures the spectrum
view.  It reports numbers only and has no pass condition.  It drives
the static spectrum, with fixed averaging of 16 FFTs per row, and
stops the module's stream meanwhile; the run below was made with the
module `spectrum-v1`.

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

Run on 2026-11-16: service `f514716` on the board, Chromium 159 headless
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

## Static shell build checks

Done once on the 2026-11-12 build with the static shell and `null-v1`
instantiated directly, before the DFX flow, from the routed design and the
exported hardware description:

| Check | Result |
|---|---|
| Block design validation | no errors or critical warnings |
| Timing | met, WNS +0.279 ns, WHS +0.044 ns |
| Address map in `system.hwh` | the five shell addresses in `static-shell.md`, with the sizes given there |
| Interrupt wiring in the generated netlist | ps-11 egress DMA, ps-10 `shell_ctrl`, ps-9 RM |
| PS init code | `ps7_init.c` identical to the previous build, so the vendor FSBL still fits with HP0 enabled |
| `report_cdc` on `rm_ingress_cdc` | reset synchronizers recognized with `ASYNC_REG`; FIFO read path covered by the macro's max-delay constraint; nothing critical |
| Build ID ROM | commit hash, clean flag and commit time as expected in the build log |

Not checked: the design-wide `report_cdc` lists critical crossings between
`clk_fpga_0` and the ADC sample clock.  They were not compared against a
build without the shell, so it is not shown that all of them predate it.

## DFX build checks

Every implementation run (`hw/dfx/dfx_common.tcl`) stops with an error
unless all nets are routed and setup and hold slack are not negative.

`make dfx-check` implements `null-v1` a second time, against the locked
static checkpoint, the way every later module is built, and runs Vivado's
`pr_verify` against the static build's own configuration.  `pr_verify`
compares the partition pins and all static placement and routing of the
two checkpoints; a partial bitstream is only written to stay if they match.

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
second build host reproduced the static design from source (`build.md`,
"Second build host").  The manifest hash covers the `.bit` file with the date
in its header, so two identical builds have different hashes.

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
| `hw/ip/spectrum_v1/tb/spectrum_v1_tb.sv` | `spectrum_v1` against its integer model, see `spectrum-v1.md` |
| `hw/ip/fm_v1/tb/fm_v1_tb.sv` | `fm_v1` against its integer model, every audio word of every frame, see `fm-v1.md` |
| `hw/ip/shell/tb/spectrum_static_tb.sv` | `spectrum_static` behind a `shell_top` of its own, beside a second `shell_top` on the same sample stream, see `static-spectrum.md` |
| `hw/ip/capture/tb/capture_counters_tb.sv` | `capture_counters` on ADI's own `axi_dmac_transfer`, two clocks as on the board: a clean run, no transfer, memory stalled across a block boundary, refusals before the first transfer, snapshots back to back; every count against the words that reached memory, see `recorder.md` |

What the `null_v1` bench checks, against `rm-interface.md`:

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

What the shell bench checks, against `static-shell.md`:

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

## Capture path measurements

`make capture-test` with 300 switches and 5-minute soaks at 30.72 and
23.04 MSPS, 2026-11-30, release `d9b93444`, defaults as above.  Every check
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

## Recorder board test

`make recorder-test` (`tools/recorder-test.py`) checks the recorder in the
service `make deploy` installed, recording the counting pattern of the
capture path test above.  The probe's `pattern` stage runs the loopback
while the service records, and the host checks every downloaded sample
against the count.

| Check | Pass condition |
|---|---|
| `<rate> MSPS` | a recording at each rate from 2.083 to 61.44 MSPS, limited to 10 s of signal: the download ends with its last chunk; every sample follows the count; no sample lost; the samples and bytes downloaded equal the capture object's; the metadata agrees; no TX underflow.  It ends at its limit or with a full ring, and with a full ring at 30.72 MSPS and above |
| `memory free` | the board's lowest MemAvailable while recording is at least 128 MiB, the limit in `requirements.md` |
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

## Radio limits test

`make radio-limits` (`tools/radio-limits.py`) measures what this board's
radio does beyond the AD9363 datasheet (`hardware-design.md`), through the
service `make svc-attach` or `make deploy` found.  Only results inside the
guaranteed range count toward the exit status; beyond it they are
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

## Long runs

PRF-03: long runs of the spectrum, the FM decoder and the recorder must meet
the acceptance limits in `requirements.md`.  Two runs cover the three modes,
since the static spectrum runs beside whatever module is loaded:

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

## Long run measurements

### 8 hours, 2026-12-31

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
wait 10.7 ms.  The 8 hour recorder run is still to do.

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

## Failed switch on the board

`make failed-switch-test` (`tools/failed-switch-test.py`), scenario S7 and
DFX-09.  It deploys the service with a test manifest,
`build/dfx/manifest-faults.json`, that adds two modules that cannot load,
and deploys the normal manifest again at the end:

| Module | How it fails |
|---|---|
| `broken-overlay` | its overlay targets a node that does not exist, so the kernel refuses it before it loads anything |
| `broken-partial` | `null-v1`'s partial bitstream with the XC7Z010's IDCODE in place of the XC7Z020's, cut after its first frame data packet and ended with a desync command.  The configuration logic refuses frame data after a failed ID check (UG470, `ID_ERROR`), so nothing reaches the partition; the cut leaves no multi-frame write that could copy a stale frame.  The test manifest holds the hash of this copy, so the service passes it to the kernel |

Both carry a build ID that no module reports, so a load the kernel lets
pass in silence is still caught by the identity check.

| Case | Start |
|---|---|
| `broken-overlay` from `null-v1` | `frame_period_us` 50000 |
| `broken-overlay` from `spectrum-v1` | `fft_log2` 12 |
| `broken-overlay` from `fm-v1` | 99.9 MHz, de-emphasis 50 us, playing |
| `broken-overlay` from `null-v1` during a recording | 4 MSPS, drained by the test |
| `broken-partial` from `null-v1`, only with `FAILED_SWITCH_ARGS=--partial` | `frame_period_us` 50000 |

Pass, each case: the switch ends `rolled_back` in `ACTIVE`; the error names
the profile asked for, the stage and a kernel log reference, and `restored`
is the module that ran; that module runs with its parameters under a new
stream epoch and its frames arrive; the static spectrum keeps its epoch;
`switch_failures` counts it; the kernel logs no fault; a switch back
succeeds; a recording ends `stopped` with no sample lost.

The wrong-device partial runs alone, with someone at the board: if the load
leaves the kernel unable to load another module, the service reports it
and the board needs a power cycle (scenario S7, "If nothing can be
restored").

Results, 2026-12-04, static `f75aeb4d`, service built from `445156a`:
the four `broken-overlay` cases and `broken-partial` passed.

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
