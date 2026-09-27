# PlutoSky verification

How a build and a booted board are checked.  This is the seed of the project
verification plan; requirement traceability will be added alongside the
requirements document.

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

The board has no `sftp-server`, so copy captures with
`ssh <board> 'cat /tmp/cap.bin' > cap.bin` rather than `scp`.

Writing to a sysfs path that does not exist reports `Permission denied`, not
`No such file`, because sysfs will not create files.  A stale `iio:deviceN`
index is the usual cause.

## DFX kernel checks

    uname -a                          # build identity
    ls /sys/kernel/debug/fpga/fpga0/  # FPGA manager debugfs
    ls /sys/kernel/config/device-tree/overlays/
    ls /sys/class/fpga_region/

## Planned

- `tools/smoke-test.sh`: run the on-board checks above over SSH and report pass
  or fail per step
- ten-cold-boot run for the Phase 0 exit criterion
- simulation testbenches for the static shell stream gate and `null-v1`
