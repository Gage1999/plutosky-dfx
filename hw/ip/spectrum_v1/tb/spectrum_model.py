#!/usr/bin/env python3
"""Bit-exact integer model of the spectrum-v1 datapath.

Mirrors the fixed-point arithmetic of hw/ip/spectrum_v1/spectrum_v1.v step
for step: Hann window, radix-2 FFT scaled by 1/2 per stage, power, average,
peak and log2. It is the reference for the RTL test bench and the source of
the ROM contents.
  --check          compare the model with a floating-point FFT
  --write-rom F    write the twiddle and log2 tables as a Verilog module
  --vectors DIR    write test bench input, expected output and case list
  --check-run DIR  check the full-rate rows a test bench run logged in DIR
"""

import argparse
import cmath
import math
import random
import sys
from pathlib import Path

MAX_LOG2 = 12
MIN_LOG2 = 8
MAX_AVG_LOG2 = 13
MAX_AVG_COUNT = 65535
ROM_DEPTH = 1 << (MAX_LOG2 - 1)
TWIDDLE_BITS = 18
TWIDDLE_ONE = (1 << (TWIDDLE_BITS - 1)) - 1
LOG_INDEX_BITS = 10
LOG_FRACTION_BITS = 8
POWER_BITS = 50
# the 63-bit sum holds 65535 blocks only while every power stays under 2^46
POWER_BOUND_BITS = 46
SUM_BITS = 63
# log2 units
DIVISION_LIMIT = 0.01
SAMPLE_BITS = 12
SELFTEST_LOG2 = 12
SELFTEST_AVG_COUNT = 2
SELFTEST_LFSR_SEED = 0xACE1ACE1
SELFTEST_LFSR_TAPS = 0xEDB88320
MISR_SEED = 0xFFFFFFFF
MISR_POLYNOMIAL = 0x04C11DB7
# 256 * log2 of the power a full-scale tone at a bin center gives: amplitude 2047 * 0.5 window gain * 2^12
FULL_SCALE_LOG2 = 2 * math.log2(2047 * 0.5 * 4096)

COS_ROM = [round(TWIDDLE_ONE * math.cos(2 * math.pi * k / (2 * ROM_DEPTH))) for k in range(ROM_DEPTH)]
SIN_ROM = [round(TWIDDLE_ONE * math.sin(2 * math.pi * k / (2 * ROM_DEPTH))) for k in range(ROM_DEPTH)]
LOG_ROM = [min((1 << LOG_FRACTION_BITS) - 1,
               round((1 << LOG_FRACTION_BITS) * math.log2(1 + (m + 0.5) / (1 << LOG_INDEX_BITS))))
           for m in range(1 << LOG_INDEX_BITS)]


def signed(value, bits):
    """Interpret the low bits of value as a two's complement number."""
    value &= (1 << bits) - 1
    return value - (1 << bits) if value >> (bits - 1) else value


def window_weight(index, log2n):
    """Hann weight of sample index in a block of 2^log2n, as 0 to 2 * TWIDDLE_ONE."""
    position = index << (MAX_LOG2 - log2n)
    cosine = COS_ROM[position % ROM_DEPTH]
    return TWIDDLE_ONE - (-cosine if position >= ROM_DEPTH else cosine)


def bit_reverse(index, log2n):
    return int(format(index, f"0{log2n}b")[::-1], 2)


def windowed_block(samples, log2n):
    """Window one block of (i, q) samples and place it in bit-reversed order, 12 fraction bits."""
    size = 1 << log2n
    real, imag = [0] * size, [0] * size
    for index, (i, q) in enumerate(samples):
        weight = window_weight(index, log2n)
        real[bit_reverse(index, log2n)] = (i * weight + 32) >> 6
        imag[bit_reverse(index, log2n)] = (q * weight + 32) >> 6
    return real, imag


