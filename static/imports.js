import {state, can, on} from './state.js';
import {api} from './api.js';
import {el, modal, modalOpen, setButton, toast, fmtNumber, fmtSize} from './ui.js';
import {captureView, invalidateLibrary, refreshCollections, loadList} from './navigation.js';

const pollingStates = new Set(['exporting', 'scanning', 'preflight', 'planning', 'awaiting_preference', 'importing']);
const resumableStates = new Set(['interrupted', 'recovery_required']);
const labels = {
  exporting: 'Exporting from Apple Photos', scanning: 'Scanning source', preflight: 'Ready to copy', planning: 'Checking for duplicates',
  awaiting_preference: 'Choose a duplicate preference', importing: 'Importing',
  completed: 'Import completed', cancelled: 'Import cancelled', failed: 'Import failed',
  interrupted: 'Import interrupted', recovery_required: 'Import needs recovery',
};
let initialized = false, token = null, job = null, dialog = null, timer = null;
let photos = null;
let busy = false, failure = '', requestRevision = 0, libraryVersion = 0, libraryUpdated = 0;
const choices = {source: '', allow_download: false, prefer: 'existing', update_dates: false};

export function isPhotosLibrary(path) {
  return /\.photos?library(?:[\\/]|$)/i.test(path.trim().replace(/[\\/]+$/, ''));
}

function syncButton() {
  const button = document.getElementById('btn-import');
  if (!button) return;
  button.hidden = state.mode !== 'grid' || !can('import');
  button.title = job && pollingStates.has(job.state) ? 'Open import progress'
    : job && resumableStates.has(job.state) ? 'Review and resume the interrupted import'
    : 'Import photos and videos into the library';
}

function stopPolling() {
  clearTimeout(timer);
  timer = null;
}

function schedulePoll() {
  stopPolling();
  if (dialog && can('import') && !busy && !failure && pollingStates.has(job?.state)) {
    timer = setTimeout(poll, 500);
  }
}

function rememberChoices() {
  const fields = dialog?.fields;
  if (fields?.source) choices.source = fields.source.value;
  if (fields?.download) choices.allow_download = fields.download.checked;
  if (fields?.prefer) choices.prefer = fields.prefer.value;
  if (fields?.dates) choices.update_dates = fields.dates.checked;
}

function showFailure(error) {
  failure = error.message || 'The import could not be reached.';
  stopPolling();
  render();
  if (!dialog) toast(`Import: ${failure}`, {
    error: true, sticky: true, action: {label: 'Retry', fn: () => { openImport(); discover(); }},
  });
}

async function refreshLibrary() {
  const version = libraryVersion;
  if (version === libraryUpdated) return;
  const scope = captureView();
  await refreshCollections();
  if (await loadList(scope.cid, scope.key, scope)) {
    libraryUpdated = Math.max(libraryUpdated, version);
  }
}

async function receive(next) {
  const previous = job;
  job = next;
  if (job?.id !== previous?.id) {
    choices.allow_download = choices.update_dates = false;
    choices.prefer = 'existing';
  }
  const committed = job?.committed ?? 0;
  const committedChanged = committed !== (previous?.id === job?.id ? previous?.committed ?? 0 : 0);
  const finished = committed > 0 && ['completed', 'cancelled'].includes(job?.state)
    && (previous?.id !== job.id || previous?.state !== job.state);
  if (committedChanged || finished) {
    libraryVersion++;
    invalidateLibrary();
  }
  syncButton();
  render();
  await refreshLibrary();
}

async function discover() {
  if (!can('import') || busy) return;
  stopPolling();
  const revision = ++requestRevision;
  busy = true;
  failure = '';
  render();
  try {
    const data = await api('/api/import');
    if (revision !== requestRevision) return;
    if (!data.token) throw new Error('The server did not provide import authorization. Retry or reload the page.');
    token = data.token;
    photos = data.photos || null;
    await receive(data.job);
  } catch (error) {
    if (revision === requestRevision) showFailure(error);
  } finally {
    if (revision === requestRevision) {
      busy = false;
      render();
      schedulePoll();
    }
  }
}

async function poll() {
  timer = null;
  if (!dialog || !can('import') || busy || failure || !job) return;
  const revision = ++requestRevision;
  try {
    const next = await api(`/api/import/${job.id}`);
    if (revision !== requestRevision) return;
    await receive(next);
  } catch (error) {
    if (revision === requestRevision) showFailure(error);
  } finally {
    if (revision === requestRevision) schedulePoll();
  }
}

