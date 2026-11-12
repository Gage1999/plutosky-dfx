#!/usr/bin/env python3
"""Exercise the static shell, null-v1 and the egress DMA on the board over SSH.

Drives the registers with busybox devmem and lets the egress DMA write into
the reserved-memory region named in the board's device tree, then reads the
frames back and checks them. The RM is left in reset with both gates closed.
Exit status: 0 all passed, 1 a check failed, 2 the board was not reachable.
"""

import argparse
import os
import struct
import subprocess
import sys


# make exports unset variables as empty strings, so empty means unset
HOST = os.environ.get("PLUTO_HOST") or "pluto"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", HOST]
# busybox on the board has no timeout, so a hung remote loop is bounded here
COMMAND_TIMEOUT = 180

SHELL = 0x44A00000
RM = 0x44A20000
DMA = 0x7C440000
RESERVED_NODE = "/proc/device-tree/reserved-memory/rm-egress-test@*"

SHELL_MAGIC = SHELL + 0x000
SHELL_VERSION = SHELL + 0x004
SHELL_RM_ABI = SHELL + 0x008
SHELL_CONTROL = SHELL + 0x010
SHELL_STATUS = SHELL + 0x014
SHELL_EGRESS_FRAME_BYTES = SHELL + 0x018
SHELL_IRQ_STATUS = SHELL + 0x020
SHELL_INGRESS_BEATS = SHELL + 0x040
SHELL_INGRESS_DROPPED = SHELL + 0x048
SHELL_EGRESS_FRAMES = SHELL + 0x050
SHELL_FRAMING_ERRORS = SHELL + 0x064
SHELL_CDC_OVERFLOWS = SHELL + 0x068

CONTROL_INGRESS_OPEN = 1 << 0
CONTROL_EGRESS_OPEN = 1 << 1
CONTROL_RM_RESET = 1 << 2
CONTROL_BOTH_CHANNELS = 3 << 4
STATUS_EGRESS_ACTIVE = 1 << 1
STATUS_DECOUPLED = 1 << 2
STATUS_EGRESS_FAULT = 1 << 5
IRQ_EGRESS_FRAMING_ERROR = 1 << 0

RM_MAGIC = RM + 0x000
RM_ABI_VERSION = RM + 0x004
RM_MODULE_ID = RM + 0x008
RM_SCRATCH = RM + 0x01C
RM_CONTROL = RM + 0x020
RM_STATUS = RM + 0x024
RM_FRAME_BYTES = RM + 0x028
RM_SELFTEST_SIGNATURE = RM + 0x030
RM_INPUT_BEATS = RM + 0x040
RM_FRAMES_OUT = RM + 0x048
RM_FRAMES_DROPPED = RM + 0x050
NULL_PAYLOAD_WORDS = RM + 0x108

RM_RUN = 1 << 0
RM_SELFTEST_START = 1 << 1
RM_IDLE = 1 << 0
RM_SELFTEST_PASS = 1 << 2

DMA_IDENTIFICATION = DMA + 0x00C
DMA_IRQ_PENDING = DMA + 0x084
DMA_IRQ_SOURCE = DMA + 0x088
DMA_CONTROL = DMA + 0x400
DMA_TRANSFER_SUBMIT = DMA + 0x408
DMA_FLAGS = DMA + 0x40C
DMA_DEST_ADDRESS = DMA + 0x410
DMA_X_LENGTH = DMA + 0x418
DMA_TRANSFER_COMPLETED = 1 << 1
DMA_FLAG_TLAST = 1 << 1

FRAME_MAGIC = 0x594B5350
SHELL_MAGIC_VALUE = 0x4C485350
DMA_IDENT_VALUE = 0x444D4143
ABI_1_0 = 0x100
NULL_V1_MODULE_ID = 1
NULL_V1_SIGNATURE = 0xD8E44FA1
PAYLOAD_FORMAT_TEST_U64 = 1
HEADER_BYTES = 32
FLAG_DISCONTINUITY = 1 << 0
# one slot holds the largest frame the ABI allows
SLOT_BYTES = 65536
POISON = 0xDEADBEEF
POLL_LIMIT = 2000

