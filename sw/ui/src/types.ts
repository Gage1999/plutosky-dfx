/*
 * JSON shapes of the device service API, written once for the whole UI
 * Field names and units follow the service's API contract
 */

export interface RangeCapability {
  min: number;
  max: number;
  step?: number;
  guaranteed_min?: number;
  guaranteed_max?: number;
}

export interface RadioWarning {
  field: string;
  code: string;
  message: string;
}

export interface Radio {
  center_frequency_hz: number;
  sample_rate_sps: number;
  rf_bandwidth_hz: number;
  gain_mode: string;
  gain_db: number;
  rf_port: string;
  warnings: RadioWarning[];
}

export type RadioRequest = Partial<Omit<Radio, 'warnings'>>;

export type ParameterValue = number | boolean | string;
export type ParameterValues = Record<string, ParameterValue>;

export interface Module {
  profile: string | null;
  module_id: number;
  version: string;
  rm_abi: string;
  build_id: string | null;
  partial_sha256: string | null;
  frame_bytes: number;
  parameters: ParameterValues;
  /* fm-v1 only, null while its stream is stopped; each value null until it has a reading */
  readouts?: FmReadouts | null;
}

export interface FmReadouts {
  channel_power_dbfs: number | null;
  swing_hz: number | null;
  frequency_offset_hz: number | null;
  offset_seconds: number | null;
}

export type DfxState = 'IDLE' | 'ACTIVE' | 'SWITCHING' | 'DEGRADED';

export interface DfxError {
  transition_id: number;
  stage: string;
  code: string;
  message: string;
  log_reference: string | null;
  /* the profile that was asked for, and the one running after the rollback */
  profile: string;
  restored: string | null;
}

export interface Dfx {
  state: DfxState;
  stage: string | null;
  transition_id: number;
  stream_epoch: number;
  last_error: DfxError | null;
}

export interface Capabilities {
  center_frequency_hz: RangeCapability;
  sample_rate_sps: RangeCapability;
  rf_bandwidth_hz: RangeCapability;
  gain_db: RangeCapability;
  gain_modes: string[];
  rf_ports: string[];
  tx: boolean;
  captures: boolean;
}

export interface Counters {
  input_samples: number;
  output_frames: number;
  dropped_frames: number;
  saturated_frames: number;
  overruns: number;
  dma_errors: number;
  framing_errors: number;
  switch_failures: number;
  recoverable_errors: number;
  ws_clients: number;
  ws_frames_sent: number;
  ws_frames_dropped: number;
  /* the longest a finished frame can have waited in this stream epoch, in ms */
  frame_wait_max_ms: number;
}

export type SpectrumState = 'RUNNING' | 'STOPPED' | 'FAILED';
export interface SpectrumCounters {
  input_samples: number;
  output_frames: number;
  dropped_frames: number;
  saturated_frames: number;
  overruns: number;
  dma_errors: number;
  framing_errors: number;
  samples_used: number;
}
/* The static spectrum, which runs beside whatever module is loaded */
export interface SpectrumStatus {
  state: SpectrumState;
  spectrum_epoch: number;
  module_id: number | null;
  version: string | null;
  rm_abi: string | null;
  build_id: string | null;
  payload_format: string;
  frame_bytes: number;
  parameters: ParameterValues;
  error: string | null;
  counters: SpectrumCounters;
}
export type CaptureState = 'armed' | 'recording' | 'draining' | 'done';
export type CaptureEnd = 'stopped' | 'limit' | 'buffer_full' | 'samples_lost' | 'client_closed' | 'not_downloaded' | 'fault';
/* A recording; samples counts what was captured into the board's buffer, sent_bytes what left it */
export interface Capture {
  capture_id: number;
  state: CaptureState;
  file_name: string;
  data_url: string;
  meta_url: string;
  center_frequency_hz: number;
  sample_rate_sps: number;
  max_samples: number;
  samples: number;
  sent_bytes: number;
  ring_bytes: number;
  ring_used_bytes: number;
  ring_setup_ms: number;
  lost_samples: number;
  loss_cause: 'ring_exhausted' | 'refill_late' | 'memory_slow' | null;
  ended_early: boolean;
  end_reason: CaptureEnd | null;
}
export interface CaptureRequest {
  client_time?: string;
  max_samples?: number;
  description?: string;
  file_name?: string;
}
export interface Status {
  api: string;
  service: {
    version: string;
    build_id: string;
    clean: boolean;
    backend: string;
    uptime_s: number;
  };
  firmware: {
    bundle_repo: string | null;
    kernel: string;
    static_commit: string;
    static_clean: boolean;
    static_commit_time: number;
    manifest_static_match: boolean;
  };
  module: Module | null;
  dfx: Dfx;
  fpga_manager: { state: string; flags: number };
  radio: Radio;
  capabilities: Capabilities;
  counters: Counters;
  spectrum: SpectrumStatus;
  /* the latest recording, or null before the first */
  capture: Capture | null;
}