async function submit(action = '') {
  if (!can('import') || busy || failure || !token) return;
  rememberChoices();
  let body = {};
  if (!action) {
    const source = choices.source.trim();
    if (!/^(?:[a-z]:[\\/]|\\\\[^\\]+\\[^\\]+|\/)/i.test(source)) {
      dialog.fields.validation.textContent = 'Enter an absolute source folder path on this computer.';
      dialog.fields.source.focus();
      return;
    }
    body = {source};
  } else if (action === 'continue') {
    body = {allow_download: choices.allow_download};
    if (job?.state === 'awaiting_preference') {
      body.prefer = choices.prefer;
      body.update_dates = choices.update_dates;
    }
  }
  const path = action ? `/api/import/${job.id}/${action}` : '/api/import';
  const revision = ++requestRevision;
  stopPolling();
  busy = true;
  render();
  try {
    const next = await api(path, {method: 'POST', body: {...body, token}});
    if (revision !== requestRevision) return;
    await receive(next);
  } catch (error) {
    // A lost response may follow a successful commit. Retry reads status, never repeats a write.
    if (revision === requestRevision) showFailure(error);
  } finally {
    if (revision === requestRevision) {
      busy = false;
      render();
      schedulePoll();
    }
  }
}

function checkbox(text, checked) {
  const input = el('input', {type: 'checkbox'});
  input.checked = checked;
  return {input, row: el('label', {class: 'check-row'}, input, el('span', {}, text))};
}

function duplicateCard(label, item = {}) {
  return el('section', {class: 'import-duplicate'}, el('h3', {}, label),
    ...[['File', 'file'], ['Title', 'title'], ['Capture date', 'date_taken'], ['Description', 'description']]
      .map(([name, key]) => el('div', {}, el('strong', {}, `${name}: `),
        el('span', {}, item?.[key] || 'Not set'))));
}

function buildStage(context) {
  const fields = context.fields = {}, stage = context.stage;
  stage.replaceChildren();
  context.actions.replaceChildren();
  context.controls = [];
  context.primary = null;
  const action = (text, fn, primary = false, danger = false) => {
    const button = el('button', {
      type: primary ? 'submit' : 'button', class: primary ? 'primary' : danger ? 'danger' : '',
      onclick: event => { event.preventDefault(); return fn(); },
    }, text);
    if (primary) context.primary = fn;
    context.controls.push(button);
    context.actions.append(button);
  };
  if (!job) {
    fields.source = el('input', {id: 'import-source', type: 'text', value: choices.source,
      placeholder: 'Absolute folder path', autofocus: true, autocomplete: 'off',
      oninput: () => syncSourceKind(context)});
    fields.validation = el('p', {class: 'import-error', role: 'alert'});
    fields.photosNote = el('p', {class: 'hint'});
    stage.append(el('label', {for: 'import-source'}, 'Source folder on this computer'),
      fields.source, fields.validation, fields.photosNote);
    context.controls.push(fields.source);
    if (photos) {
      const choose = el('button', {type: 'button', onclick: () => {
        fields.source.value = photos.library;
        syncSourceKind(context);
        fields.source.focus();
      }}, 'Use Apple Photos library');
      choose.hidden = !photos.library;
      stage.append(el('div', {class: 'modal-buttons'}, choose));
      context.controls.push(choose);
    }
    action('Scan source', () => submit(), true);
    fields.start = context.controls[context.controls.length - 1];
    syncSourceKind(context);
    return;
  }
  fields.progress = el('p', {'aria-live': 'polite'});
  fields.counts = el('p', {class: 'import-counts'});
  stage.append(fields.progress);
  if (job.state === 'exporting') {
    stage.append(el('p', {class: 'hint'}, 'Photos may open to download iCloud originals. Keep the Mac awake and online; '
      + 'cancelling stops the export without importing anything, and a later import starts the export again.'));
  } else if (job.state === 'preflight') {
    fields.preflight = el('p');
    stage.append(fields.preflight);
    if (job.origin) {
      stage.append(el('p', {class: 'hint'}, 'Confirm to copy the exported items into the library.'));
    } else {
      const download = checkbox('Allow downloading cloud-only photos, videos and metadata', choices.allow_download);
      fields.download = download.input;
      stage.append(download.row,
        el('p', {class: 'hint'}, 'Leave this unchecked to skip cloud-only items. Confirm to copy into the library.'));
      context.controls.push(fields.download);
    }
    action('Copy to library', () => submit('continue'), true);
  } else if (job.state === 'awaiting_preference') {
    fields.duplicates = el('p');
    fields.pair = el('div', {class: 'import-pair'});
    fields.prefer = el('select', {id: 'import-preference'},
      el('option', {value: 'existing'}, 'Prefer existing library values'),
      el('option', {value: 'incoming'}, 'Prefer incoming values'));
    fields.prefer.value = choices.prefer;
    const dates = checkbox('Apply resolved capture dates and move affected library files (whole batch)', choices.update_dates);
    fields.dates = dates.input;
    fields.dateChanges = el('p', {class: 'hint'});
    stage.append(fields.duplicates, fields.pair,
      el('p', {}, 'Choose one preference for every duplicate in this import. Missing values are always preserved.'),
      el('label', {for: 'import-preference'}, 'Batch preference'), fields.prefer,
      dates.row, fields.dateChanges,
      el('p', {class: 'hint'}, 'Date changes are resolved independently of the metadata preference. Leave unchecked to preserve existing capture dates and file locations.'));
    context.controls.push(fields.prefer, fields.dates);
    action('Continue import', () => submit('continue'), true);
  } else if (resumableStates.has(job.state)) {
    stage.append(el('p', {}, 'The import stopped before finishing. Resume to recover safely before cancellation is available; review any new confirmation before continuing.'));
    action('Resume import', () => submit('resume'), true);
  } else if (['completed', 'cancelled', 'failed'].includes(job.state)) {
    if (job.state === 'failed') stage.append(el('p', {}, 'Review the issues below before starting another import.'));
    action('New import', () => {
      rememberChoices();
      job = null;
      choices.source = '';
      syncButton();
      render();
    });
  }
  stage.append(fields.counts);
  fields.issues = el('div', {class: 'import-issues'});
  stage.append(fields.issues);
  if (pollingStates.has(job.state)) {
    action('Cancel import', () => submit('cancel'), false, true);
  }
}

