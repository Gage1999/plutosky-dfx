#!/usr/bin/env bash
# Package BOOT.bin for SD boot: vendor FSBL, the PlutoSky bitstream, vendor U-Boot
# The FSBL and U-Boot payloads are carved out of the hash-pinned vendor BOOT.bin
# Usage: tools/make-boot.sh <vendor-BOOT.bin> <system_top.bit> <toolchain-prefix> <out-dir>

set -euo pipefail

vendor_boot="${1:?vendor BOOT.bin}"
bitstream="${2:?system_top.bit}"
cross_prefix="${3:?toolchain prefix, e.g. .../bin/arm-linux-gnueabihf-}"
out_dir="${4:?output directory}"
bootgen="${BOOTGEN:-bootgen}"

vendor_sha256=15eb0a49dbfe428264c033e53b540f7fc5ed3214bfa6db96dda168ac30828745
# offsets below are only valid for this exact vendor image
if [ "$(sha256sum "$vendor_boot" | cut -d' ' -f1)" != "$vendor_sha256" ]; then
  echo "make-boot: $vendor_boot is not the pinned vendor BOOT.bin" >&2
  exit 1
fi

mkdir -p "$out_dir"
out_dir="$(cd "$out_dir" && pwd)"
work_dir="$out_dir/boot-work"
rm -rf "$work_dir"
mkdir -p "$work_dir"

# partition header offsets and lengths are in 32-bit words
dd if="$vendor_boot" of="$work_dir/fsbl.bin" \
  bs=4 skip=$((0x5c0)) count=$((0x6002)) status=none
dd if="$vendor_boot" of="$work_dir/u-boot.bin" \
  bs=4 skip=$((0x9abc0)) count=$((0x196e5)) status=none

# bootgen needs ELF metadata for the FSBL: given the raw binary it writes
# fsbl_length=0 into the boot header and still reports success
(
  cd "$work_dir"
  "${cross_prefix}objcopy" -I binary -O elf32-littlearm -B arm \
    --rename-section .data=.text,alloc,load,readonly,code,contents \
    fsbl.bin fsbl-payload.o
  "${cross_prefix}ld" -Ttext=0x0 -e 0x0 -o fsbl-wrapped.elf fsbl-payload.o
)

# bootgen records the partition file basenames in the image header, so the
# bitstream must be staged as system_top.bit to reproduce the same BOOT.bin
cp "$bitstream" "$work_dir/system_top.bit"
cat > "$work_dir/boot.bif" <<'EOF'
plutosky:
{
    [bootloader] fsbl-wrapped.elf
    system_top.bit
    [load=0x04000000, startup=0x04000000] u-boot.bin
}
EOF

(cd "$work_dir" && "$bootgen" -arch zynq -image boot.bif -o "$out_dir/BOOT.bin" -w on) > "$work_dir/bootgen.log"

# a zero FSBL length in the boot header means bootgen took the raw FSBL path
fsbl_length="$(od -An -t x4 -j $((0x34)) -N 4 "$out_dir/BOOT.bin" | tr -d ' ')"
if [ "$fsbl_length" != "00018008" ]; then
  echo "make-boot: boot header fsbl_length is 0x$fsbl_length, expected 0x00018008" >&2
  exit 1
fi

echo "make-boot: $out_dir/BOOT.bin"
