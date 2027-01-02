/*
 * A WAV file that grows while it is recorded: 48 kHz, mono, 16 bit
 * Finished pieces are kept as blobs, which a browser can move out of memory
 */
export const WAV_RATE = 48000;

const HEADER_BYTES = 44;
const SAMPLE_BYTES = 2;
const PIECE_SAMPLES = 10 * WAV_RATE;
// 1.4 GB: the browser holds the whole file until it is saved
export const WAV_MAX_SAMPLES = 4 * 3600 * WAV_RATE;

export class WavFile {
  private readonly pieces: Blob[] = [];
  private piece = new Int16Array(PIECE_SAMPLES);
  private filled = 0;
  samples = 0;
  /* samples of silence put in for audio that never came */
  silent = 0;

  /* A file of at most this many samples */
  constructor(private readonly limit = WAV_MAX_SAMPLES) {}

  /* True once the file is as long as it may get; what is added after that is left out */
  get full(): boolean {
    return this.samples >= this.limit;
  }

  get bytes(): number {
    return HEADER_BYTES + this.samples * SAMPLE_BYTES;
  }

  /* Adds samples from -1 to 1 */
  add(samples: Float32Array): void {
    this.write(samples.length, (piece, at, from, count) => {
      for (let i = 0; i < count; i++) {
        piece[at + i] = Math.max(-32768, Math.min(32767, Math.round(samples[from + i]! * 32768)));
      }
    });
  }

  addSilence(count: number): void {
    const before = this.samples;
    this.write(count, (piece, at, _, part) => piece.fill(0, at, at + part));
    this.silent += this.samples - before;
  }

  private write(count: number, fill: (piece: Int16Array, at: number, from: number, count: number) => void): void {
    const total = Math.min(count, this.limit - this.samples);
    for (let from = 0; from < total; ) {
      const part = Math.min(total - from, PIECE_SAMPLES - this.filled);
      fill(this.piece, this.filled, from, part);
      from += part;
      this.filled += part;
      this.samples += part;
      if (this.filled === PIECE_SAMPLES) {
        this.pieces.push(new Blob([this.piece]));
        this.filled = 0;
      }
    }
  }

  /* The whole file so far */
  blob(): Blob {
    const header = new DataView(new ArrayBuffer(HEADER_BYTES));
    const text = (at: number, value: string) => [...value].forEach((letter, i) => header.setUint8(at + i, letter.charCodeAt(0)));
    text(0, 'RIFF');
    header.setUint32(4, this.bytes - 8, true);
    text(8, 'WAVEfmt ');
    header.setUint32(16, 16, true);
    header.setUint16(20, 1, true);
    header.setUint16(22, 1, true);
    header.setUint32(24, WAV_RATE, true);
    header.setUint32(28, WAV_RATE * SAMPLE_BYTES, true);
    header.setUint16(32, SAMPLE_BYTES, true);
    header.setUint16(34, 8 * SAMPLE_BYTES, true);
    text(36, 'data');
    header.setUint32(40, this.samples * SAMPLE_BYTES, true);
    return new Blob([header, ...this.pieces, this.piece.subarray(0, this.filled)], { type: 'audio/wav' });
  }
}
