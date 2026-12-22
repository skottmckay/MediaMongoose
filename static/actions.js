import {state, on, emit, current, parseRows, can} from './state.js';
import {api} from './api.js';
import {el, icon, toast, modal, askText, askConfirm, fmtNumber, requireCapability} from './ui.js';
import {showCurrent, reload as reloadSingle, setRotating, closeVideoForDelete, videoTimes,
  pauseVideo} from './single.js';
import {askTrim, fmtTime, fmtStart} from './trim.js';
import {loadList, refreshCollections, switchCollection, setMode, step, targetKeys, removeFromList,
  captureView, viewCurrent, invalidateLibrary} from './navigation.js';
export {loadList, refreshCollections, switchCollection, syncViews, setMode, setCurrent, step, goTo, targetKeys} from './navigation.js';

let busy = false;

function setBusy(value) {
  busy = value;
  emit('selection');
}

export function initActions() {
  on('open', idx => { state.cur = idx; setMode('single'); });
  on('step', delta => step(delta));
  on('open-collection', id => switchCollection(id));
  on('rotate', rotateCurrent);
  on('trim', trimCurrent);
  on('change-date', changeDate);
}

async function refreshAfterMutation(...refreshes) {
  const results = await Promise.allSettled(refreshes.map(async refresh => refresh()));
  const failed = refreshes.filter((_, i) => results[i].status === 'rejected');
  if (failed.length) {
    const errors = results.filter(r => r.status === 'rejected').map(r => r.reason.message).join('; ');
    toast(`The change was saved, but the view could not be refreshed: ${errors}`,
      {error: true, action: {label: 'Retry refresh', fn: () => refreshAfterMutation(...failed)}});
  }
  return results.map(r => r.status === 'fulfilled' ? r.value : false);
}

function refreshDeletedCollections(ids, photos = false) {
  const view = captureView(), openGone = ids.includes(view.cid);
  return refreshAfterMutation(refreshCollections,
    () => openGone || photos ? loadList(openGone ? null : view.cid, view.key, view) : false);
}

export async function changeDate(detail) {
  if (!requireCapability('change_date')) return;
  if (busy || current()?.key !== detail.key) return;
  const view = captureView(), key = detail.key;
  setBusy(true);
  let closed = false, saving = false;
  try {
    const options = await api(`/api/item/${key}/date`);
    if (current()?.key !== key) return;
    const result = await modal({
      title: 'Change date and time',
      width: 520,
      canClose: () => !saving,
      build: close => {
        const splitDate = date => {
          const offset = date.match(/(?:Z|[+-]\d{2}:\d{2})$/)?.[0] || '';
          return {clock: date.slice(0, date.length - offset.length), offset};
        };
        const initial = splitDate(options.date);
        const input = el('input', {type: 'datetime-local', id: 'capture-date', step: '1', value: initial.clock,
          autofocus: true});
        const offset = el('input', {type: 'text', id: 'capture-offset', value: initial.offset,
          placeholder: 'Z or +HH:MM / -HH:MM; blank if unknown'});
        const enteredDate = () => input.value + offset.value.trim();
        const timezoneText = () => {
          const value = offset.value.trim();
          return value ? `UTC offset: ${value === 'Z' ? '+00:00 (Z)' : value}` : 'Timezone unknown (local clock only).';
        };
        const timezone = el('p', {class: 'hint'}, timezoneText());
        const preview = el('p', {class: 'hint date-path'}, `Destination: ${options.rel}`);
        const error = el('p', {class: 'trim-error', role: 'alert', hidden: true});
        const preset = el('button', {type: 'button', disabled: !options.original, onclick: () => {
          const original = splitDate(options.original);
          input.value = original.clock;
          offset.value = original.offset;
          updatePreview();
          input.focus();
        }}, 'Use original time');
        const cancel = el('button', {type: 'button', onclick: () => close(null)}, 'Cancel');
        const save = el('button', {type: 'button', class: 'primary', onclick: submit}, 'Save');
        let revision = 0;
        async function updatePreview() {
          const mine = ++revision;
          timezone.textContent = timezoneText();
          preview.textContent = 'Checking destination...';
          try {
            const plan = await api(`/api/item/${key}/date?date=${encodeURIComponent(enteredDate())}`);
            if (mine === revision) preview.textContent = `Destination: ${plan.rel}`;
          } catch (e) {
            if (mine === revision) preview.textContent = e.message;
          }
        }
        async function submit() {
          if (saving) return;
          saving = true;
          [input, offset, preset, cancel, save].forEach(c => { c.disabled = true; });
          error.hidden = true;
          try {
            if (current()?.key !== key) throw new Error('The current photo changed; reopen the date editor.');
            if (detail.kind === 'video' && state.mode === 'single') {
              closed = true;
              await closeVideoForDelete();
            }
            const result = await api(`/api/item/${key}/date`, {method: 'PUT', body: {date_taken: enteredDate()}});
            if (result.changed) invalidateLibrary();
            close(result);
          } catch (e) {
            error.textContent = e.message;
            error.hidden = false;
            [input, offset, cancel, save].forEach(c => { c.disabled = false; });
            preset.disabled = !options.original;
            saving = false;
          }
        }
        [input, offset].forEach(control => {
          control.addEventListener('input', updatePreview);
          control.addEventListener('keydown', e => {
            if (e.key === 'Enter') { e.preventDefault(); submit(); }
          });
        });
        return el('div', {},
          el('label', {for: 'capture-date'}, 'Capture date and time'), input,
          el('label', {for: 'capture-offset'}, 'UTC offset (optional)'), offset, timezone,
          el('p', {}, preset, options.original ? ` ${options.original.replace('T', ' ')}`
            : ' Original time unavailable; open a cloud original first.'),
          el('p', {class: 'hint'}, 'Times are used exactly as entered, without timezone conversion. '
            + (options.organized ? 'Year/month folders follow the new date. ' : 'This folder will not be changed. ')
            + (options.prefixed ? 'The existing timestamp prefix will be updated.' : 'No timestamp prefix will be added.')),
          preview, error, el('div', {class: 'modal-buttons'}, cancel, save));
      },
    });
    if (!result) return;
    if (result.changed) offerUndo('Date and time changed', result.undo);
    else toast('Nothing changed');
    await refreshAfterMutation(refreshCollections, () => loadList(view.cid, result.key, view));
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    setBusy(false);
    if (closed && state.mode === 'single') showCurrent();
  }
}

