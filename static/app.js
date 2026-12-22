import {state, on, emit, current, save, can} from './state.js';
import {api, sleep} from './api.js';
import {el, setButton, toast, modalOpen, fmtNumber} from './ui.js';
import {initGrid, SIZE_LABELS, setThumb, move, clearSelection, selectAll, toggleCurrent} from './grid.js';
import {initSingle, togglePlay} from './single.js';
import {initPanel} from './panel.js';
import {initCollections, onKey as collectionsKey, clearPicked} from './collections.js';
import {openNavigator} from './navigator.js';
import {loadDetail} from './detail.js';
import {captureView, viewCurrent, invalidateLibrary} from './navigation.js';
import {setupLibrary} from './setup.js';
import {initImport} from './imports.js';
import {
  initActions, loadList, refreshCollections, switchCollection, setMode, setCurrent, goTo, step, deleteSelected,
  addToCollection, newCollectionFromSelection, removeFromCollection, renameCollection, deleteCollection, rotateCurrent,
  trimCurrent, undoDelete, setUndo, panoramaEligible, createPanorama, exportEligible, exportCollection,
  cleanupEligible, cleanupCollections,
} from './actions.js';

const $ = id => document.getElementById(id);

async function waitReady(onProgress) {
  for (;;) {
    const s = await api('/api/status');
    if (s.state === 'ready') return s;
    if (['setup', 'configuration_error', 'library_unavailable'].includes(s.state)) {
      document.body.classList.add('starting-library');
      await setupLibrary(s);
      continue;
    }
    if (s.state === 'error') throw new Error(s.error || 'The scan failed');
    onProgress(s.total ? `Scanning… ${fmtNumber(s.done)} of ${fmtNumber(s.total)}` : 'Scanning the folders…');
    await sleep(400);
  }
}

// ---- toolbar ----

function setupToolbar() {
  setButton($('btn-grid'), 'grid', ' Grid');
  setButton($('btn-single'), 'image', ' Photo');
  setButton($('btn-collections'), 'layers', ' Collections');
  setButton($('zoom-out'), 'minus');
  setButton($('zoom-in'), 'plus');
  setButton($('btn-date'), 'calendar', ' Go to date');
  setButton($('btn-rescan'), 'refresh');
  setButton($('btn-undo'), 'undo', ' Undo');
  setButton($('btn-panel'), 'panel');
  setButton($('coll-rename'), 'edit');
  setButton($('coll-delete'), 'trash');
  setButton($('btn-cleanup'), 'minus', ' Remove missing members');
  const labels = {add: ['folderPlus', ' Add to collection'], new: ['plus', ' New collection'],
    panorama: ['image', ' Panorama'], export: ['folder', ' Export'],
    remove: ['minus', ' Remove from collection'], delete: ['trash', ' Delete'], clear: ['x', '']};
  for (const button of document.querySelectorAll('[data-act]')) setButton(button, ...labels[button.dataset.act]);

  $('btn-grid').onclick = () => setMode('grid');
  $('btn-single').onclick = () => setMode('single');
  $('btn-collections').onclick = () => setMode('collections');
  $('zoom-out').onclick = () => setThumb(state.thumb - 1);
  $('zoom-in').onclick = () => setThumb(state.thumb + 1);
  $('btn-date').onclick = openDate;
  $('btn-rescan').onclick = rescan;
  $('btn-undo').onclick = undoDelete;
  $('btn-cleanup').onclick = cleanupCollections;
  $('btn-panel').onclick = togglePanel;
  $('coll-rename').onclick = renameCollection;
  $('coll-delete').onclick = deleteCollection;
  $('collection-select').onchange = e => { switchCollection(e.target.value || null); e.target.blur(); };
  const acts = {add: () => addToCollection(), new: newCollectionFromSelection, remove: removeFromCollection,
    panorama: createPanorama, export: exportCollection,
    delete: deleteSelected, clear: () => (state.mode === 'collections' ? clearPicked() : clearSelection())};
  for (const button of document.querySelectorAll('[data-act]')) button.onclick = acts[button.dataset.act];
  // Buttons keep focus after a click, and then Space or Enter would press them again instead of reaching the viewer.
  $('toolbar').addEventListener('click', e => e.target.closest('button')?.blur());
}

const act = name => document.querySelector(`[data-act=${name}]`);

