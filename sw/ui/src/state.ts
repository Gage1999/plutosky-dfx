/*
 * Application state shared by the views
 * One mutable object; code that changes it calls changed(), which redraws
 * every view at most once per display frame
 */
import type { EpochEvent, Profile, SpectrumEndEvent, SpectrumEpochEvent, SpectrumSchema, Status, StreamEndEvent } from './types';

/* connecting: no answer yet; live: WebSocket open; polling: status by HTTP only; down: nothing answers */
export type Link = 'connecting' | 'live' | 'polling' | 'down';

export interface FrameStats {
  received: number;
  perSecond: number;
  lastSequence: number | null;
  skippedSequences: number;
  payloadBytes: number;
  rateLimited: number;
  clientDropped: number;
  staleDiscarded: number;
  /* frames whose payload failed its format's check; null when the format has no check */
  payloadErrors: number | null;
}

export interface AppState {
  link: Link;
  status: Status | null;
  /* performance.now() when status.service.uptime_s was read */
  statusAtMs: number;
  profiles: Profile[];
  /* whether the profile list was read since the page opened; an empty list means nothing before that */
  profilesRead: boolean;
  /* the static spectrum's parameter schema, from the profile list */
  spectrumSchema: SpectrumSchema | null;
  epoch: EpochEvent | null;
  streamEnd: StreamEndEvent | null;
  frames: FrameStats;
  spectrumEpoch: SpectrumEpochEvent | null;
  spectrumEnd: SpectrumEndEvent | null;
}

export function emptyFrameStats(): FrameStats {
  return {
    received: 0,
    perSecond: 0,
    lastSequence: null,
    skippedSequences: 0,
    payloadBytes: 0,
    rateLimited: 0,
    clientDropped: 0,
    staleDiscarded: 0,
    payloadErrors: null,
  };
}

export const state: AppState = {
  link: 'connecting',
  status: null,
  statusAtMs: 0,
  profiles: [],
  profilesRead: false,
  spectrumSchema: null,
  epoch: null,
  streamEnd: null,
  frames: emptyFrameStats(),
  spectrumEpoch: null,
  spectrumEnd: null,
};

const views = new Set<() => void>();
let redrawQueued = false;

export function subscribe(view: () => void): void {
  views.add(view);
}

/* Queues one redraw of every view */
export function changed(): void {
  if (redrawQueued) return;
  redrawQueued = true;
  requestAnimationFrame(() => {
    redrawQueued = false;
    for (const view of views) view();
  });
}

export function setStatus(status: Status): void {
  state.status = status;
  state.statusAtMs = performance.now();
  changed();
}

/* The profile entry for the loaded module, when it is a known profile */
export function loadedProfile(): Profile | null {
  const name = state.status?.module?.profile;
  return state.profiles.find((profile) => profile.name === name) ?? null;
}