function syncSourceKind(context) {
  const fields = context.fields;
  const library = isPhotosLibrary(fields.source.value);
  fields.start.textContent = library ? 'Export from Photos' : 'Scan source';
  fields.photosNote.hidden = !library;
  fields.photosNote.textContent = !library ? ''
    : !photos ? 'Apple Photos libraries can be imported only on macOS.'
    : !photos.osxphotos ? `Importing from Apple Photos requires osxphotos. ${photos.install}`
    : 'MediaMongoose exports this library with osxphotos into a temporary folder, downloading iCloud '
      + 'originals through Photos as needed, then asks you to confirm the copy. Photos keeps its own '
      + 'copies; the temporary export is removed afterwards. This can take hours and needs free space '
      + 'for the export. MediaMongoose needs Full Disk Access and permission to control Photos.';
}

function render() {
  const context = dialog;
  if (!context) return;
  const stageKey = job ? `${job.id}:${job.state}` : `source:${JSON.stringify(photos)}`;
  if (context.stageKey !== stageKey) {
    if (context.jobId === job?.id) rememberChoices();
    context.jobId = job?.id;
    context.stageKey = stageKey;
    buildStage(context);
    context.pairKey = context.issueKey = null;
  }
  const fields = context.fields;
  context.destination.textContent = job?.destination ? `Library destination: ${job.destination}`
    : 'Destination: your library’s Media folder, never the currently selected curated collection.';
  context.source.textContent = job?.origin?.library ? `Source: Apple Photos library ${job.origin.library}`
    : job?.source ? `Source: ${job.source}` : '';
  context.source.hidden = !job?.source;
  context.status.textContent = busy ? 'Checking import…' : job ? labels[job.state] || job.state : 'Choose a source folder';
  context.error.textContent = failure;
  context.error.hidden = !failure;
  context.retry.hidden = !failure;
  context.retry.disabled = busy;
  for (const control of context.controls) control.disabled = busy || !!failure || !token;
  if (!job) return;
  fields.progress.textContent = `${job.phase || labels[job.state] || job.state}`
    + (job.total ? ` · ${fmtNumber(job.done ?? 0)} of ${fmtNumber(job.total)}` : '');
  const counts = job.counts || {};
  fields.counts.textContent = [
    ['imported', 'imported'], ['merged', 'merged'], ['already_imported', 'already imported'],
    ['skipped', 'skipped'], ['needs_review', 'need review'], ['failed', 'failed'],
  ].map(([key, text]) => `${fmtNumber(counts[key] ?? 0)} ${text}`).join(' · ');
  if (fields.preflight) {
    const p = job.preflight || {};
    fields.preflight.textContent = `${fmtNumber(p.supported ?? 0)} supported · ${fmtNumber(p.unsupported ?? 0)} unsupported`
      + ` · ${fmtNumber(p.cloud_only ?? 0)} cloud-only. Source size: ${fmtSize(p.bytes ?? 0)}.`
      + (p.available_bytes != null ? ` Available space: ${fmtSize(p.available_bytes)}.` : '');
  }
  if (fields.duplicates) {
    fields.duplicates.textContent = `First duplicate of ${fmtNumber(job.duplicate_count ?? 0)}:`;
    fields.dateChanges.textContent = `${fmtNumber(job.date_changes ?? 0)} possible capture-date changes in this batch.`;
    const pairKey = JSON.stringify(job.first_duplicate);
    if (context.pairKey !== pairKey) {
      context.pairKey = pairKey;
      fields.pair.replaceChildren(duplicateCard(job.first_duplicate?.existing?.in_batch
        ? 'Earlier item in this batch' : 'Existing library item', job.first_duplicate?.existing),
        duplicateCard('Incoming item', job.first_duplicate?.incoming));
    }
  }
  const issueKey = JSON.stringify([job.issues, job.issues_total]);
  if (context.issueKey !== issueKey) {
    context.issueKey = issueKey;
    const issues = job.issues || [];
    fields.issues.replaceChildren(...(issues.length || job.issues_total ? [
      el('h3', {}, `Issues (${fmtNumber(job.issues_total ?? issues.length)})`),
      el('ul', {}, ...issues.map(issue => el('li', {},
        [issue.file, issue.kind, issue.error].filter(Boolean).join(' — ')))),
      ...(job.issues_total > issues.length ? [el('p', {class: 'hint'}, `Showing ${fmtNumber(issues.length)} issues.`)] : []),
    ] : []));
  }
}

