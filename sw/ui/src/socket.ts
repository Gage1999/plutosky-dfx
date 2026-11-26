/*
 * The WebSocket to the device service: JSON events and binary frame headers
 * Reconnects by itself for as long as the page is open
 */
import type { FrameHeader, ServerEvent } from './types';

const HEADER_BYTES = 32;
const FRAME_VERSION = 1;
export const FRAME_TYPE_MODULE_RESULT = 1;
export const FRAME_TYPE_SPECTRUM_ROW = 2;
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

/* Reads the 32-byte header of a binary message; null for a version or type this UI does not know */
export function parseFrameHeader(message: ArrayBuffer): FrameHeader | null {
  if (message.byteLength < HEADER_BYTES) return null;
  const view = new DataView(message);
  const frameType = view.getUint8(2);
  if (view.getUint8(0) !== FRAME_VERSION || (frameType !== FRAME_TYPE_MODULE_RESULT && frameType !== FRAME_TYPE_SPECTRUM_ROW)) {
    return null;
  }
  // this UI reads the 32-byte layout only: a longer header would shift the payload
  if (view.getUint8(1) !== HEADER_BYTES) return null;
  return {
    frameType,
    serviceFlags: view.getUint8(3),
    moduleId: view.getUint16(4, true),
    payloadFormat: view.getUint16(6, true),
    epoch: view.getUint32(8, true),
    sequence: view.getUint32(12, true),
    firstSampleIndex: Number(view.getBigUint64(16, true)),
    payloadBytes: view.getUint32(24, true),
    moduleFlags: view.getUint8(28),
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
        if (header) handlers.onFrame(header, new DataView(message.data, HEADER_BYTES));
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
