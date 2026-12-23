import {api} from './api.js';
import {el} from './ui.js';

export function setupLibrary(status) {
  const container = document.getElementById('loading-text');
  return new Promise(resolve => {
    let rootValue = '';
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

      let busy = false;
      const input = el('input', {id: 'setup-root', type: 'text', value: rootValue, spellcheck: 'false',
        placeholder: 'Full path to your library folder', autofocus: true});
      const summary = el('div', {id: 'setup-summary', class: 'setup-path'});
      const error = el('p', {id: 'setup-error', class: 'setup-error', role: 'alert', hidden: true});
      const confirm = el('button', {class: 'primary', disabled: true, onclick: async () => {
        const root = input.value.trim();
        if (busy || !root) return;
        error.hidden = true;
        setBusy(true, 'Checking the library structure...');
        try {
          const checked = await api('/api/setup/validate', {method: 'POST', body: {
            root, token: status.setup_token,
          }});
          setBusy(true, 'Starting library...');
          await api('/api/setup', {method: 'POST', body: {
            root: checked.root, revision: checked.revision, token: status.setup_token,
          }});
          container.replaceChildren('Starting library...');
          resolve();
        } catch (e) {
          error.textContent = e.message;
          error.hidden = false;
          setBusy(false);
        }
      }}, 'Use this library');
      const cancel = el('button', {onclick: () => {
        if (busy) return;
        rootValue = input.value;
        container.replaceChildren(el('div', {class: 'setup'}, el('h2', {}, 'Setup cancelled'),
          el('p', {}, 'No changes were made. You can close this tab or resume setup.'),
          el('button', {onclick: render}, 'Resume setup')));
      }}, 'Cancel');

      function setBusy(value, message = '') {
        busy = value;
        input.disabled = cancel.disabled = value;
        confirm.disabled = value || !input.value.trim();
        summary.replaceChildren(...(value ? [el('p', {role: 'status'}, message)] : []));
      }
      function invalidate() {
        confirm.disabled = busy || !input.value.trim();
        error.hidden = true;
      }
      input.addEventListener('input', invalidate);
      input.addEventListener('keydown', e => {
        if (e.key === 'Enter') { e.preventDefault(); confirm.click(); }
      });
      container.replaceChildren(el('div', {class: 'setup'},
        el('h2', {}, 'Set up your media library'),
        el('p', {}, 'Choose an empty folder for a new library, or an existing MediaMongoose library. '
          + 'Your library will contain Media and Collections folders.'),
        el('label', {for: 'setup-root'}, 'Library folder (full path)'), input,
        el('p', {class: 'hint'}, 'Folders with unorganized photos cannot be used directly. '
          + 'Choose an empty library and import them, or use Preview to view them without reorganizing.'),
        summary, error, el('div', {class: 'modal-buttons'}, cancel, confirm)));
      setBusy(false);
      input.focus();
    }
    render();
  });
}