export interface ParameterSchema {
  name: string;
  title: string;
  type: 'integer' | 'number' | 'boolean' | 'enum';
  unit?: string;
  min?: number;
  max?: number;
  step?: number;
  values?: string[];
  /* true when the string "off" is accepted in place of a number */
  accepts_off?: boolean;
  /* null for a required parameter: a load must give it */
  default: ParameterValue | null;
  required?: boolean;
  /* written to the running module with no new epoch */
  live?: boolean;
}

export interface Profile {
  name: string;
  title: string;
  module_id: number;
  version: string;
  rm_abi: string;
  payload_format: string;
  loadable: boolean;
  /* false for a module kept for tests, which the UI does not offer */
  offered: boolean;
  parameters: ParameterSchema[];
}
/* The static spectrum's entry beside the profile list: not a profile, never named in a mode request */
export interface SpectrumSchema {
  title: string;
  payload_format: string;
  parameters: ParameterSchema[];
}
export interface ProfileList {
  profiles: Profile[];
  spectrum: SpectrumSchema;
}

export interface StreamReply {
  run: boolean;
  state: DfxState;
  stream_epoch: number;
}

export interface EpochEvent {
  type: 'epoch';
  stream_epoch: number;
  profile: string | null;
  module_id: number;
  payload_format: string;
  frame_bytes: number;
  input_samples_per_frame: number;
  sample_rate_sps: number;
  center_frequency_hz: number;
  parameters: ParameterValues;
}

export interface StreamEndEvent {
  type: 'stream_end';
  stream_epoch: number;
  reason: string;
}

export interface SpectrumEpochEvent {
  type: 'spectrum_epoch';
  spectrum_epoch: number;
  module_id: number;
  payload_format: string;
  frame_bytes: number;
  sample_rate_sps: number;
  center_frequency_hz: number;
  parameters: ParameterValues;
}
export interface SpectrumEndEvent {
  type: 'spectrum_end';
  spectrum_epoch: number;
  reason: string;
}
export type ServerEvent =
  | { type: 'hello'; status: Status }
  | ({ type: 'status' } & Pick<Status, 'dfx' | 'module' | 'radio' | 'counters' | 'fpga_manager' | 'spectrum' | 'capture'>)
  | { type: 'capture'; capture: Capture | null }
  | { type: 'transition'; transition_id: number; state: DfxState; stage: string | null; outcome?: string }
  | EpochEvent
  | StreamEndEvent
  | SpectrumEpochEvent
  | SpectrumEndEvent;

/* Header of one binary WebSocket message */
export interface FrameHeader {
  frameType: number;
  serviceFlags: number;
  moduleId: number;
  payloadFormat: number;
  /* the stream epoch for a module frame, the spectrum epoch for a spectrum row */
  epoch: number;
  sequence: number;
  firstSampleIndex: number;
  payloadBytes: number;
  moduleFlags: number;
  headerBytes: number;
  /* the readouts after the 32-byte header of an fm-v1 frame; null for frames without them */
  readouts: FrameReadouts | null;
}

/* Channel power and peak swing as an fm-v1 frame carries them; null before the module's first window */
export interface FrameReadouts {
  channelPowerDbfs: number | null;
  swingHz: number | null;
}
