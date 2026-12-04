/*
 * The WebSocket to the device service: JSON events and binary frame headers
 * Reconnects by itself for as long as the page is open
 */
import type { FrameHeader, ServerEvent } from './types';

const HEADER_BYTES = 32;
const FRAME_VERSION = 1;
export const FRAME_TYPE_MODULE_RESULT = 1;
export const FRAME_TYPE_SPECTRUM_ROW = 2;
export const PAYLOAD_FORMAT_AUDIO_S32 = 6;
// readouts after the 32-byte header of an AUDIO_S32 frame, and their values before the first reading
const READOUT_BYTES = 8;
const NO_POWER = -0x80000000;
const NO_SWING = 0xffffffff;
const FIRST_RETRY_MS = 1000;
const LONGEST_RETRY_MS = 5000;

export const SERVICE_FLAG_CLIENT_DROPPED = 0x01;
export const SERVICE_FLAG_RATE_LIMITED = 0x02;

export interface SocketHandlers {
  onEvent(event: ServerEvent): void;
  /* payload is the message after its header */
  onFrame(header: FrameHeader, payload: DataView): void;
  onClose(): void;
}

/* Reads the header of a binary message; null for a version, type or header size this UI does not know */
export function parseFrameHeader(message: ArrayBuffer): FrameHeader | null {
  if (message.byteLength < HEADER_BYTES) return null;
  const view = new DataView(message);
  const frameType = view.getUint8(2);
  const headerBytes = view.getUint8(1);
  if (view.getUint8(0) !== FRAME_VERSION || (frameType !== FRAME_TYPE_MODULE_RESULT && frameType !== FRAME_TYPE_SPECTRUM_ROW)) {
    return null;
  }
  // a longer header keeps the payload on an 8-byte boundary; the first 32 bytes are the same in every one
  if (headerBytes < HEADER_BYTES || headerBytes % 8 !== 0 || headerBytes > message.byteLength) return null;
  const payloadFormat = view.getUint16(6, true);
  let readouts = null;
  if (payloadFormat === PAYLOAD_FORMAT_AUDIO_S32 && headerBytes >= HEADER_BYTES + READOUT_BYTES) {
    const power = view.getInt32(HEADER_BYTES, true);
    const swing = view.getUint32(HEADER_BYTES + 4, true);
    readouts = { channelPowerDbfs: power === NO_POWER ? null : power / 100, swingHz: swing === NO_SWING ? null : swing };
  }
  return {
    frameType,
    serviceFlags: view.getUint8(3),
    moduleId: view.getUint16(4, true),
    payloadFormat,
    epoch: view.getUint32(8, true),
    sequence: view.getUint32(12, true),
    firstSampleIndex: Number(view.getBigUint64(16, true)),
    payloadBytes: view.getUint32(24, true),
    moduleFlags: view.getUint8(28),
    headerBytes,
    readouts,
  };
}

/* Opens the WebSocket and keeps reopening it after every close */
export function connectSocket(handlers: SocketHandlers): void {
  let retryMs = FIRST_RETRY_MS;

  const open = () => {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    const socket = new WebSocket(`${scheme}://${location.host}/ws`);
    socket.binaryType = 'arraybuffer';
    socket.onopen = () => {
      retryMs = FIRST_RETRY_MS;
    };
    socket.onmessage = (message: MessageEvent<string | ArrayBuffer>) => {
      if (typeof message.data === 'string') {
        let event: ServerEvent;
        try {
          event = JSON.parse(message.data) as ServerEvent;
        } catch {
          return;
        }
        handlers.onEvent(event);
      } else {
        const header = parseFrameHeader(message.data);
        if (header) handlers.onFrame(header, new DataView(message.data, header.headerBytes));
      }
    };
    socket.onclose = () => {
      handlers.onClose();
      setTimeout(open, retryMs);
      retryMs = Math.min(retryMs * 2, LONGEST_RETRY_MS);
    };
  };

  open();
}
