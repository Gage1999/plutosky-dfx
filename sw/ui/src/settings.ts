/*
 * The decoder settings card: the loaded module's parameters as a form generated from its profile schema,
 * sending only the fields the user changed
 */
import { ApiError, getStatus, putParameters } from './api';
import { card, el, setText } from './dom';
import { Field } from './field';
import { displayValue, parameterControl, parameterHint, parameterTitle, parameterUnit, readValue } from './parameters';
import { rememberValue } from './remember';
import { changed, loadedProfile, setStatus, state } from './state';
import type { ParameterSchema, ParameterValues, Profile } from './types';

/* Builds the decoder settings card and returns it with its redraw function */
export function settingsView(): { panel: HTMLElement; update(): void } {
  const { panel, content } = card('Decoder settings', 'settings');
  const summary = el('p', 'summary');
  const form = el('form', 'form');
  const fieldRows = el('div');
  const apply = el('button', 'primary', 'Apply');
  apply.type = 'submit';
  const revert = el('button', '', 'Revert');
  revert.type = 'button';
  const result = el('p', 'result');
  form.append(fieldRows, el('div', 'actions', apply, revert), result);
  content.append(summary, form);

  let busy = false;
  let builtFor: string | null = null;
  let fields: { schema: ParameterSchema; field: Field }[] = [];

  const refreshControls = () => {
    const anyDirty = fields.some(({ field }) => field.dirty);
    apply.disabled = busy || !anyDirty;
    revert.disabled = busy || !anyDirty;
  };

  const buildFields = (profile: Profile | null) => {
    builtFor = profile?.name ?? null;
    fields = (profile?.parameters ?? []).map((schema) => {
      const field = new Field(parameterTitle(schema), parameterControl(schema), parameterUnit(schema), refreshControls);
      field.setHint(parameterHint(schema));
      return { schema, field };
    });
    fieldRows.replaceChildren(...fields.map(({ field }) => field.row));
    panel.hidden = fields.length === 0;
    setText(summary, profile ? `For ${profile.title} (${profile.name}).` : '');
  };

  const update = () => {
    const status = state.status;
    if (!status) return;
    const profile = loadedProfile();
    if ((profile?.name ?? null) !== builtFor) buildFields(profile);
    const values = status.module?.parameters ?? {};
    for (const { schema, field } of fields) {
      const value = values[schema.name];
      if (value !== undefined) field.setLive(displayValue(schema, value));
    }
    refreshControls();
  };

  const report = (kind: 'ok' | 'error', text: string) => {
    setText(result, text);
    result.className = `result ${kind}`;
  };

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (busy) return;
    setText(result, '');
    const request: ParameterValues = {};
    let valid = true;
    for (const { schema, field } of fields) {
      field.setError(null);
      if (!field.dirty) continue;
      const read = readValue(schema, field.value);
      if ('error' in read) {
        field.setError(read.error);
        valid = false;
      } else {
        request[schema.name] = read.value;
      }
    }
    if (!valid || Object.keys(request).length === 0) return;
    // a change of live parameters only reaches the running module with no restart
    const live = fields.every(({ schema }) => !(schema.name in request) || schema.live === true);
    const profileName = loadedProfile()?.name;
    busy = true;
    refreshControls();
    try {
      const parameters = await putParameters(request);
      fields.forEach(({ field }) => field.revert());
      if (state.status?.module) {
        state.status.module.parameters = parameters;
        changed();
      }
      // the value a load of this profile must give is filled in from the last one used
      for (const { schema } of fields) {
        if (schema.required && profileName && parameters[schema.name] !== undefined) rememberValue(profileName, schema.name, parameters[schema.name]!);
      }
      const running = state.status?.dfx.state === 'ACTIVE';
      report('ok', !running ? 'Applied. Takes effect at the next start.' : live ? 'Applied to the running stream.' : 'Applied. The stream restarted under a new epoch.');
      setStatus(await getStatus());
    } catch (error) {
      const failure = error instanceof ApiError ? error : new ApiError(0, 'internal', String(error));
      const named = fields.find(({ schema }) => schema.name === failure.field);
      if (named) {
        named.field.setError(failure.message);
        report('error', 'Not applied: nothing was changed.');
      } else {
        report('error', `Not applied: ${failure.message}.`);
      }
    } finally {
      busy = false;
      refreshControls();
    }
  });

  revert.addEventListener('click', () => {
    fields.forEach(({ field }) => field.revert());
    setText(result, '');
    refreshControls();
  });

  panel.hidden = true;
  return { panel, update };
}
