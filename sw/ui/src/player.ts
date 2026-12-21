/*
 * The audio player: plays frames of 48 kHz audio as scheduled buffers, each starting where the one before
 * ends, steers the queued audio toward its target by resampling within 0.1 %, drops a backlog too long
 * to steer away, and fades at every gap
 * The page uses only this class, so another player (an AudioWorklet) can replace it
 */

const RATE = 48000;
const START_TARGET_S = 0.1;
const UNDERRUN_STEP_S = 0.04;
const TARGET_MAX_S = 0.2;
// after this long with no underrun the target eases back toward its start, one step at a time
const CALM_S = 30;
const EASE_STEP_S = 0.01;
const EASE_EVERY_S = 10;
// how far the queue may stray from its target before the rate moves the whole 0.1 %
const STEER_SPAN_S = 0.05;
const RATE_DEVIATION_MAX = 0.001;
// must exceed the steps the context's clock moves in: a smaller limit would drop audio in normal play
const BACKLOG_MAX_S = 0.15;
const FADE_S = 0.005;
// must exceed how far the audio is rendered ahead of currentTime: a fade scheduled closer is cut short and clicks
const DROP_LEAD_S = 0.05;
// the first frames after Play only fill the queue, so underruns count from this long after it
const UNDERRUN_GRACE_S = 1;

const TAPS = 32;
const HALF = TAPS / 2;
const PHASES = 512;
// fraction of Nyquist the interpolator passes: flat to past 15 kHz with 32 taps
const CUTOFF = 0.9;

/* Rows of windowed-sinc taps, one per fraction of a sample from 0 to 1, each summing to 1 */
function interpolatorTable(): Float32Array {
  const table = new Float32Array((PHASES + 1) * TAPS);
  for (let phase = 0; phase <= PHASES; phase++) {
    const row = table.subarray(phase * TAPS, (phase + 1) * TAPS);
    let sum = 0;
    for (let k = 0; k < TAPS; k++) {
      const t = k - (HALF - 1) - phase / PHASES;
      const x = CUTOFF * t;
      const sinc = x === 0 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x);
      const window = 0.42 + 0.5 * Math.cos((Math.PI * t) / HALF) + 0.08 * Math.cos((2 * Math.PI * t) / HALF);
      row[k] = CUTOFF * sinc * Math.max(window, 0);
      sum += row[k]!;
    }
    for (let k = 0; k < TAPS; k++) row[k] = row[k]! / sum;
  }
  return table;
}

/* Resamples a stream of frames by a ratio near 1: the input samples consumed per output sample */
class Resampler {
  private readonly table = interpolatorTable();
  private history = new Float32Array(HALF - 1);
  private position = HALF - 1;

  reset(): void {
    this.history = new Float32Array(HALF - 1);
    this.position = HALF - 1;
  }

  process(samples: Float32Array, ratio: number): Float32Array<ArrayBuffer> {
    const input = new Float32Array(this.history.length + samples.length);
    input.set(this.history);
    input.set(samples, this.history.length);
    const output = new Float32Array(Math.ceil(input.length / ratio) + 1);
    let produced = 0;
    let position = this.position;
    // each output needs HALF samples after its position, so the last of them wait for the next frame
    while (Math.floor(position) + HALF < input.length) {
      const whole = Math.floor(position);
      const phase = (position - whole) * PHASES;
      const row = Math.floor(phase);
      const blend = phase - row;
      const first = whole - (HALF - 1);
      let lower = 0;
      let upper = 0;
      for (let k = 0; k < TAPS; k++) {
        const value = input[first + k]!;
        lower += value * this.table[row * TAPS + k]!;
        upper += value * this.table[(row + 1) * TAPS + k]!;
      }
      output[produced++] = lower + blend * (upper - lower);
      position += ratio;
    }
    const keep = Math.floor(position) - (HALF - 1);
    this.history = input.slice(keep);
    this.position = position - keep;
    return output.slice(0, produced);
  }
}

export class Player {
  private context: AudioContext | null = null;
  private fade: GainNode | null = null;
  private volume: GainNode | null = null;
  private readonly sources = new Set<AudioBufferSourceNode>();
  private readonly resampler = new Resampler();
  private gain = 1;
  // where the queued audio begins and ends, and where its closing fade begins, in the context's time
  private begin = 0;
  private end = 0;
  private closingFrom = 0;
  // true when the next frame starts a queue: after Play, a reset, an underrun or a drop
  private fresh = true;
  private startedAt = 0;
  // the audio queued ahead when the latest frame came, before it was added: what the steering holds at the target
  private queuedAtArrival = 0;
  private lastUnderrunAt = 0;
  private lastEaseAt = 0;
  playing = false;
  underruns = 0;
  /* seconds of audio dropped unheard since Play, because the queue had grown too long */
  droppedS = 0;
  targetS = START_TARGET_S;
  /* input samples per output sample: above 1 plays fast to shorten the queue */
  ratio = 1;