function syncToolbar() {
  const mode = state.mode, grid = mode === 'grid', colls = mode === 'collections';
  const n = colls ? state.picked.size : state.selection.size, has = state.items.length > 0;
  $('btn-grid').classList.toggle('active', grid);
  $('btn-single').classList.toggle('active', mode === 'single');
  $('btn-collections').classList.toggle('active', colls);
  $('btn-collections').hidden = !can('collections');
  $('collection-group').hidden = colls || !can('collections');
  $('preview-label').hidden = !state.capabilities || can('edit_metadata');
  $('zoom-group').hidden = !grid;
  $('zoom-label').textContent = SIZE_LABELS[state.thumb];
  $('zoom-out').disabled = state.thumb === 0;
  $('zoom-in').disabled = state.thumb === SIZE_LABELS.length - 1;
  $('btn-date').hidden = colls;
  $('btn-date').disabled = !has;
  $('btn-panel').classList.toggle('active', state.panel);
  $('btn-panel').hidden = colls;
  $('selection-actions').hidden = colls ? n === 0 : !has || (grid && n === 0);
  $('sel-count').textContent = grid || colls ? `${fmtNumber(n)} selected` : '';
  act('add').hidden = act('new').hidden = colls || !can('collections');
  act('remove').hidden = colls || !state.collection || !can('collections');
  act('clear').hidden = !(grid || colls);
  act('panorama').hidden = !grid || !can('panorama');
  act('panorama').disabled = !panoramaEligible();
  act('export').hidden = !colls || !can('export');
  act('export').disabled = !exportEligible();
  $('btn-cleanup').hidden = !colls || !can('collections');
  $('btn-cleanup').disabled = !cleanupEligible();
  act('delete').title = colls ? 'Delete the selected collections (Delete)' : 'Move the selection to Trash (Delete)';
  $('coll-rename').hidden = $('coll-delete').hidden = !state.collection || !can('collections');
  $('btn-undo').hidden = !state.undo;
  if (state.undo) $('btn-undo').title = `Undo: ${state.undo.label} (Ctrl+Z)`;
}

function drawCollections() {
  const select = $('collection-select');
  const byName = [...state.collections].sort((a, b) => a.name.localeCompare(b.name, undefined, {sensitivity: 'base'}));
  select.replaceChildren(el('option', {value: ''}, 'All photos'),
    ...byName.map(c => el('option', {value: c.id}, `${c.name} (${fmtNumber(c.count)})`)));
  select.value = state.collection?.id ?? '';
  syncToolbar();
}

function togglePanel() {
  state.panel = !state.panel;
  save();
  emit('panel');
  syncToolbar();
}

async function openDate() {
  const view = captureView();
  const index = await openNavigator();
  if (index != null && viewCurrent(view)) goTo(index);
}

async function rescan() {
  const button = $('btn-rescan');
  button.disabled = true;
  try {
    await api('/api/rescan', {method: 'POST'});
    const status = await waitReady(text => { $('scan-status').textContent = text; });
    const view = captureView();
    invalidateLibrary();
    await loadList(view.cid, view.key, view);
    await refreshCollections();
    toast(`Scan finished: ${fmtNumber(status.count)} photos and videos`);
  } catch (e) {
    toast(e.message, {error: true});
  } finally {
    $('scan-status').textContent = '';
    button.disabled = false;
  }
}

// ---- status bar ----

function drawPosition() {
  if (state.mode === 'collections') {
    const n = state.collections.length, sel = state.picked.size;
    $('position').textContent = `${fmtNumber(n)} ${n === 1 ? 'collection' : 'collections'}` + (sel ? ` · ${fmtNumber(sel)} selected` : '');
    return;
  }
  const n = state.items.length, sel = state.selection.size;
  $('position').textContent = n ? `${fmtNumber(state.cur + 1)} of ${fmtNumber(n)}` + (sel > 1 ? ` · ${fmtNumber(sel)} selected` : '') : '';
}

let pathTimer = 0, saveTimer = 0;
function drawPath() {
  clearTimeout(pathTimer);
  const item = state.mode === 'collections' ? null : current();
  if (!item) { $('path').textContent = ''; return; }
  pathTimer = setTimeout(async () => {
    try {
      const d = await loadDetail(item.key);
      if (current()?.key === item.key) $('path').textContent = d.path;
    } catch {
      $('path').textContent = '';
    }
  }, 80);
}

// ---- keyboard ----

