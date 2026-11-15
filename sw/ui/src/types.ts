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
  default: ParameterValue;
}

export interface Profile {
  name: string;
  title: string;
  module_id: number;
  version: string;
  rm_abi: string;
  payload_format: string;
  loadable: boolean;
  parameters: ParameterSchema[];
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

export type ServerEvent =
  | { type: 'hello'; status: Status }
  | ({ type: 'status' } & Pick<Status, 'dfx' | 'radio' | 'counters' | 'fpga_manager'>)
  | { type: 'transition'; transition_id: number; state: DfxState; stage: string | null; outcome?: string }
  | EpochEvent
  | StreamEndEvent;

/* Header of one binary WebSocket message */
export interface FrameHeader {
  serviceFlags: number;
  moduleId: number;
  payloadFormat: number;
  streamEpoch: number;
  sequence: number;
  firstSampleIndex: number;
  payloadBytes: number;
  moduleFlags: number;
}