// ---- rotate ----

export function panoramaEligible() {
  if (!can('panorama') || state.mode !== 'grid' || busy) return false;
  const items = state.items.filter(i => state.selection.has(i.key));
  if (items.length < 2 || items.some(i => i.video)) return false;
  // Dates are local wall-clock values on the server, not instants affected by the browser's DST rules.
  const times = items.map(i => Date.parse(i.iso + 'Z')).sort((a, b) => a - b);
  return times.every((time, n) => Number.isFinite(time) && (!n || time - times[n - 1] <= 60000));
}

export async function createPanorama() {
  if (!requireCapability('panorama')) return;
  if (!panoramaEligible()) return;
  const keys = targetKeys(), view = captureView(), cid = view.cid;
  setBusy(true);
  const progress = toast('Creating panorama with Hugin. Originals will be kept; this may take a few minutes.',
    {sticky: true});
  try {
    const result = await api('/api/panorama', {method: 'POST', body: {keys, collection: cid}});
    invalidateLibrary();
    toast('Panorama created. The original photos were kept.');
    await refreshAfterMutation(refreshCollections, async () => {
      const loaded = await loadList(cid, result.key, view);
      if (loaded && viewCurrent(loaded)) setMode('single');
    });
  } catch (e) {
    progress.close();
    await modal({
      title: 'Panorama error',
      width: 600,
      canClose: () => false,
      build: () => el('p', {class: 'panorama-error', role: 'alert'}, e.message),
      buttons: [{label: 'OK', primary: true}],
    });
  } finally {
    progress.close();
    setBusy(false);
  }
}

let rotating = false, toldViewerOnly = false;

/** Turns the media on screen clockwise, saved straight away (the server decides where the rotation is kept). */
export async function rotateCurrent() {
  if (!requireCapability('rotate')) return;
  const item = current();
  if (state.mode !== 'single' || !item || busy || rotating) return;
  rotating = true;
  setBusy(true);
  setRotating(true);
  let closed = false;
  try {
    if (item.video) {
      closed = true;
      await closeVideoForDelete();
    }
    const res = await api(`/api/item/${item.key}/rotate`, {method: 'POST'});
    const [row] = parseRows([res.row]);
    const listed = state.items.find(i => i.key === item.key);
    Object.assign(listed || item, {ver: row.ver, flags: row.flags});
    invalidateLibrary();
    if (!closed && state.mode === 'single' && current()?.key === item.key) reloadSingle();
    emit('rotated', item);
    if (!res.in_file && !toldViewerOnly) {
      toldViewerOnly = true;
      toast('This kind of file cannot be changed in place, so the rotation is kept in its metadata and shows only in this viewer');
    }
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    rotating = false;
    setBusy(false);
    setRotating(false);
    if (closed && state.mode === 'single' && current()?.key === item.key) showCurrent();
  }
}