# sourced at the top of every remote script
PRELUDE = f"""
set -e
r() {{ devmem $1 32; }}
w() {{ devmem $1 32 $2; }}
# wait for the transfer in flight, then clear its completion flag
dma_wait() {{
  t=0
  until [ $(( $(r {DMA_IRQ_SOURCE}) & {DMA_TRANSFER_COMPLETED} )) -ne 0 ]; do
    t=$((t + 1))
    if [ $t -gt {POLL_LIMIT} ]; then echo "error=dma timeout at $1"; exit 0; fi
  done
  w {DMA_IRQ_PENDING} {DMA_TRANSFER_COMPLETED}
}}
# dma_arm ADDRESS BYTES
dma_arm() {{
  w {DMA_DEST_ADDRESS} $1
  w {DMA_X_LENGTH} $(($2 - 1))
  w {DMA_FLAGS} {DMA_FLAG_TLAST}
  w {DMA_TRANSFER_SUBMIT} 1
}}
"""


class BoardUnreachable(Exception):
    pass


class CheckFailed(Exception):
    pass


def remote(script):
    """Run a shell script on the board and return its stdout.

    Raises BoardUnreachable on SSH failure or timeout, CheckFailed if the
    script itself fails.
    """
    try:
        result = subprocess.run(SSH + [PRELUDE + script], capture_output=True,
                                timeout=COMMAND_TIMEOUT)
    except subprocess.TimeoutExpired as error:
        raise BoardUnreachable(f"timed out after {COMMAND_TIMEOUT} s") from error
    # ssh itself exits 255; anything else is the remote script's status
    if result.returncode == 255:
        raise BoardUnreachable(result.stderr.decode(errors="replace").strip())
    if result.returncode != 0:
        raise CheckFailed(f"remote script failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout.decode(errors="replace")


def remote_values(script):
    """Run a script that prints name=value lines and return them as a dict of ints."""
    values = {}
    for line in remote(script).splitlines():
        name, _, value = line.partition("=")
        if name == "error":
            raise CheckFailed(value)
        values[name] = int(value, 0)
    return values


def read_regs(**addresses):
    """Read 32-bit registers in one round trip; returns {name: value}."""
    return remote_values("\n".join(f'echo "{name}=$(r {address})"'
                                   for name, address in addresses.items()))


def read_counters(**addresses):
    """Read 64-bit counters by the high, low, high rule; returns {name: value}."""
    script = "\n".join(f'echo "{name}_h1=$(r {address + 4})"; echo "{name}_l=$(r {address})"; '
                       f'echo "{name}_h2=$(r {address + 4})"' for name, address in addresses.items())
    for _ in range(3):
        raw = remote_values(script)
        if all(raw[f"{name}_h1"] == raw[f"{name}_h2"] for name in addresses):
            return {name: raw[f"{name}_h1"] << 32 | raw[f"{name}_l"] for name in addresses}
    raise CheckFailed("64-bit counter read kept tearing")


def write_reg(address, value):
    remote(f"w {address} {value}")


def reserved_region():
    """Return (address, size) of the reserved-memory region for egress frames."""
    try:
        raw = remote(f"hexdump -v -e '1/1 \"%02x\"' {RESERVED_NODE}/reg").strip()
    except CheckFailed as error:
        raise CheckFailed("no rm-egress-test reserved-memory node in the running "
                          "device tree") from error
    address, size = struct.unpack(">II", bytes.fromhex(raw))
    return address, size


def read_memory(address, size):
    """Read size bytes of physical memory, a 32-bit word at a time."""
    words = remote(f"a={address}; while [ $a -lt {address + size} ]; do r $a; a=$((a + 4)); done")
    return b"".join(struct.pack("<I", int(word, 16)) for word in words.split())


def poison_script(address, size):
    """Shell lines marking the first and last word of a buffer as not yet written."""
    return f"w {address} {POISON}\nw {address + size - 4} {POISON}\n"


def release_rm():
    """Cycle RM_RESET and wait for the decoupler to let go."""
    write_reg(SHELL_CONTROL, CONTROL_RM_RESET)
    write_reg(SHELL_CONTROL, 0)
    status = read_regs(status=SHELL_STATUS)["status"]
    if status & STATUS_DECOUPLED:
        raise CheckFailed(f"still decoupled after releasing RM_RESET: STATUS {status:#x}")


def park():
    """Leave the board as it is after boot: DMA off, gates closed, RM in reset."""
    remote(f"w {SHELL_CONTROL} {CONTROL_RM_RESET}\nw {DMA_CONTROL} 0\n"
           f"w {SHELL_IRQ_STATUS} 0xFFFFFFFF\n")


def expect(problems, name, value, expected):
    if value != expected:
        problems.append(f"{name} is {value:#x}, expected {expected:#x}")


def check_identity(_region, _args):
    """Shell, DMA and RM answer with the documented identity; self-test passes."""
    regs = read_regs(magic=SHELL_MAGIC, version=SHELL_VERSION, rm_abi=SHELL_RM_ABI,
                     dma_ident=DMA_IDENTIFICATION)
    problems = []
    expect(problems, "shell MAGIC", regs["magic"], SHELL_MAGIC_VALUE)
    expect(problems, "shell VERSION", regs["version"], ABI_1_0)
    expect(problems, "shell RM_ABI", regs["rm_abi"], ABI_1_0)
    expect(problems, "DMA IDENTIFICATION", regs["dma_ident"], DMA_IDENT_VALUE)
    if problems:
        return problems, ""

    release_rm()
    scratch = 0x5A5AA5A5
    remote(f"w {RM_SCRATCH} {scratch}\nw {RM_CONTROL} {RM_SELFTEST_START}\n")
    regs = read_regs(magic=RM_MAGIC, abi=RM_ABI_VERSION, module=RM_MODULE_ID, scratch=RM_SCRATCH,
                     status=RM_STATUS, signature=RM_SELFTEST_SIGNATURE)
    expect(problems, "RM MAGIC", regs["magic"], FRAME_MAGIC)
    expect(problems, "RM ABI_VERSION", regs["abi"], ABI_1_0)
    expect(problems, "RM MODULE_ID", regs["module"], NULL_V1_MODULE_ID)
    expect(problems, "RM SCRATCH", regs["scratch"], scratch)
    expect(problems, "RM STATUS", regs["status"], RM_IDLE | RM_SELFTEST_PASS)
    expect(problems, "RM SELFTEST_SIGNATURE", regs["signature"], NULL_V1_SIGNATURE)
    return problems, f"self-test signature {regs['signature']:#010x}"


def frame_problems(frame, index, frame_bytes, expected_flags=0):
    """Check one null-v1 frame against the ABI header and the TEST_U64 payload."""
    (magic, abi_major, abi_minor, header_bytes, flags, module_id, payload_format, sequence,
     _first_sample_index, payload_bytes, samples_per_frame) = struct.unpack_from("<IBBBBHHIQII", frame)
    label = f"frame {index}"
    if magic == POISON:
        return [f"{label}: buffer was not written"]
    problems = []
    expect(problems, f"{label} magic", magic, FRAME_MAGIC)
    expect(problems, f"{label} abi", abi_major << 8 | abi_minor, ABI_1_0)
    expect(problems, f"{label} header_bytes", header_bytes, HEADER_BYTES)
    expect(problems, f"{label} flags", flags, expected_flags)
    expect(problems, f"{label} module_id", module_id, NULL_V1_MODULE_ID)
    expect(problems, f"{label} payload_format", payload_format, PAYLOAD_FORMAT_TEST_U64)
    expect(problems, f"{label} sequence", sequence, index)
    expect(problems, f"{label} payload_bytes", payload_bytes, frame_bytes - HEADER_BYTES)
    expect(problems, f"{label} input_samples_per_frame", samples_per_frame, 0)
    words = struct.unpack_from(f"<{(frame_bytes - HEADER_BYTES) // 8}Q", frame, HEADER_BYTES)
    wrong = [k for k, word in enumerate(words) if word != (sequence << 32 | k)]
    if wrong:
        problems.append(f"{label}: {len(wrong)} payload words wrong, first at word {wrong[0]}")
    return problems


def check_frames(region, args):
    """Frames from null-v1 reach memory intact, in sequence, with matching counters."""
    base, size = region
    count = args.frames
    if (count + 1) * SLOT_BYTES > size:
        return [f"{count} frames and a spare slot do not fit in {size} bytes"], ""
    release_rm()
    if args.payload_words is not None:
        write_reg(NULL_PAYLOAD_WORDS, args.payload_words)
    frame_bytes = read_regs(frame_bytes=RM_FRAME_BYTES)["frame_bytes"]
    before = read_counters(ingress=SHELL_INGRESS_BEATS, dropped=SHELL_INGRESS_DROPPED,
                           egress=SHELL_EGRESS_FRAMES, rm_input=RM_INPUT_BEATS)
    before.update(read_regs(framing=SHELL_FRAMING_ERRORS, overflows=SHELL_CDC_OVERFLOWS))

    spare = base + count * SLOT_BYTES
    script = "".join(poison_script(base + i * SLOT_BYTES, frame_bytes) for i in range(count))
    # service start order: frame size, DMA, egress, RUN, then ingress.
    # service stop order: ingress, RUN, wait for idle, egress, DMA
    script += f"""
w {SHELL_EGRESS_FRAME_BYTES} {frame_bytes}
w {DMA_CONTROL} 1
w {DMA_IRQ_PENDING} 3
dma_arm {base} {frame_bytes}
w {SHELL_CONTROL} {CONTROL_EGRESS_OPEN | CONTROL_BOTH_CHANNELS}
w {RM_CONTROL} {RM_RUN}
w {SHELL_CONTROL} {CONTROL_EGRESS_OPEN | CONTROL_BOTH_CHANNELS | CONTROL_INGRESS_OPEN}
i=0
while [ $i -lt {count} ]; do
  dma_wait $i
  i=$((i + 1))
  if [ $i -lt {count} ]; then dma_arm $(({base} + i * {SLOT_BYTES})) {frame_bytes}; fi
done
w {SHELL_CONTROL} {CONTROL_EGRESS_OPEN | CONTROL_BOTH_CHANNELS}
w {RM_CONTROL} 0
drained=0
if [ $(( $(r {RM_STATUS}) & {RM_IDLE} )) -eq 0 ]; then
  # a frame is waiting at the gate and has to leave before the RM can idle
  dma_arm {spare} {frame_bytes}
  dma_wait drain
  drained=1
fi
echo "drained=$drained"
echo "rm_status=$(r {RM_STATUS})"
w {SHELL_CONTROL} 0
echo "shell_status=$(r {SHELL_STATUS})"
w {DMA_CONTROL} 0
"""
    run = remote_values(script)
    after = read_counters(ingress=SHELL_INGRESS_BEATS, dropped=SHELL_INGRESS_DROPPED,
                          egress=SHELL_EGRESS_FRAMES, rm_input=RM_INPUT_BEATS,
                          rm_frames=RM_FRAMES_OUT, rm_dropped=RM_FRAMES_DROPPED)
    after.update(read_regs(framing=SHELL_FRAMING_ERRORS, overflows=SHELL_CDC_OVERFLOWS))

    problems = []
    sent = count + run["drained"]
    expect(problems, "RM STATUS after quiesce", run["rm_status"] & RM_IDLE, RM_IDLE)
    expect(problems, "EGRESS_ACTIVE after close", run["shell_status"] & STATUS_EGRESS_ACTIVE, 0)
    expect(problems, "EGRESS_FRAMES delta", after["egress"] - before["egress"], sent)
    expect(problems, "RM FRAMES_OUT", after["rm_frames"], sent)
    expect(problems, "RM FRAMES_DROPPED", after["rm_dropped"], 0)
    expect(problems, "INGRESS_DROPPED delta", after["dropped"] - before["dropped"], 0)
    expect(problems, "EGRESS_FRAMING_ERRORS delta", after["framing"] - before["framing"], 0)
    expect(problems, "CDC_OVERFLOWS delta", after["overflows"] - before["overflows"], 0)
    beats = after["ingress"] - before["ingress"]
    expect(problems, "RM INPUT_BEATS delta", after["rm_input"] - before["rm_input"], beats)
    if beats == 0:
        problems.append("no ingress beats: is the ADC running?")

    last_index = 0
    for i in range(count):
        frame = read_memory(base + i * SLOT_BYTES, frame_bytes)
        # the ingress gate opens just after frame 0 starts, and its first
        # beat carries discontinuity into the next frame only
        flags = FLAG_DISCONTINUITY if i == 1 else 0
        problems += frame_problems(frame, i, frame_bytes, flags)
        index = struct.unpack_from("<Q", frame, 16)[0]
        if index < last_index:
            problems.append(f"frame {i}: first_sample_index went backwards")
        last_index = index
    if count > 1 and last_index == 0:
        problems.append("first_sample_index stayed 0 with the ingress gate open")
    detail = (f"{count} frames of {frame_bytes} bytes, {beats} input beats, "
              f"last first_sample_index {last_index}")
    if run["drained"]:
        detail += "; one extra frame drained at quiesce"
    return problems[:12], detail


def check_framing(region, _args):
    """A frame shorter than EGRESS_FRAME_BYTES is padded, counted and closes the gate."""
    base, _size = region
    release_rm()
    frame_bytes = read_regs(frame_bytes=RM_FRAME_BYTES)["frame_bytes"]
    enforced = 2 * frame_bytes
    if enforced > SLOT_BYTES:
        return [f"reset FRAME_BYTES {frame_bytes} is too large for this check"], ""
    before = read_regs(framing=SHELL_FRAMING_ERRORS)
    run = remote_values(poison_script(base, enforced) + f"""
w {SHELL_IRQ_STATUS} {IRQ_EGRESS_FRAMING_ERROR}
w {SHELL_EGRESS_FRAME_BYTES} {enforced}
w {DMA_CONTROL} 1
w {DMA_IRQ_PENDING} 3
dma_arm {base} {enforced}
w {SHELL_CONTROL} {CONTROL_EGRESS_OPEN}
w {RM_CONTROL} {RM_RUN}
dma_wait framing
echo "control=$(r {SHELL_CONTROL})"
echo "status=$(r {SHELL_STATUS})"
echo "irq=$(r {SHELL_IRQ_STATUS})"
echo "framing=$(r {SHELL_FRAMING_ERRORS})"
""")
    buffer = read_memory(base, enforced)
    problems = []
    expect(problems, "EGRESS_OPEN after the error", run["control"] & CONTROL_EGRESS_OPEN, 0)
    expect(problems, "EGRESS_FAULT", run["status"] & STATUS_EGRESS_FAULT, STATUS_EGRESS_FAULT)
    expect(problems, "IRQ_STATUS framing cause", run["irq"] & IRQ_EGRESS_FRAMING_ERROR,
           IRQ_EGRESS_FRAMING_ERROR)
    expect(problems, "EGRESS_FRAMING_ERRORS delta", run["framing"] - before["framing"], 1)
    problems += frame_problems(buffer, 0, frame_bytes)
    if any(buffer[frame_bytes:]):
        problems.append("padding after the short frame is not all zero")
    return problems, f"{frame_bytes}-byte frame padded to {enforced}, gate closed itself"


CHECKS = (
    ("identity", check_identity),
    ("frames", check_frames),
    ("framing", check_framing),
)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--frames", type=int, default=8, metavar="N",
                        help="frames to capture in the frames check (default 8)")
    parser.add_argument("--payload-words", type=int, metavar="N",
                        help="set null-v1 PAYLOAD_WORDS for the frames check")
    args = parser.parse_args()

    try:
        region = reserved_region()
    except BoardUnreachable as error:
        print(f"shell-test: board {HOST} not reachable: {error}", file=sys.stderr)
        return 2
    except CheckFailed as error:
        print(f"shell-test: {error}", file=sys.stderr)
        return 1

    print(f"shell-test: {HOST}, frame memory {region[1] // 1024} KiB at {region[0]:#010x}")
    passed = True
    try:
        for name, check in CHECKS:
            try:
                problems, detail = check(region, args)
            except CheckFailed as error:
                problems, detail = [str(error)], ""
            passed = passed and not problems
            print(f"  {'FAIL' if problems else 'PASS'}  {name:9} {detail}")
            for problem in problems:
                print(f"        {problem}")
        park()
    except BoardUnreachable as error:
        print(f"shell-test: board stopped answering: {error}", file=sys.stderr)
        return 2
    print(f"shell-test: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