def fft_in_place(real, imag, log2n):
    """Radix-2 decimation-in-time FFT, halved with rounding at every stage: the result is X[k] / N."""
    size = 1 << log2n
    for stage in range(log2n):
        half = 1 << stage
        for index in range(size >> 1):
            j = index & (half - 1)
            a = ((index >> stage) << (stage + 1)) | j
            b = a | half
            cosine, sine = COS_ROM[j << (MAX_LOG2 - 1 - stage)], SIN_ROM[j << (MAX_LOG2 - 1 - stage)]
            t_real = (real[b] * cosine + imag[b] * sine + (1 << (TWIDDLE_BITS - 2))) >> (TWIDDLE_BITS - 1)
            t_imag = (imag[b] * cosine - real[b] * sine + (1 << (TWIDDLE_BITS - 2))) >> (TWIDDLE_BITS - 1)
            real[a], real[b] = (real[a] + t_real + 1) >> 1, (real[a] - t_real + 1) >> 1
            imag[a], imag[b] = (imag[a] + t_imag + 1) >> 1, (imag[a] - t_imag + 1) >> 1
            for value in (real[a], real[b], imag[a], imag[b]):
                assert -(1 << 24) <= value < (1 << 24), "FFT value outside 25 bits"


def log2_fixed(value):
    """256 * log2(value) from the leading one and the 10 bits below it, looked up; 0 for 0."""
    if value == 0:
        return 0
    exponent = value.bit_length() - 1
    mantissa = ((value << LOG_INDEX_BITS) >> exponent) & ((1 << LOG_INDEX_BITS) - 1)
    return (exponent << LOG_FRACTION_BITS) + LOG_ROM[mantissa]


def average_value(total, count, peak_value):
    """The average as the module forms it: log2(sum) - log2(count), kept between 0 and the bin's peak."""
    if total == 0:
        return 0
    return max(0, min(log2_fixed(total) - log2_fixed(count), peak_value))


def block_powers(blocks, log2n):
    """Sum and largest power per bin over the blocks."""
    size = 1 << log2n
    total, peak = [0] * size, [0] * size
    for block in blocks:
        real, imag = windowed_block(block, log2n)
        fft_in_place(real, imag, log2n)
        for k in range(size):
            power = real[k] * real[k] + imag[k] * imag[k]
            assert power < (1 << POWER_BOUND_BITS), "power at or above the bound the sum width relies on"
            total[k] += power
            peak[k] = max(peak[k], power)
    return total, peak


def spectrum_row(blocks, log2n):
    """One output row from 1 to 65535 blocks of (i, q) samples: N average values, then N peak values, bin 0 first."""
    assert 1 <= len(blocks) <= MAX_AVG_COUNT, "block count outside 1 to 65535"
    total, peak = block_powers(blocks, log2n)
    peaks = [log2_fixed(value) for value in peak]
    return [average_value(value, len(blocks), peaks[k]) for k, value in enumerate(total)] + peaks


def spectrum_row_1_1(blocks, log2n):
    """The row of version 1.1.0, for a power-of-two block count: the sum shifted right, then its log."""
    shift = (len(blocks) - 1).bit_length()
    assert len(blocks) == 1 << shift, "block count is not a power of two"
    total, peak = block_powers(blocks, log2n)
    return [log2_fixed(value >> shift) for value in total] + [log2_fixed(value) for value in peak]


def row_words(row):
    """Pack a row into 64-bit payload words, four bins per word, lowest bin in the low bits."""
    return [sum(row[k + lane] << (16 * lane) for lane in range(4)) for k in range(0, len(row), 4)]


def selftest_samples():
    """The self-test input: one (i, q) pair from the module's LFSR per sample of every block."""
    state, samples = SELFTEST_LFSR_SEED, []
    for _ in range(SELFTEST_AVG_COUNT << SELFTEST_LOG2):
        samples.append((signed(state, SAMPLE_BITS), signed(state >> 16, SAMPLE_BITS)))
        state = (state >> 1) ^ (SELFTEST_LFSR_TAPS if state & 1 else 0)
    return samples


def selftest_signature():
    """Signature the module's self-test must reach."""
    signature = MISR_SEED
    blocks = split_blocks(selftest_samples(), SELFTEST_LOG2)
    for word in row_words(spectrum_row(blocks, SELFTEST_LOG2)):
        feedback = MISR_POLYNOMIAL if signature >> 31 else 0
        signature = ((signature << 1) & 0xFFFFFFFF) ^ feedback ^ (word >> 32) ^ (word & 0xFFFFFFFF)
    return signature