// ---- trim ----

/** Asks which part of the video on screen to keep, then keeps only that (Undo brings the whole video back). */
export async function trimCurrent() {
  if (!requireCapability('trim')) return;
  const item = current();
  if (state.mode !== 'single' || !item || !item.video || busy) return;
  const view = captureView();
  setBusy(true);
  let closed = false;
  try {
    const {position, duration} = videoTimes();
    pauseVideo();
    if (document.fullscreenElement) await document.exitFullscreen();  // the dialog is not part of the stage
    const res = await askTrim(position, duration, async (start, end) => {
      if (!closed) {
        closed = true;
        await closeVideoForDelete();  // the server cannot move a file it is still sending to Trash
      }
      return api(`/api/item/${item.key}/trim`, {method: 'POST', body: {start, end}});
    });
    if (!res) return;
    invalidateLibrary();
    offerUndo(`Trimmed to ${fmtStart(res.start)}–${fmtTime(res.end)}${res.copied ? '' : ' (encoded again as an .mp4)'}`,
      res.undo);
    await refreshAfterMutation(refreshCollections, () => loadList(view.cid, res.key, view));
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    setBusy(false);
    if (closed && state.mode === 'single') showCurrent();
  }
}

// ---- delete ----

/** Remembers what Undo would bring back (null when nothing), for the toolbar button. */
export function setUndo(undo) {
  state.undo = undo ?? null;
  emit('undo');
}

let undoToast = null;

/** Tells the user what was deleted, with a button to take it back. */
function offerUndo(message, undo) {
  setUndo(undo);
  undoToast?.close();
  undoToast = toast(message, {action: {label: 'Undo', fn: () => undoDelete()}, ms: 8000});
}

/** Takes the latest deletion (or trim) back out of Trash and shows what came back. */
export async function undoDelete() {
  if (!requireCapability('undo')) return;
  if (busy) return;
  if (!state.undo) { toast('Nothing to undo'); return; }
  const view = captureView();
  setBusy(true);
  undoToast?.close();
  const closing = state.mode === 'single' && current()?.video;  // it may be the trimmed copy that Undo deletes
  try {
    if (closing) await closeVideoForDelete();
    const res = await api('/api/undo', {method: 'POST'});
    setUndo(res.undo);
    invalidateLibrary();
    const {photos, collections} = res.restored;
    if (photos.length || collections.length) {
      toast(res.label.replace(/^Deleted /, 'Restored ').replace(/^Trimmed /, 'Undid the trim of ')
        .replace(/^Changed date of /, 'Restored date of '));
    }
    for (const text of res.errors) toast(`Could not restore ${text}`, {error: true});
    const [, loaded] = await refreshAfterMutation(refreshCollections,
      () => loadList(view.cid, photos[0] ?? view.key, view));
    if (loaded && viewCurrent(loaded) && state.mode === 'grid' && photos.length > 1) {
      const back = new Set(photos);
      state.selection = new Set(state.items.filter(i => back.has(i.key)).map(i => i.key));
      emit('selection');
    } else if (loaded && viewCurrent(loaded) && state.mode === 'collections' && collections.length) {
      state.picked = new Set(collections);
      state.pickCur = state.pickAnchor = Math.max(0, state.collections.findIndex(c => c.id === collections[0]));
      emit('picked');
    }
  } catch (e) {
    toast(e.message, {error: true});
    api('/api/undo').then(res => setUndo(res.undo), () => {});
  } finally {
    setBusy(false);
    if (closing && state.mode === 'single') showCurrent();
  }
}

export async function deleteSelected() {
  if (!requireCapability('delete')) return;
  if (state.mode === 'collections') return deleteCollections();
  const keys = targetKeys();
  if (!keys.length || busy) return;
  setBusy(true);
  let stoppedSingle = false;
  try {
    if (keys.length > 1) {
      const ok = await askConfirm('Delete photos',
        `Move ${fmtNumber(keys.length)} photos and their metadata files to Trash?`);
      if (!ok) return;
    }
    if (state.mode === 'single') {
      stoppedSingle = true;
      await closeVideoForDelete();
    }
    const res = await api('/api/delete', {method: 'POST', body: {keys}});
    invalidateLibrary();
    if (res.deleted.length) {
      offerUndo(res.deleted.length === 1 ? 'Moved to Trash' : `Moved ${fmtNumber(res.deleted.length)} photos to Trash`,
        res.undo);
      removeFromList(res.deleted);
    }
    for (const err of res.errors) toast(err.collection ? err.error : `Could not delete: ${err.error}`, {error: true});
    if (res.deleted.length) await refreshAfterMutation(refreshCollections);
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    setBusy(false);
    if (stoppedSingle && state.mode === 'single') showCurrent();
  }
}

