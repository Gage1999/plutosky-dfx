/*
 * Bookkeeping for binary frames: sequence gaps, service flags, stale epochs,
 * and the payload check for the null module's test pattern
 */
import { SERVICE_FLAG_CLIENT_DROPPED, SERVICE_FLAG_RATE_LIMITED } from './socket';
import { emptyFrameStats, state } from './state';
import type { FrameHeader } from './types';

const PAYLOAD_FORMAT_TEST_U64 = 1;

/* True when every 64-bit word k of a TEST_U64 payload is (sequence << 32) | k */
function testPayloadValid(header: FrameHeader, payload: DataView): boolean {
  if (payload.byteLength !== header.payloadBytes || payload.byteLength % 8 !== 0) return false;
  for (let word = 0; word < payload.byteLength / 8; word++) {
    if (payload.getUint32(word * 8, true) !== word || payload.getUint32(word * 8 + 4, true) !== header.sequence) {
      return false;
    }
  }
  return true;
}

/* Starts the statistics again for a new stream epoch */
export function resetFrames(): void {
  state.frames = emptyFrameStats();
}

/* Counts one received frame; false for a frame from before the current epoch, which is discarded */
export function countFrame(header: FrameHeader, payload: DataView): boolean {
  const frames = state.frames;
  if (state.epoch === null || header.streamEpoch !== state.epoch.stream_epoch) {
    frames.staleDiscarded++;
    return false;
  }
  frames.received++;
  frames.payloadBytes = header.payloadBytes;
  if (frames.lastSequence !== null && header.sequence > frames.lastSequence + 1) {
    frames.skippedSequences += header.sequence - frames.lastSequence - 1;
  }
  frames.lastSequence = header.sequence;
  if (header.serviceFlags & SERVICE_FLAG_RATE_LIMITED) frames.rateLimited++;
  if (header.serviceFlags & SERVICE_FLAG_CLIENT_DROPPED) frames.clientDropped++;
  if (header.payloadFormat === PAYLOAD_FORMAT_TEST_U64) {
    frames.payloadErrors ??= 0;
    if (!testPayloadValid(header, payload)) frames.payloadErrors++;
  }
  return true;
}