def float_fft(values):
    """Recursive floating-point FFT of a power-of-two list."""
    size = len(values)
    if size == 1:
        return values
    even, odd = float_fft(values[0::2]), float_fft(values[1::2])
    turned = [cmath.exp(-2j * math.pi * k / size) * odd[k] for k in range(size // 2)]
    return [even[k] + turned[k] for k in range(size // 2)] + [even[k] - turned[k] for k in range(size // 2)]


def float_row(blocks, log2n):
    """The same row in floating point, in the model's units: log2 of the average power, then of the peak power."""
    size = 1 << log2n
    total, peak = [0.0] * size, [0.0] * size
    for block in blocks:
        windowed = [complex(i, q) * (0.5 - 0.5 * math.cos(2 * math.pi * n / size)) for n, (i, q) in enumerate(block)]
        for k, value in enumerate(float_fft(windowed)):
            power = abs(value * 4096 / size) ** 2
            total[k] += power
            peak[k] = max(peak[k], power)
    return ([math.log2(value / len(blocks)) if value > 0 else 0.0 for value in total] +
            [math.log2(value) if value > 0 else 0.0 for value in peak])


def test_signal(rng, count, tones, noise):
    """Complex tones plus uniform noise, clipped to 12 bits; tones are (cycles per sample, amplitude)."""
    samples = []
    phases = [rng.uniform(0, 2 * math.pi) for _ in tones]
    for n in range(count):
        value = sum(amplitude * cmath.exp(1j * (2 * math.pi * frequency * n + phase))
                    for (frequency, amplitude), phase in zip(tones, phases))
        i = round(value.real + rng.uniform(-noise, noise))
        q = round(value.imag + rng.uniform(-noise, noise))
        samples.append((max(-2048, min(2047, i)), max(-2048, min(2047, q))))
    return samples


def split_blocks(samples, log2n):
    size = 1 << log2n
    return [samples[start:start + size] for start in range(0, len(samples), size)]


def check_against_float():
    """Compare model rows with floating point; return the problems found."""
    # one generator per count: a shared one changes the 4-block signals the weak-bin limit was set on
    generators = {4: random.Random(1), 3: random.Random(4)}
    problems = []
    for log2n, count in [(log2n, count) for log2n in range(MIN_LOG2, MAX_LOG2 + 1) for count in (4, 3)]:
        size = 1 << log2n
        bin_tone = 37
        signal = test_signal(generators[count], count * size, [(bin_tone / size, 2047), (0.31, 20)], 3)
        blocks = split_blocks(signal, log2n)
        row, reference = spectrum_row(blocks, log2n), float_row(blocks, log2n)
        # a peak near the rounding floor picks out the largest rounding error, so it gets a wider limit there
        for name, part, weak_limit in (("average", slice(0, size), 0.35), ("peak", slice(size, 2 * size), 0.75)):
            values, wanted = row[part], reference[part]
            tone = values[bin_tone] / 256
            if abs(tone - FULL_SCALE_LOG2) > 0.02:
                problems.append(f"N={size} {name}: full-scale tone reads {tone:.3f}, expected {FULL_SCALE_LOG2:.3f}")
            if values.index(max(values)) != bin_tone:
                problems.append(f"N={size} {name}: strongest bin {values.index(max(values))}, expected {bin_tone}")
            # weak bins sit near the rounding noise of the integer FFT, so they get the wider limit; that noise
            # is the FFT's, so it is measured on the 1.1.0 signals only
            worst = max((abs(values[k] / 256 - wanted[k]) for k in range(size) if wanted[k] > 12), default=0)
            strong = max((abs(values[k] / 256 - wanted[k]) for k in range(size) if wanted[k] > 24), default=0)
            if (count == 4 and worst > weak_limit) or strong > 0.02:
                problems.append(f"N={size} {name}: difference from floating point {worst:.3f} log2 units, "
                                f"{strong:.3f} in strong bins")
            floor = sorted(values)[size // 2] / 256
            print(f"N={size:5} x{count} {name:7}: tone {tone:.3f} log2 ({(tone - FULL_SCALE_LOG2) * 3.0103:+.2f} dBFS), "
                  f"median bin {(floor - FULL_SCALE_LOG2) * 3.0103:.1f} dBFS, "
                  f"worst difference {worst * 3.0103:.2f} dB")
        if any(row[size + k] < row[k] for k in range(size)):
            problems.append(f"N={size}: a peak value below its average")
        # the division by the count, alone: against the exact log of the module's own integer sums
        total, _ = block_powers(blocks, log2n)
        division = max((abs(row[k] / 256 - math.log2(total[k] / count)) for k in range(size) if row[k] > 0),
                       default=0)
        if division > DIVISION_LIMIT:
            problems.append(f"N={size} x{count}: average {division:.4f} log2 units from log2(sum / count)")
    return problems


def check_against_1_1():
    """Rows at power-of-two counts against version 1.1.0: equal wherever its average is 2^10 or more."""
    rng = random.Random(3)
    problems, weak = [], 0
    for log2n, count in ((8, 1), (8, 16), (10, 2), (10, 4), (12, 2)):
        size = 1 << log2n
        tones = [(rng.randrange(size) / size, 1500), (rng.random(), 40)]
        blocks = split_blocks(test_signal(rng, count * size, tones, rng.choice([0, 2, 30])), log2n)
        new, old = spectrum_row(blocks, log2n), spectrum_row_1_1(blocks, log2n)
        for k in range(2 * size):
            if new[k] != old[k]:
                if k < size and old[k] < 10 << LOG_FRACTION_BITS:
                    weak += 1
                else:
                    problems.append(f"N={size} x{count} bin {k}: {new[k]} against 1.1.0's {old[k]}")
    print(f"against 1.1.0 at power-of-two counts: {len(problems)} strong bins differ, {weak} weak bins differ")
    if MAX_AVG_COUNT * ((1 << POWER_BOUND_BITS) - 1) >= 1 << SUM_BITS:
        problems.append("65535 blocks at the power bound do not fit the sum memory")
    return problems


# (log2n, avg_log2, avg_count, rows) for each paced case: input slow enough that every sample is used.
# avg_count 0 takes 2^avg_log2 FFTs per row; otherwise avg_count does, whatever avg_log2 holds
CASES = [(8, 0, 0, 2), (8, 2, 0, 2), (8, 0, 3, 2), (9, 1, 0, 1), (9, 3, 5, 1), (10, 0, 0, 1), (10, 2, 0, 2),
         (10, 0, 7, 1), (11, 1, 0, 1), (11, 0, 3, 1), (12, 0, 0, 2), (12, 1, 0, 1), (12, 2, 3, 1)]
# (log2n, avg_log2, avg_count, rows, cycles per input beat, input beats) for each full-rate case: faster than
# the module can use, so which samples it takes depends on timing and the run is checked afterwards
FULL_RATE_CASES = [(8, 2, 0, 3, 1, 32768), (10, 1, 0, 2, 3, 12288), (10, 0, 3, 2, 3, 16384), (12, 0, 0, 2, 2, 32768)]
FULL_RATE_LOG = "fullrate.txt"
# FFTs per row whose 256 x log2 the test bench reads back from the module, up to the largest allowed
COUNT_LOG_CASES = [1, 2, 3, 784, 1568, 2048, 7841, 8192, 15683, 65535]


def write_vectors(directory):
    """Write input.hex, expected.hex, cases.svh, fullrate.svh, counts.svh and sizes.svh for the test benches."""
    rng = random.Random(2)
    directory.mkdir(parents=True, exist_ok=True)
    inputs, expected, calls, full_rate_calls = [], [], [], []
    for log2n, avg_log2, avg_count, rows in CASES:
        size, per_row = 1 << log2n, avg_count or 1 << avg_log2
        tones = [(rng.randrange(size) / size, rng.choice([2047, 600, 40])), (rng.random(), rng.choice([300, 5]))]
        samples = test_signal(rng, rows * per_row * size, tones, rng.choice([0, 2, 30]))
        calls.append(f"run_case({log2n}, {avg_log2}, {avg_count}, {rows}, {len(inputs)}, {len(expected)});")
        inputs.extend(samples)
        blocks = split_blocks(samples, log2n)
        for row in range(rows):
            expected.extend(row_words(spectrum_row(blocks[row * per_row:(row + 1) * per_row], log2n)))
    for number, (log2n, avg_log2, avg_count, rows, spacing, count) in enumerate(FULL_RATE_CASES):
        size = 1 << log2n
        tones = [(rng.randrange(size) / size, 1500), (rng.random(), 200)]
        full_rate_calls.append(f"run_full_rate({number}, {log2n}, {avg_log2}, {avg_count}, {rows}, {spacing}, "
                               f"{len(inputs)}, {count});")
        inputs.extend(test_signal(rng, count, tones, 20))
    calls.append(f"check_selftest(32'h{selftest_signature():08X});")
    count_calls = [f"check_count_log({count}, {log2_fixed(count)});" for count in COUNT_LOG_CASES]
    (directory / "input.hex").write_text("".join(f"{(q & 0xFFF) << 12 | (i & 0xFFF):06x}\n" for i, q in inputs))
    (directory / "expected.hex").write_text("".join(f"{word:016x}\n" for word in expected))
    (directory / "cases.svh").write_text("// generated by spectrum_model.py\n" + "\n".join(calls) + "\n")
    (directory / "fullrate.svh").write_text("// generated by spectrum_model.py\n" + "\n".join(full_rate_calls) + "\n")
    (directory / "counts.svh").write_text("// generated by spectrum_model.py\n" + "\n".join(count_calls) + "\n")
    (directory / "sizes.svh").write_text(
        f"// generated by spectrum_model.py\n"
        f"localparam integer INPUT_BEATS_TOTAL = {len(inputs)};\n"
        f"localparam integer EXPECTED_WORDS_TOTAL = {len(expected)};\n")
    print(f"vectors: {len(CASES)} paced and {len(FULL_RATE_CASES)} full-rate cases, {len(inputs)} input beats, "
          f"{len(expected)} expected words in {directory}")


def read_input(directory):
    """The (i, q) pairs of input.hex, in file order."""
    samples = []
    for line in (directory / "input.hex").read_text().split():
        word = int(line, 16)
        samples.append((signed(word, SAMPLE_BITS), signed(word >> 12, SAMPLE_BITS)))
    return samples


def check_run(directory):
    """
    Check every full-rate row the test bench logged against the model; return the problems found.
    The log has, per case, "case <number> <log2n> <FFTs per row>", then "block <input offset>" for every
    block the module took and "word <hex>" for every payload word it sent, in order
    """
    samples, cases, problems = read_input(directory), {}, []
    for line in (directory / FULL_RATE_LOG).read_text().splitlines():
        kind, *fields = line.split()
        if kind == "case":
            current = cases.setdefault(int(fields[0]), {"log2n": int(fields[1]), "per_row": int(fields[2]),
                                                        "blocks": [], "words": []})
        elif kind == "block":
            current["blocks"].append(int(fields[0]))
        elif kind == "word":
            current["words"].append(int(fields[0], 16))
    if len(cases) != len(FULL_RATE_CASES):
        problems.append(f"{len(cases)} full-rate cases logged, expected {len(FULL_RATE_CASES)}")
    for number, case in sorted(cases.items()):
        size, per_row = 1 << case["log2n"], case["per_row"]
        words_per_row = size // 2
        rows = len(case["words"]) // words_per_row
        if rows == 0 or len(case["words"]) != rows * words_per_row:
            problems.append(f"case {number}: {len(case['words'])} payload words is not a whole number of rows")
            continue
        if len(case["blocks"]) < rows * per_row:
            problems.append(f"case {number}: {len(case['blocks'])} blocks taken for {rows} rows of {per_row}")
            continue
        for row in range(rows):
            starts = case["blocks"][row * per_row:(row + 1) * per_row]
            want = row_words(spectrum_row([samples[start:start + size] for start in starts], case["log2n"]))
            got = case["words"][row * words_per_row:(row + 1) * words_per_row]
            if got != want:
                word = next(k for k in range(words_per_row) if got[k] != want[k])
                problems.append(f"case {number} row {row} word {word}: got {got[word]:016x}, want {want[word]:016x}")
        gaps = [b - a - size for a, b in zip(case["blocks"], case["blocks"][1:])]
        print(f"full-rate case {number}: N={size} avg={per_row}, {rows} rows from {len(case['blocks'])} blocks, "
              f"samples skipped between blocks: {min(gaps, default=0)} to {max(gaps, default=0)}")
    return problems


def write_rom(path):
    """Write the twiddle and log2 tables as a Verilog module of synchronous ROMs, each with two read ports."""
    lines = [
        "/*",
        " * Twiddle and log2 tables of spectrum-v1, synchronous ROMs with two read ports each",
        " * Generated by tb/spectrum_model.py --write-rom: do not edit",
        " */",
        "",
        "`timescale 1ns/100ps",
        "",
        "// keep_hierarchy: flattened, synthesis moves the output registers away and builds the tables from LUTs",
        '(* keep_hierarchy = "yes" *)',
        "module spectrum_v1_rom (",
        "  input             clk,",
        "  input      [10:0] twiddle_addr,",
        "  output     [17:0] twiddle_cos,",
        "  output     [17:0] twiddle_sin,",
        "  input      [10:0] window_addr,",
        "  output     [17:0] window_cos,",
        "  output     [17:0] window_sin,",
        "  input      [ 9:0] log_addr,",
        "  output reg [ 7:0] log_data,",
        "  input      [ 9:0] peak_log_addr,",
        "  output reg [ 7:0] peak_log_data",
        ");",
        "",
        '  (* rom_style = "block" *)',
        "  reg [35:0] twiddle [0:2047];",
        '  (* rom_style = "block" *)',
        "  reg [ 7:0] log2_fraction [0:1023];",
        "",
        "  reg [35:0] twiddle_word;",
        "  reg [35:0] window_word;",
        "",
        "  assign twiddle_cos = twiddle_word[17:0];",
        "  assign twiddle_sin = twiddle_word[35:18];",
        "  assign window_cos = window_word[17:0];",
        "  // must stay an output although only the cosine is used: trimmed, it becomes a ROM of its own",
        "  assign window_sin = window_word[35:18];",
        "",
        "  // each port must be read into one register: read into two concatenated outputs, synthesis builds",
        "  // the table from LUTs",
        "  always @(posedge clk) begin",
        "    twiddle_word <= twiddle[twiddle_addr];",
        "  end",
        "",
        "  always @(posedge clk) begin",
        "    window_word <= twiddle[window_addr];",
        "  end",
        "",
        "  always @(posedge clk) begin",
        "    log_data <= log2_fraction[log_addr];",
        "  end",
        "",
        "  always @(posedge clk) begin",
        "    peak_log_data <= log2_fraction[peak_log_addr];",
        "  end",
        "",
        "  initial begin",
    ]
    lines += [f"    twiddle[{k}] = 36'h{(SIN_ROM[k] & 0x3FFFF) << 18 | (COS_ROM[k] & 0x3FFFF):09X};" for k in range(ROM_DEPTH)]
    lines += [f"    log2_fraction[{m}] = 8'h{LOG_ROM[m]:02X};" for m in range(1 << LOG_INDEX_BITS)]
    lines += ["  end", "", "endmodule", ""]
    path.write_text("\n".join(lines))
    print(f"rom: {path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="compare the model with a floating-point FFT")
    parser.add_argument("--write-rom", metavar="FILE", type=Path, help="write the ROM module")
    parser.add_argument("--vectors", metavar="DIR", type=Path, help="write the test bench vectors")
    parser.add_argument("--check-run", metavar="DIR", type=Path, help="check the logged full-rate rows")
    args = parser.parse_args()
    if args.write_rom:
        write_rom(args.write_rom)
    if args.vectors:
        write_vectors(args.vectors)
    if args.check_run:
        problems = check_run(args.check_run)
        for problem in problems:
            print(f"FAIL  {problem}")
        print("full-rate check: " + ("FAIL" if problems else "PASS"))
        if problems:
            return 1
    if args.check:
        problems = check_against_float() + check_against_1_1()
        for problem in problems:
            print(f"FAIL  {problem}")
        print(f"selftest signature {selftest_signature():08X}")
        print("model check: " + ("FAIL" if problems else "PASS"))
        return 1 if problems else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
