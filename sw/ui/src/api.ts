/*
 * HTTP requests to the device service
 * Every path is relative, so the same bundle works behind the board,
 * the development proxy and the mock
 */
import type { ParameterValues, Profile, Radio, RadioRequest, Status, StreamReply } from './types';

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

export const getProfiles = async () => (await request<{ profiles: Profile[] }>('GET', '/profiles')).profiles;

export const putRadio = async (settings: RadioRequest) =>
  (await request<{ radio: Radio }>('PUT', '/radio', settings)).radio;

export const putStream = (run: boolean) => request<StreamReply>('PUT', '/stream', { run });

/* Asks for a switch to a profile with its default parameters; the switch itself is followed through events */
export const postMode = (profile: string) =>
  request<{ transition_id: number; state: string }>('POST', '/mode', { profile });

export const putParameters = async (parameters: ParameterValues) =>
  (await request<{ parameters: ParameterValues }>('PUT', '/mode/parameters', { parameters })).parameters;
