/*
 * The decoder card: the profiles the service offers, a request to switch to one with the
 * parameters a load must give, and the progress of a switch
 */
import { ApiError, postMode } from './api';
import { card, el, setText } from './dom';
import { Field } from './field';
import { displayValue, parameterControl, parameterHint, parameterTitle, parameterUnit, readValue } from './parameters';
import { rememberedValue, rememberValue } from './remember';
import { changed, loadedProfile, state } from './state';
import type { ParameterSchema, ParameterValues } from './types';

export const STAGE_TEXT: Record<string, string> = {
  STOP_INGRESS: 'stopping the input',
  DRAIN: 'letting the last frame out',
  QUIESCED: 'stream stopped',
  LOAD_RM: 'programming the partition',
  APPLY_OVERLAY: 'adding the module to Linux',
  PROBE_AND_SELF_TEST: 'checking the module',
  CONFIGURE: 'starting the stream',
  PARK: 'moving the center to a quiet spot',
};

/* Builds the decoder card and returns it with its redraw function */
export function modeView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Decoder', 'mode');
  const summary = el('p', 'summary');
  const select = el('select');
  select.id = 'mode-select';
  select.setAttribute('aria-label', 'Decoder');
  const button = el('button', 'primary', 'Switch');
  button.type = 'button';
  const result = el('p', 'result');
  // the parameters a load of the chosen profile must give, which have no default
  const required = el('div');
  const chooser = el('div', 'chooser', select, button);
  const below = el('div', 'actions');
  content.append(summary, chooser, required, below, result);
  let requiredFor: string | null = null;
  let fields: { schema: ParameterSchema; field: Field }[] = [];

  const buildRequired = (name: string) => {
    requiredFor = name;
    const profile = state.profiles.find((entry) => entry.name === name);
    const loaded = loadedProfile()?.name === name ? state.status?.module?.parameters : undefined;
    fields = (profile?.parameters ?? [])
      .filter((schema) => schema.required)
      .map((schema) => {
        const field = new Field(parameterTitle(schema), parameterControl(schema), parameterUnit(schema), () => {}, 'mode-field');
        field.setHint(parameterHint(schema));
        field.setLive(displayValue(schema, loaded?.[schema.name] ?? rememberedValue(name, schema.name)));
        return { schema, field };
      });
    required.replaceChildren(...fields.map(({ field }) => field.row));
  };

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
    const profile = select.value;
    const parameters: ParameterValues = {};
    let valid = true;
    for (const { schema, field } of fields) {
      const read = readValue(schema, field.value);
      field.setError('error' in read ? read.error : null);
      if ('error' in read) valid = false;
      else parameters[schema.name] = read.value;
    }
    if (!valid) return;
    busy = true;
    setText(result, '');
    changed();
    try {
      await postMode(profile, parameters);
      for (const [name, value] of Object.entries(parameters)) rememberValue(profile, name, value);
      picked = false;
    } catch (error) {
      const failure = error instanceof ApiError ? error : null;
      const named = fields.find(({ schema }) => schema.name === failure?.field);
      if (named && failure) named.field.setError(failure.message);
      setText(result, `Not switched: ${failure ? failure.message : String(error)}.`);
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
    if (select.value !== requiredFor) buildRequired(select.value);
    required.hidden = select.value === loaded?.name || fields.length === 0;

    const switching = status.dfx.state === 'SWITCHING';
    const nothingToLoad = status.dfx.state === 'DEGRADED' && state.profilesRead && listedProfiles.length === 0;
    setText(summary, loaded || switching ? '' : status.module ? 'The loaded module is not a known profile.'
      : nothingToLoad ? 'No decoders available.' : 'No module is loaded.');
    chooser.hidden = nothingToLoad;
    summary.hidden = summary.textContent === '';
    // under the values it sends when there are any, else beside the list
    const place = required.hidden ? chooser : below;
    if (button.parentElement !== place) place.append(button);
    below.hidden = required.hidden;
    panel.classList.toggle('switching', switching);
    const reload = select.value !== '' && select.value === loaded?.name;
    setText(button, switching ? 'Switching' : reload ? 'Reload' : 'Switch');
    button.classList.toggle('quiet', reload);
    button.disabled = busy || switching || !select.value;
    select.disabled = busy || switching;
    for (const { field } of fields) field.control.disabled = busy || switching;
  };

  return { panel, update };
}