export function openImport() {
  if (!can('import') || state.mode !== 'grid' || dialog || modalOpen()) return;
  const context = {};
  dialog = context;
  const cleanup = () => {
    if (dialog !== context) return;
    rememberChoices();
    stopPolling();
    dialog = null;
  };
  const closed = modal({
    title: 'Import photos and videos', width: 680,
    canClose: () => { cleanup(); return true; },
    build: close => {
      context.destination = el('p', {class: 'import-path'});
      context.source = el('p', {class: 'import-path'});
      context.status = el('h3', {'aria-live': 'polite'});
      context.stage = el('div', {class: 'import-stage'});
      context.error = el('p', {class: 'import-error', role: 'alert'});
      context.retry = el('button', {type: 'button', onclick: discover}, 'Retry');
      context.actions = el('div', {class: 'modal-buttons'});
      render();
      return el('form', {class: 'import-workflow', onsubmit: event => {
        event.preventDefault();
        if (!busy && !failure) context.primary?.();
      }},
      el('p', {}, 'Originals remain unchanged. Photos and videos are copied into your library, with conversions when needed.'),
      context.destination, context.source, context.status, context.stage,
      context.error, context.retry, context.actions,
      el('p', {class: 'hint'}, 'Closing this window does not cancel the import. Cancellation keeps completed changes; it is not a full Undo.'),
      el('div', {class: 'modal-buttons'}, el('button', {type: 'button', onclick: () => { cleanup(); close(null); }}, 'Close')));
    },
  });
  closed.then(cleanup);
  if (!busy && !failure) discover();
  return closed;
}

export function initImport() {
  if (initialized) return;
  initialized = true;
  const button = document.getElementById('btn-import');
  if (button) {
    setButton(button, 'folderPlus', ' Import');
    button.onclick = openImport;
  }
  on('mode', syncButton);
  on('capabilities', syncButton);
  syncButton();
  if (can('import')) return discover();
}