// ---- collections ----

export const cleanupEligible = () => can('collections') && state.mode === 'collections' && !busy;

export async function cleanupCollections() {
  if (!requireCapability('collections')) return;
  if (!cleanupEligible()) return;
  const view = captureView();
  setBusy(true);
  try {
    const preview = await api('/api/collections/missing');
    if (!viewCurrent(view)) return;
    const count = preview.collections.reduce((sum, c) => sum + c.items.length, 0);
    if (!count) return toast('No missing collection members');
    const confirmed = await modal({
      title: 'Remove missing collection members',
      width: 560,
      build: () => el('div', {},
        el('p', {}, `Remove ${fmtNumber(count)} missing memberships from ${fmtNumber(preview.collections.length)} collections?`),
        el('div', {class: 'picker-list'}, preview.collections.map(c =>
          el('p', {}, `${c.name}: ${fmtNumber(c.items.length)} missing`))),
        el('p', {class: 'hint'}, 'Missing does not necessarily mean deleted. Reconnect drives, finish syncing and Rescan '
          + 'before continuing. Only the listed references are removed; photos are not deleted. Original collection '
          + 'files are backed up in the collections folder under _backups.')),
      buttons: [{label: 'Cancel', value: false}, {label: 'Remove missing members', primary: true, value: true}],
    });
    if (!confirmed) return;
    const result = await api('/api/collections/prune-missing', {method: 'POST', body: {revision: preview.revision}});
    invalidateLibrary();
    toast(`Removed ${fmtNumber(result.removed)} missing memberships from ${fmtNumber(result.collections)} collections.`
      + (result.backup ? ` Backups: ${result.backup}` : ''), {ms: 8000});
    for (const error of result.errors) toast(`Could not clean up “${error.collection}”: ${error.error}`, {error: true});
    await refreshAfterMutation(refreshCollections, () => loadList(view.cid, view.key, view));
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    setBusy(false);
  }
}

export function exportEligible() {
  return can('export') && state.mode === 'collections' && !busy && state.picked.size === 1
    && state.collections.some(c => state.picked.has(c.id));
}

export async function exportCollection() {
  if (!requireCapability('export')) return;
  if (!exportEligible()) return;
  const collection = state.collections.find(c => state.picked.has(c.id));
  let exporting = false;
  setBusy(true);
  try {
    const result = await modal({
      title: `Export collection: ${collection.name}`,
      width: 560,
      canClose: () => !exporting,
      build: close => {
        const input = el('input', {id: 'export-folder', type: 'text', autofocus: true, spellcheck: 'false'});
        const error = el('p', {class: 'export-error', role: 'alert', hidden: true});
        const cancel = el('button', {type: 'button', onclick: () => close(null)}, 'Cancel');
        const ok = el('button', {type: 'button', class: 'primary', onclick: () => submit()}, 'Export');

        async function submit() {
          if (exporting) return;
          if (!input.value.trim()) {
            error.textContent = 'Enter the full path of the destination folder';
            error.hidden = false;
            input.focus();
            return;
          }
          exporting = true;
          input.disabled = cancel.disabled = ok.disabled = true;
          ok.textContent = 'Exporting...';
          error.hidden = true;
          try {
            close(await api(`/api/collections/${encodeURIComponent(collection.id)}/export`,
              {method: 'POST', body: {folder: input.value.trim()}}));
          } catch (e) {
            error.textContent = e.message;
            error.hidden = false;
            input.disabled = cancel.disabled = ok.disabled = false;
            ok.textContent = 'Export';
            input.focus();
          } finally {
            exporting = false;
          }
        }

        input.addEventListener('keydown', e => {
          if (e.key === 'Enter') { e.preventDefault(); submit(); }
        });
        return el('div', {},
          el('label', {for: 'export-folder'}, 'Destination folder (full path)'), input,
          el('p', {class: 'hint'}, 'Copy all photos, videos and their metadata here, keeping their filenames. '
            + 'The folder is created if needed. Identical files are skipped; different files are never overwritten. '
            + 'Online-only originals will be downloaded. Originals stay unchanged.'),
          error, el('div', {class: 'modal-buttons'}, cancel, ok));
      },
    });
    if (result) toast(`Exported ${fmtNumber(result.items)} photos/videos to ${result.folder}. `
      + `${fmtNumber(result.copied)} files copied; ${fmtNumber(result.skipped)} identical files skipped.`, {ms: 8000});
  } finally {
    setBusy(false);
  }
}

