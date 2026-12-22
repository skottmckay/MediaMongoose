import {api} from './api.js';
import {el, fmtNumber} from './ui.js';

export function setupLibrary(status) {
  const container = document.getElementById('loading-text');
  return new Promise(resolve => {
    let rootValue = '', createValue = false;
    function render() {
      if (status.state !== 'setup') {
        const error = el('p', {class: 'setup-error', role: 'alert'}, status.error);
        const retry = el('button', {class: 'primary', onclick: async () => {
          retry.disabled = true;
          try {
            const result = await api('/api/setup/retry', {method: 'POST', body: {token: status.setup_token}});
            if (result.started) return resolve();
            status = result;
            render();
          } catch (e) {
            error.textContent = e.message;
            retry.disabled = false;
          }
        }}, 'Retry');
        container.replaceChildren(el('div', {class: 'setup'},
          el('h2', {}, status.state === 'library_unavailable' ? 'Library unavailable' : 'Configuration needs attention'),
          error, el('p', {}, 'Your settings have not been replaced. Reconnect the library or correct the configuration, then retry.'),
          el('p', {class: 'hint setup-path'}, status.config_path), retry));
        return;
      }

      let checked = null, busy = false;
      const input = el('input', {id: 'setup-root', type: 'text', value: rootValue, spellcheck: 'false',
        placeholder: 'Full path to your library folder', autofocus: true});
      const create = el('input', {id: 'setup-create', type: 'checkbox', checked: createValue});
      const summary = el('div', {id: 'setup-summary', class: 'setup-path'});
      const error = el('p', {id: 'setup-error', class: 'setup-error', role: 'alert', hidden: true});
      const confirm = el('button', {class: 'primary', disabled: true, onclick: async () => {
        if (busy || !checked) return;
        setBusy(true, 'Starting library...');
        try {
          await api('/api/setup', {method: 'POST', body: {
            root: checked.root, create: create.checked, revision: checked.revision, token: status.setup_token,
          }});
          container.replaceChildren('Starting library...');
          resolve();
        } catch (e) {
          error.textContent = e.message;
          error.hidden = false;
          checked = null;
          setBusy(false);
        }
      }}, 'Use this library');
      const check = el('button', {onclick: async () => {
        if (busy) return;
        checked = null;
        error.hidden = true;
        summary.replaceChildren();
        setBusy(true, 'Checking the library structure...');
        try {
          checked = await api('/api/setup/validate', {method: 'POST', body: {
            root: input.value.trim(), create: create.checked, token: status.setup_token,
          }});
          summary.append(el('p', {}, checked.empty
            ? 'An empty library will be initialized with Media and Collections folders.'
            : `${fmtNumber(checked.media_count)} photos/videos and ${fmtNumber(checked.collection_count)} collections found.`),
          el('p', {class: 'hint'}, checked.root),
          el('p', {class: 'hint'}, checked.empty ? 'No photos or videos will be moved.'
            : 'Existing photos, videos and metadata will not be changed.'));
          if (checked.missing_memberships) summary.append(el('p', {class: 'hint'},
            `${fmtNumber(checked.missing_memberships)} collection references have no matching media. They will be preserved.`));
        } catch (e) {
          error.textContent = e.message;
          error.hidden = false;
        } finally {
          setBusy(false);
        }
      }}, 'Check folder');
      const cancel = el('button', {onclick: () => {
        if (busy) return;
        rootValue = input.value;
        createValue = create.checked;
        container.replaceChildren(el('div', {class: 'setup'}, el('h2', {}, 'Setup cancelled'),
          el('p', {}, 'No changes were made. You can close this tab or resume setup.'),
          el('button', {onclick: render}, 'Resume setup')));
      }}, 'Cancel');

      function setBusy(value, message = '') {
        busy = value;
        input.disabled = create.disabled = check.disabled = cancel.disabled = value;
        confirm.disabled = value || !checked;
        if (value) summary.replaceChildren(el('p', {role: 'status'}, message));
      }
      function invalidate() {
        checked = null;
        confirm.disabled = true;
        summary.replaceChildren();
        error.hidden = true;
      }
      input.addEventListener('input', invalidate);
      create.addEventListener('change', invalidate);
      input.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); check.click(); }
      });
      container.replaceChildren(el('div', {class: 'setup'},
        el('h2', {}, 'Set up your media library'),
        el('p', {}, 'Choose an empty folder for a new library, or an existing MediaMongoose library. '
          + 'Your library will contain Media and Collections folders.'),
        el('label', {for: 'setup-root'}, 'Library folder (full path)'), input,
        el('label', {class: 'check-row'}, create, 'Create this folder if it does not exist'),
        el('p', {class: 'hint'}, 'Folders with unorganized photos cannot be used directly. '
          + 'Choose an empty library and import them, or use Preview to view them without reorganizing.'),
        summary, error, el('div', {class: 'modal-buttons'}, cancel, check, confirm)));
      input.focus();
    }
    render();
  });
}
