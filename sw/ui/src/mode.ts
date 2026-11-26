/*
 * The decoder card: the profiles the service offers, a request to switch to one,
 * and the progress of a switch
 */
import { ApiError, postMode } from './api';
import { card, el, setText } from './dom';
import { changed, loadedProfile, state } from './state';

const STAGE_TEXT: Record<string, string> = {
  STOP_INGRESS: 'stopping the input',
  DRAIN: 'letting the last frame out',
  QUIESCED: 'stream stopped',
  LOAD_RM: 'programming the partition',
  APPLY_OVERLAY: 'adding the module to Linux',
  PROBE_AND_SELF_TEST: 'checking the module',
  CONFIGURE: 'starting the stream',
};

/* Builds the decoder card and returns it with its redraw function */
export function modeView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Decoder', 'mode');
  const summary = el('p', 'summary');
  const select = el('select');
  select.id = 'mode-select';
  const label = el('label', '', 'Switch to');
  label.htmlFor = select.id;
  const button = el('button', 'primary', 'Switch');
  button.type = 'button';
  const result = el('p', 'result');
  content.append(summary, el('div', 'field', label, el('div', 'control', select)), el('div', 'actions', button), result);

  let busy = false;
  let listed = '';
  // true once the user has chosen an entry; until then the control follows the loaded module
  let picked = false;

  select.addEventListener('change', () => {
    picked = true;
    changed();
  });

  button.addEventListener('click', async () => {
    if (busy || !select.value) return;
    busy = true;
    setText(result, '');
    changed();
    try {
      await postMode(select.value);
      picked = false;
    } catch (error) {
      setText(result, `Not switched: ${error instanceof ApiError ? error.message : String(error)}.`);
      result.className = 'result error';
    } finally {
      busy = false;
      changed();
    }
  });

  const update = () => {
    const status = state.status;
    if (!status) return;
    const loaded = loadedProfile();
    // a module kept for tests is listed only while it is loaded, so the list can show what runs
    const listedProfiles = state.profiles.filter((profile) => profile.offered || profile.name === loaded?.name);
    const signature = listedProfiles.map((profile) => `${profile.name}:${profile.loadable}:${profile.offered}`).join(',');
    if (signature !== listed) {
      listed = signature;
      const chosen = select.value;
      select.replaceChildren(
        ...listedProfiles.map((profile) => {
          const text = !profile.loadable ? `${profile.title} (not installed)` : profile.offered ? profile.title : `${profile.title} (test module)`;
          const option = new Option(text, profile.name);
          option.disabled = !profile.loadable || !profile.offered;
          return option;
        }),
      );
      select.value = chosen;
    }
    if (!picked && loaded) select.value = loaded.name;

    const switching = status.dfx.state === 'SWITCHING';
    if (switching) {
      const stage = status.dfx.stage;
      setText(
        summary,
        `Switching${stage ? `: ${STAGE_TEXT[stage] ?? stage}` : ''}. The decoder's stream is stopped until the new module is checked; the spectrum keeps running.`,
      );
    } else if (loaded) {
      setText(summary, `Loaded: ${loaded.title} (${loaded.name} ${loaded.version}).`);
    } else {
      setText(summary, status.module ? 'The loaded module is not a known profile.' : 'No module is loaded.');
    }
    panel.classList.toggle('switching', switching);
    setText(button, select.value && select.value === loaded?.name ? 'Reload' : 'Switch');
    button.disabled = busy || switching || !select.value;
    select.disabled = busy || switching;
  };

  return { panel, update };
}
