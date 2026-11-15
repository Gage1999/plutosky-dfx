# PlutoSky DFX concept of operations

How the system is used and operated: who uses it, in which environments, the
system states, and the operational scenarios, including the runtime DFX
transaction and the development setup.

Scope and design rationale are in `project-definition.md`; hardware facts and
safety rules are in `hardware-design.md`.  This document describes behavior as
seen from outside the system.  Items marked "planned" do not exist yet; the
status table at the end says which scenarios work today.

## System in one paragraph

A PlutoSky (Fishball) Zynq-7020 board with an AD9363 runs Linux, a web server
and a radio-control service.  A laptop with a browser configures the radio,
picks a signal-processing personality and views live results.  Picking a
personality swaps one FPGA module at runtime through Dynamic Function eXchange
(DFX) while Linux, the network and the radio keep running.

![PlutoSky DFX architecture](img/architecture.svg)

## Users and roles

| Role | Who | Goals | Interface |
|---|---|---|---|
| Operator | person with a laptop near the board | tune the radio, pick a mode, watch results, download captures | browser |
| Developer | author of RTL, kernel, device tree and service code | build, deploy, debug and recover the board without touching it | SSH, console, JTAG, browser, `make` |
| Maintainer | person restoring or updating a deployed board | replace boot files safely, roll back a bad image | SD card, backup tools, console |

Supported laptop platform: Ubuntu Linux with a current browser.  Windows is a
possible later extension, far down the line and not planned; nothing in the
design may depend on it.

Single user at a time.  Multiple simultaneous operators are out of scope for
version 1.

## Operational environments

| Environment | Board attached to | Who serves the UI and API | Typical role |
|---|---|---|---|
| Deployed | laptop only, over the USB RNDIS network | device service on the board | operator |
| Development | build host, over OTG USB-C and DEBUG USB-C | UI dev server on the build host, API on the board through its proxy | developer |
| Offline development | build host, board absent or rebooting | UI dev server and mock backend on the build host | developer |

The UI is a static bundle, so the same files run in all three.  The mock
backend implements the same endpoints with synthetic data; it lets UI work
continue while boot firmware is changing and doubles as an API contract test.

### Deployed

- the board is powered and boots unattended from its SD card
- the laptop connects to the OTG USB-C port, which also powers the board;
  the link is USB RNDIS only