  /* Starts playback; must be called from a click, since browsers refuse sound before one */
  async play(): Promise<void> {
    if (!this.context) {
      this.context = new AudioContext({ sampleRate: RATE });
      this.fade = this.context.createGain();
      this.volume = this.context.createGain();
      this.volume.gain.value = this.gain;
      this.fade.connect(this.volume).connect(this.context.destination);
    }
    await this.context.resume();
    this.playing = true;
    this.underruns = 0;
    this.droppedS = 0;
    this.targetS = START_TARGET_S;
    this.startedAt = this.lastUnderrunAt = this.lastEaseAt = this.context.currentTime;
    this.reset();
  }

  stop(): void {
    this.reset();
    this.playing = false;
    void this.context?.suspend();
  }

  /* Drops the queued audio, for a new stream epoch; the next frame starts a new queue with a fade in */
  reset(): void {
    for (const source of this.sources) {
      source.onended = null;
      source.stop();
    }
    this.sources.clear();
    if (this.context && this.fade) {
      this.fade.gain.cancelScheduledValues(0);
      this.fade.gain.setValueAtTime(0, this.context.currentTime);
    }
    this.end = 0;
    this.fresh = true;
    this.ratio = 1;
    this.resampler.reset();
  }

  /*
   * Drops the queue, for the next frame to start a new one at the target; what is playing fades out first
   * Assumes at least the target and BACKLOG_MAX_S are queued, so the fade ends before the new queue begins
   */
  private drop(gain: AudioParam, now: number): void {
    let from = this.begin;
    if (this.begin > now + DROP_LEAD_S) {
      // not playing yet: an earlier drop's fade may still lie ahead, so nothing before the queue is cancelled
      gain.cancelScheduledValues(from);
    } else {
      from = Math.max(now + DROP_LEAD_S, this.begin + FADE_S);
      gain.cancelScheduledValues(from);
      gain.setValueAtTime(1, from);
      gain.linearRampToValueAtTime(0, from + FADE_S);
    }
    for (const source of this.sources) {
      source.onended = null;
      source.stop(this.begin === from ? from : from + FADE_S);
    }
    this.sources.clear();
    this.droppedS += this.end - from;
    this.fresh = true;
    this.resampler.reset();
  }

  setVolume(gain: number): void {
    this.gain = gain;
    if (this.volume) this.volume.gain.value = gain;
  }

  /* The time audio is playing at, in the time base push returns; null while stopped */
  get now(): number | null {
    return this.playing && this.context ? this.context.currentTime : null;
  }

  /* Seconds of audio that were queued ahead of the speaker when the latest frame came */
  get queuedS(): number {
    return this.playing && !this.fresh ? this.queuedAtArrival : 0;
  }

  /* Queues one frame of 48 kHz samples; returns the time it starts playing, or null while stopped */
  push(samples: Float32Array): number | null {
    const context = this.context;
    const fade = this.fade;
    if (!this.playing || !context || !fade) return null;
    const now = context.currentTime;
    // with less than a fade left the closing fade has begun: the speaker ran out before this frame came
    if (!this.fresh && this.end - now < FADE_S) {
      if (now - this.startedAt >= UNDERRUN_GRACE_S) {
        this.underruns++;
        this.targetS = Math.min(this.targetS + UNDERRUN_STEP_S, TARGET_MAX_S);
      }
      this.lastUnderrunAt = this.lastEaseAt = now;
      this.fresh = true;
      this.resampler.reset();
    }
    // the clock stalled, or frames held up behind an underrun came at once: steering would take minutes
    if (!this.fresh && this.end - now - this.targetS > BACKLOG_MAX_S) this.drop(fade.gain, now);
    if (now - this.lastUnderrunAt >= CALM_S && now - this.lastEaseAt >= EASE_EVERY_S && this.targetS > START_TARGET_S) {
      this.targetS = Math.max(START_TARGET_S, this.targetS - EASE_STEP_S);
      this.lastEaseAt = now;
    }
    const start = this.fresh ? now + this.targetS : this.end;
    this.queuedAtArrival = start - now;
    const excess = start - now - this.targetS;
    this.ratio = this.fresh ? 1 : 1 + Math.max(-RATE_DEVIATION_MAX, Math.min(RATE_DEVIATION_MAX, (excess / STEER_SPAN_S) * RATE_DEVIATION_MAX));
    const output = this.resampler.process(samples, this.ratio);
    if (output.length === 0) return start;

    const buffer = context.createBuffer(1, output.length, RATE);
    buffer.copyToChannel(output, 0);
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(fade);
    source.onended = () => this.sources.delete(source);
    source.start(start);
    this.sources.add(source);

    const end = start + output.length / RATE;
    const fadeS = Math.min(FADE_S, (end - start) / 2);
    const gain = fade.gain;
    if (this.fresh) {
      this.begin = start;
      gain.cancelScheduledValues(start);
      gain.setValueAtTime(0, start);
      gain.linearRampToValueAtTime(1, start + fadeS);
    } else {
      // a frame in time moves the closing fade on to the new end; it lies ahead, since the queue held more than a fade
      gain.cancelScheduledValues(this.closingFrom);
    }
    // if no frame follows, the queue ends in a fade, not a click
    gain.setValueAtTime(1, end - fadeS);
    gain.linearRampToValueAtTime(0, end);
    this.closingFrom = end - fadeS;
    this.end = end;
    this.fresh = false;
    return start;
  }
}
