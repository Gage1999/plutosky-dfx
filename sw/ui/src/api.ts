/*
 * HTTP requests to the device service
 * Every path is relative, so the same bundle works behind the board,
 * the development proxy and the mock
 */
import type { Capture, CaptureRequest, ParameterValues, ProfileList, Radio, RadioRequest, SpectrumStatus, Status, StreamReply } from './types';

/* A failed request: the service's error body, or code "network" when nothing answered */
export class ApiError extends Error {
  constructor(
    readonly httpStatus: number,
    readonly code: string,
    message: string,
    readonly field?: string,
  ) {
    super(message);
  }
}

interface ErrorBody {
  error?: { code?: string; message?: string; field?: string };
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, 'network', 'The service did not answer');
  }
  let data: unknown = null;
  try {
    data = await response.json();
  } catch {
    // a reply with no JSON body is reported by its HTTP status below
  }
  if (!response.ok) {
    const error = (data as ErrorBody | null)?.error;
    throw new ApiError(response.status, error?.code ?? 'http', error?.message ?? `HTTP ${response.status}`, error?.field);
  }
  return data as T;
}

export const getStatus = () => request<Status>('GET', '/status');

export const getProfiles = () => request<ProfileList>('GET', '/profiles');

export const putRadio = async (settings: RadioRequest) =>
  (await request<{ radio: Radio }>('PUT', '/radio', settings)).radio;

export const putStream = (run: boolean) => request<StreamReply>('PUT', '/stream', { run });

/* Asks for a switch to a profile, with the parameters given and defaults for the rest; the switch is followed through events */
export const postMode = (profile: string, parameters: ParameterValues = {}) =>
  request<{ transition_id: number; state: string }>('POST', '/mode', Object.keys(parameters).length ? { profile, parameters } : { profile });

export interface ParkSpot {
  frequency_hz: number;
  channel_power_dbfs: number;
}

/* Moves the center to the quietest spot near 98.0 MHz while fm-v1 runs; answers when done */
export const postPark = () =>
  request<{ radio: Radio; park: { center_frequency_hz: number; spots: ParkSpot[] } }>('POST', '/mode/park', {});

export const putParameters = async (parameters: ParameterValues) =>
  (await request<{ parameters: ParameterValues }>('PUT', '/mode/parameters', { parameters })).parameters;

/* Sets parameters of the static spectrum; it restarts under a new spectrum epoch when they change */
export const putSpectrum = async (parameters: ParameterValues) =>
  (await request<{ spectrum: SpectrumStatus }>('PUT', '/spectrum', { parameters })).spectrum;

/* Creates a recording and its buffer on the board; it starts when its data download starts */
export const postCapture = async (body: CaptureRequest) =>
  (await request<{ capture: Capture }>('POST', '/captures', body)).capture;

/* Stops a recording; what the buffer holds is still sent */
export const stopCapture = async (id: number) =>
  (await request<{ capture: Capture }>('DELETE', `/captures/${id}`)).capture;