/** Deletes the collections selected in the collections view, and if asked also the photos in them. */
async function deleteCollections() {
  if (!requireCapability('collections')) return;
  const chosen = state.collections.filter(c => state.picked.has(c.id));
  if (!chosen.length || busy) return;
  setBusy(true);
  try {
    const one = chosen.length === 1, photoCount = chosen.reduce((sum, c) => sum + c.count, 0);
    let box;
    const answer = await modal({
      title: one ? 'Delete collection' : 'Delete collections',
      build: () => el('div', {},
        el('p', {}, one ? `Delete the collection “${chosen[0].name}”?` : `Delete ${fmtNumber(chosen.length)} collections?`),
        el('label', {class: 'check-row'}, box = el('input', {type: 'checkbox'}),
          el('span', {}, `Also move the photos in ${one ? 'it' : 'them'} (up to ${fmtNumber(photoCount)}) to Trash`)),
        el('p', {class: 'hint'}, 'Unless this is ticked the photos are kept. Photos that are also in other collections will '
          + 'be removed from those too if their last copy is deleted. Undo restores those memberships.')),
      buttons: [{label: 'Cancel', value: null}, {label: 'Delete', primary: true, value: () => ({photos: box.checked})}],
    });
    if (!answer) return;
    const group = 'g' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);  // so one Undo brings back all of them
    const result = await withProgress(answer.photos ? photoCount : chosen.length, 'Deleting…', async () => {
      const out = {collections: 0, ids: [], photos: 0, errors: [], undo: undefined};
      const query = new URLSearchParams({group});
      if (answer.photos) query.set('photos', '1');
      for (const c of chosen) {
        try {
          const res = await api(`/api/collections/${encodeURIComponent(c.id)}?${query}`, {method: 'DELETE'});
          out.undo = res.undo;
          setUndo(res.undo);
          invalidateLibrary();
          out.photos += res.photos.deleted.length;
          for (const err of res.photos.errors) out.errors.push(`Could not delete a photo from “${c.name}”: ${err.error}`);
          if (res.deleted) { out.collections++; out.ids.push(c.id); }
        } catch (e) {
          out.errors.push(`“${c.name}”: ${e.message}`);
        }
      }
      return out;
    });
    state.picked = new Set([...state.picked].filter(id => !result.ids.includes(id)));
    emit('picked');
    for (const text of result.errors) toast(text, {error: true});
    const parts = [`Deleted ${fmtNumber(result.collections)} ${result.collections === 1 ? 'collection' : 'collections'}`];
    if (answer.photos) parts.push(`${fmtNumber(result.photos)} ${result.photos === 1 ? 'photo' : 'photos'} moved to Trash`);
    if (result.undo) offerUndo(parts.join(' and '), result.undo);
    else toast(parts.join(' and '));
    await refreshDeletedCollections(result.ids, result.photos > 0);
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    setBusy(false);
  }
}

async function pickCollection() {
  let filter, list, hot = 0, shown = [], pick = () => {};
  const draw = () => {
    const text = filter.value.trim(), needle = text.toLowerCase();
    const matches = state.collections.filter(c => c.name.toLowerCase().includes(needle));
    shown = [{create: true, name: text}, ...matches];
    hot = Math.min(hot, shown.length - 1);
    list.replaceChildren(...shown.map((entry, i) => el('div',
      {class: 'picker-item' + (entry.create ? ' new' : '') + (i === hot ? ' hot' : ''), onclick: () => pick(entry)},
      entry.create ? el('div', {}, icon('plus', 14), ' ', text ? `New collection “${text}”` : 'New collection…')
        : [el('div', {}, entry.name), el('span', {}, fmtNumber(entry.count))])));
    list.children[hot]?.scrollIntoView({block: 'nearest'});
  };
  return modal({
    title: 'Add to collection',
    width: 380,
    build: close => {
      pick = close;
      filter = el('input', {type: 'text', placeholder: 'Filter, or type a name for a new one', autofocus: true});
      list = el('div', {class: 'picker-list'});
      filter.addEventListener('input', () => { hot = filter.value.trim() && shown.length > 1 ? 1 : 0; draw(); });
      filter.addEventListener('keydown', e => {
        if (e.key === 'ArrowDown') { hot = Math.min(shown.length - 1, hot + 1); draw(); e.preventDefault(); }
        else if (e.key === 'ArrowUp') { hot = Math.max(0, hot - 1); draw(); e.preventDefault(); }
        else if (e.key === 'Enter') { e.preventDefault(); pick(shown[hot]); }
      });
      draw();
      return el('div', {}, filter, list);
    },
    buttons: [{label: 'Cancel', value: null}],
  });
}

