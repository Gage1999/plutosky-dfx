/* The read-only cards: system state and counters from the status reply */
import { card, el, setText, valueTable } from './dom';
import type { ValueRow } from './dom';
import { formatCount, formatDuration, formatUnixTime, shortHash, yesNo } from './format';
import { loadedProfile, state } from './state';
import type { Counters, SpectrumCounters, Status } from './types';

/* Wraps a getter so a row reads "..." until the first status arrives */
function from(read: (status: Status) => string): () => string {
  return () => (state.status ? read(state.status) : '...');
}

function uptime(status: Status): string {
  const elapsed = Math.floor((performance.now() - state.statusAtMs) / 1000);
  return formatDuration(status.service.uptime_s + elapsed);
}

function counter(label: string, key: keyof Counters): ValueRow {
  return [label, from((status) => formatCount(status.counters[key]))];
}

function spectrumCounter(label: string, key: keyof SpectrumCounters): ValueRow {
  return [label, from((status) => formatCount(status.spectrum.counters[key]))];
}

function section(title: string, rows: ValueRow[]) {
  const table = valueTable(rows);
  return { element: el('div', 'section', el('h3', '', title), table.element), update: table.update };
}

/* Builds the system card and returns it with its redraw function */
export function systemView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('System', 'system');
  const moduleMissing = el('p', 'summary');
  const sections = [
    section('Module in the partition', [
      ['Profile', from((s) => (s.module ? (loadedProfile()?.title ?? s.module.profile ?? 'unknown') : 'none'))],
      ['Name', from((s) => s.module?.profile ?? 'none')],
      ['Module ID', from((s) => (s.module ? String(s.module.module_id) : 'none'))],
      ['Version', from((s) => s.module?.version ?? 'none')],
      ['Module interface version', from((s) => s.module?.rm_abi ?? 'none')],
      ['Build', from((s) => s.module?.build_id ?? 'none')],
      [
        'Partial bitstream SHA-256',
        from((s) => (s.module?.partial_sha256 ? shortHash(s.module.partial_sha256) : 'none')),
        () => state.status?.module?.partial_sha256 ?? '',
      ],
      ['Frame size', from((s) => (s.module ? `${formatCount(s.module.frame_bytes)} bytes` : 'none'))],
    ]),
    section('Reconfiguration', [
      ['State', from((s) => s.dfx.state)],
      ['Stage', from((s) => s.dfx.stage ?? 'none')],
      ['Latest transition', from((s) => (s.dfx.transition_id ? String(s.dfx.transition_id) : 'none yet'))],
      ['Stream epoch', from((s) => String(s.dfx.stream_epoch))],
      [
        'Last error',
        from((s) => {
          const error = s.dfx.last_error;
          if (!error) return 'none';
          const log = error.log_reference ? ` (log: ${error.log_reference})` : '';
          return `${error.profile} at ${error.stage}: ${error.message}${log}`;
        }),
      ],
      ['FPGA manager', from((s) => `${s.fpga_manager.state}, flags ${s.fpga_manager.flags}`)],
    ]),
    section('Firmware', [
      [
        'Static design',
        from((s) => `${shortHash(s.firmware.static_commit)}${s.firmware.static_clean ? '' : ', built from a modified tree'}`),
        () => state.status?.firmware.static_commit ?? '',
      ],
      ['Static design committed', from((s) => formatUnixTime(s.firmware.static_commit_time))],
      ['Modules built for this static design', from((s) => yesNo(s.firmware.manifest_static_match))],
      ['Kernel', from((s) => s.firmware.kernel)],
      ['SD card bundle', from((s) => s.firmware.bundle_repo ?? 'not reported')],
    ]),
    section('Service', [
      ['Version', from((s) => `${s.service.version}, API ${s.api}`)],
      ['Build', from((s) => `${s.service.build_id}${s.service.clean ? '' : ', built from a modified tree'}`)],
      ['Backend', from((s) => s.service.backend)],
      ['Uptime', from(uptime)],
    ]),
  ];
  content.append(moduleMissing, ...sections.map((entry) => entry.element));
  return {
    panel,
    update() {
      const status = state.status;
      setText(moduleMissing, status && !status.module ? 'No module is answering in the partition.' : '');
      moduleMissing.hidden = !status || status.module !== null;
      sections.forEach((entry) => entry.update());
    },
  };
}

/* Builds the counters card and returns it with its redraw function */
export function countersView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Counters', 'counters');
  const sections = [
    section('Decoder module, since its stream started', [
      counter('Input samples', 'input_samples'),
      counter('Frames produced', 'output_frames'),
      counter('Frames skipped by the module', 'dropped_frames'),
      counter('Frames with saturation', 'saturated_frames'),
    ]),
    section('Shell and service, since the service started', [
      counter('Input overruns', 'overruns'),
      counter('DMA errors', 'dma_errors'),
      counter('Framing errors', 'framing_errors'),
      counter('Failed switches', 'switch_failures'),
      counter('Recovered faults', 'recoverable_errors'),
    ]),
    section('Spectrum, since its epoch started', [
      spectrumCounter('Spectrum input samples', 'input_samples'),
      spectrumCounter('Samples used in an FFT', 'samples_used'),
      spectrumCounter('Rows produced', 'output_frames'),
      spectrumCounter('Rows skipped', 'dropped_frames'),
      spectrumCounter('Rows with saturation', 'saturated_frames'),
    ]),
    section('Spectrum shell and service, since the service started', [
      spectrumCounter('Spectrum input overruns', 'overruns'),
      spectrumCounter('Spectrum DMA errors', 'dma_errors'),
      spectrumCounter('Spectrum framing errors', 'framing_errors'),
    ]),
    section('Browser link', [
      counter('Connected pages', 'ws_clients'),
      counter('Frames sent to pages', 'ws_frames_sent'),
      counter('Frames dropped for slow pages', 'ws_frames_dropped'),
    ]),
  ];
  content.append(...sections.map((entry) => entry.element));
  return { panel, update: () => sections.forEach((entry) => entry.update()) };
}