const GRID_MOVES = {ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down', PageUp: 'pgup', PageDown: 'pgdn',
  Home: 'home', End: 'end'};

function typing(e) {
  const t = e.target;
  return t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement || t instanceof HTMLSelectElement || t.isContentEditable;
}

function onKey(e) {
  if (document.body.classList.contains('starting-library') || modalOpen() || typing(e) || e.altKey) return;
  const key = e.key, ctrl = e.ctrlKey || e.metaKey, grid = state.mode === 'grid';
  if (ctrl && !e.shiftKey && key.toLowerCase() === 'z') { undoDelete(); return handled(e); }
  if (state.mode === 'collections') {
    if (key === 'Delete') { deleteSelected(); return handled(e); }
    if (!ctrl && key.toLowerCase() === 'k') { setMode('grid'); return handled(e); }
    if (collectionsKey(e)) return handled(e);
    return;
  }
  if (ctrl) {
    if (key.toLowerCase() === 'a' && grid) { selectAll(); return handled(e); }
    return;
  }
  const lower = key.length === 1 ? key.toLowerCase() : key;
  if (key === 'Delete') { deleteSelected(); return handled(e); }
  if (lower === 'c') { addToCollection(); return handled(e); }
  if (lower === 'k') { setMode('collections'); return handled(e); }
  if (lower === 'i') { togglePanel(); return handled(e); }
  if (lower === 'j') { openDate(); return handled(e); }
  if (grid) {
    if (GRID_MOVES[key]) { move(GRID_MOVES[key], e.shiftKey); return handled(e); }
    if (key === 'Enter') { setMode('single'); return handled(e); }
    if (key === 'Escape') { clearSelection(); return handled(e); }
    if (key === ' ') { toggleCurrent(); return handled(e); }
    if (key === '+' || key === '=') { setThumb(state.thumb + 1); return handled(e); }
    if (key === '-') { setThumb(state.thumb - 1); return handled(e); }
    return;
  }
  if (key === 'ArrowLeft') step(-1);
  else if (key === 'ArrowRight') step(1);
  else if (key === 'PageUp') step(-10);
  else if (key === 'PageDown') step(10);
  else if (key === 'Home') setCurrent(0);
  else if (key === 'End') setCurrent(state.items.length - 1);
  else if (key === 'Escape' || key === 'Backspace' || lower === 'g') setMode('grid');
  else if (key === ' ') togglePlay();
  else if (lower === 'r') rotateCurrent();
  else if (lower === 't') trimCurrent();
  else if (lower === 'f') {
    if (document.fullscreenElement) document.exitFullscreen(); else $('stage').requestFullscreen?.();
  } else return;
  handled(e);
}

// Handled keys are stopped before they reach a focused video, which would otherwise also seek or toggle playback.
function handled(e) {
  e.preventDefault();
  e.stopPropagation();
}

// ---- boot ----

async function boot() {
  setupToolbar();
  initGrid();
  initSingle();
  initPanel();
  initActions();
  initCollections();
  on('collections', drawCollections);
  for (const event of ['mode', 'list', 'selection', 'thumb', 'panel', 'picked', 'undo', 'capabilities']) on(event, syncToolbar);
  on('list', drawCollections);
  for (const event of ['mode', 'cur', 'list', 'selection', 'picked', 'collections']) on(event, drawPosition);
  on('mode', drawPath);
  on('cur', drawPath);
  on('list', drawPath);
  on('cur', () => {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { state.lastKey = current()?.key ?? state.lastKey; save(); }, 500);
  });
  $('btn-panel').classList.toggle('active', state.panel);
  document.addEventListener('keydown', onKey, true);
  syncToolbar();

  try {
    const status = await waitReady(text => { $('loading-text').textContent = text; });
    if (!status.capabilities) throw new Error('Viewer capabilities are missing; restart the server and reload.');
    state.capabilities = status.capabilities;
    emit('capabilities');
    if (status.missing_roots?.length) toast(`Folders not found: ${status.missing_roots.join(', ')}`, {error: true, ms: 9000});
    await refreshCollections();
    setUndo((await api('/api/undo')).undo);  // deletions made from another window can be undone from this one
    await loadList(null, state.lastKey);
    setMode('grid');
    document.body.classList.remove('starting-library');
    $('loading').hidden = true;
    initImport();
  } catch (e) {
    $('loading-text').textContent = 'Could not start: ' + e.message;
  }
}

boot();