- the laptop opens the UI in a browser by a friendly name (see "Board
  naming"); nothing else is required on it
- no login or pairing step: plugged in, it works

The point-to-point USB link is the trust boundary, so the API has no
authentication.  The board's Ethernet port is not used, and the board is never
put on a shared network in this configuration.

### Development

Most development happens with the board permanently attached to a Linux build
host, which also runs Vivado and the cross toolchain.  The developer works from
a remote laptop.

```mermaid
flowchart LR
    laptop["Laptop: browser, SSH"]

    subgraph host["Build host"]
        tools["Vivado, cross toolchain"]
        dev["UI dev server, mock backend"]
    end

    subgraph board["PlutoSky board"]
        svc["Device service, iiod, DFX manager"]
        ftdi["FT2232: JTAG, PS console UART"]
    end

    laptop <-->|"private VPN"| host
    host <-->|"OTG USB-C: RNDIS network"| svc
    host <-->|"DEBUG USB-C"| ftdi
```

| Link | Carries | Used for |
|---|---|---|
| Laptop -> build host | VPN | SSH; browser access to the UI and the Vivado GUI through SSH port forwards |
| Build host -> board, OTG USB | USB RNDIS network | SSH, service deployment, API and WebSocket traffic, SD backups |
| Build host -> board, DEBUG USB | JTAG and console UART | Boot and kernel debugging, recovering a hung PS |

Browser access in development:

- the UI dev server listens on the build host's loopback interface only
- the laptop reaches it through an SSH port forward; nothing is published on
  the VPN
- the dev server proxies `/api` and `/ws` to the board over the RNDIS link
- nothing on the board is published beyond the build host
- the board is never placed on the LAN or the VPN directly

Deployment of the device service and UI bundle is scripted over SSH, so the
board-served path is exercised through the build host.

Work that can leave the board unbootable (`BOOT.bin`, U-Boot environment,
device tree, kernel) is done only with the build host and its console
attached, and a known-good SD image to restore.

## System states

```mermaid
stateDiagram-v2
    [*] --> OFF
    OFF --> BOOTING: power applied
    BOOTING --> IDLE: Linux, network and service up
    BOOTING --> HUNG: no console output
    IDLE --> SWITCHING: mode request
    SWITCHING --> ACTIVE: new module verified
    SWITCHING --> ACTIVE: failure, prior module or null-v1 restored
    SWITCHING --> DEGRADED: failure, nothing restored
    ACTIVE --> SWITCHING: mode request
    ACTIVE --> IDLE: stop
    DEGRADED --> SWITCHING: mode request
    ACTIVE --> HUNG: PS stalls
    HUNG --> BOOTING: reset or power cycle
    IDLE --> OFF: power removed
    ACTIVE --> OFF: power removed
```

| State | Meaning | PL contents | Operator sees |
|---|---|---|---|
| OFF | no power | none | nothing |
| BOOTING | FSBL loads the static design, U-Boot loads kernel, device tree and ramdisk, services start | static shell with `null-v1` | unreachable, then reachable |
| IDLE | service up, radio configurable, no stream | `null-v1` | status page, controls |
| ACTIVE | a personality is loaded and streaming, or a capture is running | the selected module | live spectrum, audio or capture progress |
| SWITCHING | DFX transaction in progress, streams gated | changing | switching indicator, buffers reset |
| DEGRADED | last switch failed and no module could be restored | static shell, partition held in reset | failing stage and log reference |
| HUNG | PS stalled, no network or console | any | board absent |

`null-v1` is the initial module in the boot bitstream.  It does nothing except
provide the health and transport test; every processing block replaces it on
request.  If a block is later proven correct and becomes the general case, it
may take over as the boot module; the state table then changes accordingly.

Power removal is destructive only to a mode selection: PL configuration is
volatile and the FSBL restores the boot design on every reset, so the board
always comes back to BOOTING with nothing to repair.  The SD card is written
only while `make flash` runs; do not remove power then.

## Operational scenarios

### S1: power up and connect

| Item | Detail |
|---|---|
| Actor | operator |
| Precondition | SD card with a matching boot bundle inserted; laptop connected over USB |
| Steps | power the board; wait for the network; open the board's name in a browser |
| Outcome | status page shows firmware and build IDs, loaded module, FPGA manager state, radio state |
| Failure | no network: developer connects the console (see S8) |

The root filesystem starts the device service on port 80 of the USB
address; it also provides SSH and the mDNS name.  It starts no `iiod` and
no other web server.

### S2: configure the radio

| Item | Detail |
|---|---|
| Actor | operator |
| Precondition | state IDLE or ACTIVE |
| Steps | set center frequency, sample rate, RF bandwidth, gain mode and gain, antenna port |
| Outcome | the service validates the request, applies it through the AD9363 IIO interface, reports the actual values |
| Failure | out-of-range value: rejected with a reason.  Values outside 325 MHz to 3.8 GHz or above 20 MHz bandwidth are accepted but flagged as unguaranteed |

Receive only.  There is no transmit control in version 1.

### S3: switch personality

| Item | Detail |
|---|---|
| Actor | operator, through the browser; the service performs it |
| Precondition | no capture or transition active |
| Trigger | mode request naming an allow-listed personality |
| Outcome | new module loaded and verified, new stream epoch published, UI resumes |
| Effect | intentional data gap; the UI shows a switching state and resets waterfall and audio buffers |

The API service, not browser JavaScript, owns partial bitstream loading.  A
switch is a state machine:

```mermaid
stateDiagram-v2
    [*] --> RUNNING
    RUNNING --> SWITCHING: mode request, no capture or transition active

    state SWITCHING {
        direction LR
        [*] --> STOP_INGRESS
        STOP_INGRESS --> DRAIN
        DRAIN --> QUIESCED
        QUIESCED --> LOAD_RM
        LOAD_RM --> APPLY_OVERLAY
        APPLY_OVERLAY --> PROBE_AND_SELF_TEST
        PROBE_AND_SELF_TEST --> CONFIGURE
        CONFIGURE --> [*]
    }

    SWITCHING --> RUNNING: new stream epoch
    SWITCHING --> ROLLBACK: any failure
    ROLLBACK --> RUNNING: previous RM or null-v1 restored, new stream epoch
    ROLLBACK --> DEGRADED: nothing restored
```

1. Reject a request while a capture or transition is active, and one whose
   partial image or overlay does not match its hash in the manifest.  Nothing
   has been touched at that point, so a running stream keeps running.
2. Close the static ingress gate and ask the RM to quiesce, with a short
   explicit timeout.  Mark the current WebSocket stream discontinuous.
3. Stop the affected DMA stream and remove the old RM's device tree overlay
   and driver before programming the new partial bitstream.
4. Load only the allow-listed image through the Linux FPGA manager over
   PCAP, then apply the matching overlay when the RM needs a driver node.  The manager's `flags` must read
   1 before the load and go back to 0 after it; see "Partial loads need the
   manager's `flags` set" in `hardware-design.md`.
5. Read module ID and ABI version from the fixed identity register and compare
   them with the manifest; run a short self-test with a known pattern.
6. Apply user settings, re-arm DMA, open the ingress gate and publish a new
   stream epoch to clients.
7. On any failure, gate the stream, report the failing stage and kernel log
   reference, and restore the module that ran before with the parameters
   it had, or `null-v1` when that fails.  Restart the stream of the restored
   module under a new epoch.  Never leave DMA running against an unknown PL
   configuration.

Rules that hold at every step:

- the browser names a personality, never a file path
- the service loads a bundle only if its static build ID matches the booted
  static shell: a partial image is built against one exact static design, so
  the ID of that build must equal the ID the running design reports through
  `axi_sysid` (see
  "Artifact traceability" in `project-definition.md`)
- every PL driver is unbound before reprogramming; see "Loading bitstreams
  safely" in `hardware-design.md`

### S4: watch a spectrum

| Item | Detail |
|---|---|
| Actor | operator |
| Precondition | S2 done; personality `spectrum-v1` selected through S3 |
| Steps | open the spectrum view |
| Outcome | live spectrum and waterfall rows over the WebSocket at a bounded rate |
| Failure | overruns or drops appear in the status counters; the stream continues |

### S5: listen to narrowband FM

| Item | Detail |
|---|---|
| Actor | operator |
| Precondition | `nbfm-v1` selected through S3 |
| Steps | set frequency and channel parameters; optionally enable audio playback |
| Outcome | audio level meter, and low-rate audio in the browser if enabled |
| Failure | audio underruns are counted and shown |

### S6: record IQ

| Item | Detail |
|---|---|
| Actor | operator |
| Precondition | `iq-record-v1` selected through S3; free storage sufficient for the requested length |
| Steps | choose decimation and duration; start; wait or stop early; download |
| Outcome | IQ file plus JSON metadata (frequency, rate, gain, module and build hashes, counters), saved by the browser to the laptop |
| Failure | storage or duration limit exceeded: request rejected before start.  Mode switches are refused while a capture runs |

Captures are bounded.  The browser never receives raw AD936x-rate samples.
The board only stages a capture until it is downloaded; permanent storage is
the laptop's.

### S7: recover from a failed switch

| Item | Detail |
|---|---|
| Trigger | any failure in the S3 sequence |
| System response | gate streams, restore the prior module with its parameters, or `null-v1` when that fails, and restart the stream |
| Operator sees | a message with the mode asked for, the failing stage, the reason, a kernel log reference and what is running now |
| Operator action | retry the switch, pick another mode, or report the log |
| If nothing can be restored | DEGRADED with no module loaded; a mode request may recover, otherwise a power cycle restores the boot design |

### S8: recover a hung board

Applies to developers and maintainers.

| Item | Detail |
|---|---|
| Symptom | no ping, no console output, board absent from `lsusb` |
| Cause class | an unanswered AXI access to the PL stalls the CPU forever (no bus timeout) |
| Recovery | `xsdb` system reset over the DEBUG cable, or U-Boot `reset`, or a power cycle |
| Data at risk | none; no flash is written |

The command sequence and the SD controller caveat are in "Recovering a hung
board" in `hardware-design.md`.

### S9: develop and deploy a change

| Change | Path | Console needed |
|---|---|---|
| UI | edit on the build host; dev server reloads; proxy to the board or the mock backend | no |
| Device service | cross-compile on the build host, deploy over SSH, restart | no |
| Partial module (RM) | build with Vivado on the build host, deploy image and overlay over SSH, switch through S3 | no |
| Static design, kernel, device tree, `BOOT.bin` | `make` targets, then replace files on the SD card | yes, plus a known-good SD image |

The device service follows the root filesystem's toolchain, not the kernel's.
The root filesystem lives in RAM and holds the service and the UI as built
by `make rootfs`.  A deployed service replaces that copy until the next
reboot; to keep a change, build a new bundle and flash it.

### S10: update or roll back boot files

Applies to maintainers.

1. Commit, then build the bundle (`make bundle`).
2. Run `make flash`: it snapshots the card, shows the changes, and on `yes`
   replaces the whole card with the bundle, so bitstream, kernel and device
   tree always change together.  See "Flashing the SD card" in `build.md`.
3. Reboot with the console attached and run `make smoke`.
4. To roll back, restore the snapshot on another machine; a bad `BOOT.bin`
   leaves no U-Boot prompt but the card stays rewritable.

## Constraints on operation

| Area | Rule |
|---|---|
| Transmit | none in version 1; RX-only default, conservative gain and bandwidth controls |
| Trust | single-user appliance on a point-to-point USB link; no authentication; never bridged or routed onto another network |
| Remote access | development only through SSH to the build host over an authenticated private VPN; the board itself is never reachable from the VPN |
| PL reprogramming | only through the service's transaction; never over JTAG under running Linux |
| Artifacts | only a bundle matching the booted static build ID may load |
| Limits | see "Provisional limits"; requests beyond them are rejected before start |
| Boot files | changed only with console attached and a restorable SD image |

## Board naming

Goal: the operator types a friendly name, not an address, and it works with no
laptop configuration.

| Item | Decision |
|---|---|
| Finished product | mDNS name, `<board-name>.local`, served by the board |
| Fallback | the fixed board address on the RNDIS link, kept working |
| Development | unchanged: the build host proxies to the fixed address |

Feasibility needs three things, all confirmed 2026-10-05 with the vendor
ramdisk:

| Need | State |
|---|---|
| mDNS responder on the board | present: `avahi-daemon` announces `pluto.local` and `_iio._tcp`; a unicast query from the build host returns the board's fixed RNDIS address |
| Laptop address with no setup | present: `udhcpd` on `usb0` leases one fixed address, a pool of one |
| Laptop resolves `.local` over the USB link | confirmed: `ping pluto.local` from the Ubuntu laptop on the OTG port answers, with no laptop configuration |

The source-built root filesystem keeps the responder and the name `pluto`
(`pluto.local` resolved from the build host 2026-11-15); it no longer
announces `_iio._tcp`.  A custom `<board-name>` is one line,
`BR2_TARGET_GENERIC_HOSTNAME` in `sw/rootfs/configs/plutosky_defconfig`.

## Provisional limits

Artificial starting values so the first implementation has bounds.  Tune them
after the first stable data path is measured.

| Limit | Value | Applies to |
|---|---|---|
| Capture duration | 10 s | S6 |
| Capture size | 64 MiB | S6 |
| Staged captures | 1; a new capture replaces the old one once it has been downloaded, or on request | S6 |
| Free-space reserve | 128 MiB of the RAM filesystem stays free | S6 |
| Spectrum output rate | 10 rows per second | S4 |
| Audio format | 16 kHz, mono, 16 bit | S5 |
| Quiesce timeout | 1 s | S3 |
| Supported sample rate | 2.083 to 30.72 MSPS; higher rates up to 61.44 MSPS are accepted but flagged | S2 |

Staged captures live in the board's RAM filesystem, so a reboot deletes them.
Download before power-off.

## Availability of scenarios by phase

| Scenario | Phase | Status |
|---|---|---|
| S8 recover a hung board | Pre-1 | works today |
| S10 update or roll back boot files | 0 | works today, by hand and with `make` targets |
| S1 power up and connect | 0 | radio and SSH work; service and UI planned |
| S2 configure the radio | 2 | IIO works over SSH; API and UI planned |
| S3 switch personality with `null-v1` | 1 | next |
| S9 develop and deploy a change | 2 | build path works; service deploy planned |
| S4 spectrum | 3 | not started |
| S5 NBFM, S6 IQ record | 4 | not started |
| S7 failed switch recovery | 5 | not started |

## Open questions

- whether Windows support is ever added, and what its RNDIS and mDNS behavior
  requires