async function withProgress(count, text, fn) {
  const note = count > 3 ? toast(text, {sticky: true}) : null;
  try { return await fn(); } finally { note?.close(); }
}

export async function createCollection(keys, name = null) {
  if (!requireCapability('collections')) return;
  if (!keys.length) return;
  name = name || await askText('New collection', '', 'Collection name', 'Create');
  if (!name) return;
  try {
    const made = await withProgress(keys.length, 'Creating collection…',
      () => api('/api/collections', {method: 'POST', body: {name, keys}}));
    invalidateLibrary();
    toast(`Created “${made.name}” with ${fmtNumber(made.count)} ${made.count === 1 ? 'photo' : 'photos'}`,
      {action: {label: 'Open', fn: () => switchCollection(made.id)}, ms: 6000});
    await refreshAfterMutation(refreshCollections);
  } catch (e) {
    toast(e.message, {error: true});
  }
}

export async function addToCollection(keys = targetKeys(true)) {
  if (!requireCapability('collections')) return;
  if (!keys.length) return;
  const choice = await pickCollection();
  if (!choice) return;
  if (choice.create) return createCollection(keys, choice.name || null);
  try {
    const res = await withProgress(keys.length, 'Adding to collection…',
      () => api(`/api/collections/${encodeURIComponent(choice.id)}/add`, {method: 'POST', body: {keys}}));
    invalidateLibrary();
    const added = res.added ? `Added ${fmtNumber(res.added)} to “${choice.name}”` : `Already in “${choice.name}”`;
    toast(res.added && res.already ? `${added} (${fmtNumber(res.already)} already there)` : added);
    await refreshAfterMutation(refreshCollections);
  } catch (e) {
    toast(e.message, {error: true});
  }
}

export const newCollectionFromSelection = () => createCollection(targetKeys(true));

export async function removeFromCollection() {
  if (!requireCapability('collections')) return;
  const coll = state.collection, keys = targetKeys();
  if (!coll || !keys.length) return;
  try {
    await api(`/api/collections/${encodeURIComponent(coll.id)}/remove`, {method: 'POST', body: {keys}});
    invalidateLibrary();
    if (state.collection?.id === coll.id) removeFromList(keys);
    toast(`Removed ${fmtNumber(keys.length)} from “${coll.name}” (the photos are kept)`);
    await refreshAfterMutation(refreshCollections);
  } catch (e) {
    toast(e.message, {error: true});
  }
}

export async function renameCollection() {
  if (!requireCapability('collections')) return;
  const coll = state.collection;
  if (!coll) return;
  const name = await askText('Rename collection', coll.name, 'Collection name', 'Rename');
  if (!name || name === coll.name) return;
  try {
    await api(`/api/collections/${encodeURIComponent(coll.id)}/rename`, {method: 'POST', body: {name}});
    if (state.collection?.id === coll.id) state.collection = {...state.collection, name};
    state.collections = state.collections.map(c => c.id === coll.id ? {...c, name} : c);
    invalidateLibrary();
    emit('collections');
    await refreshAfterMutation(refreshCollections);
  } catch (e) {
    toast(e.message, {error: true});
  }
}

export async function deleteCollection() {
  if (!requireCapability('collections')) return;
  const coll = state.collection;
  if (!coll || busy) return;
  const ok = await askConfirm('Delete collection', `Delete the collection “${coll.name}”? The photos in it are not deleted.`,
    'Delete collection');
  if (!ok) return;
  if (busy) return;
  setBusy(true);
  try {
    const res = await api(`/api/collections/${encodeURIComponent(coll.id)}`, {method: 'DELETE'});
    invalidateLibrary();
    offerUndo(`Deleted the collection “${coll.name}”`, res.undo);
    await refreshDeletedCollections([coll.id]);
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    setBusy(false);
  }
}
