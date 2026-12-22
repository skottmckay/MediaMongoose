import {state, on, emit, current, parseRows, can} from './state.js';
import {api} from './api.js';
import {toast, fmtNumber, requireCapability} from './ui.js';
import {layout, scrollToIndex} from './grid.js';
import {showCurrent, stop as stopSingle} from './single.js';
import {invalidateAll} from './detail.js';

let listRequest = 0, collectionRequest = 0, pendingList = 0, viewRevision = 0, libraryRevision = 0;
let enteredKey = null;
on('cur', (navigation = true) => { if (navigation) viewRevision++; });
on('mode', (navigation = true) => { if (navigation) viewRevision++; });

export const captureView = () => ({
  revision: viewRevision, cid: state.collection?.id ?? null, key: current()?.key, mode: state.mode,
});
export const viewCurrent = view => view.revision === viewRevision && view.cid === (state.collection?.id ?? null)
  && view.key === current()?.key && view.mode === state.mode;

export function invalidateLibrary() {
  libraryRevision++;
  invalidateAll();
}

export async function refreshCollections() {
  const mine = ++collectionRequest;
  if (!can('collections')) {
    state.collections = [];
    emit('collections');
    return true;
  }
  try {
    let data, revision;
    do {
      revision = libraryRevision;
      data = await api('/api/collections');
      if (mine !== collectionRequest) return false;
    } while (revision !== libraryRevision);
    state.collections = data.collections;
    emit('collections');
    return true;
  } catch (e) {
    if (mine !== collectionRequest) return false;
    throw e;
  }
}

// A scope makes a background refresh conditional on the user still being in the original view.
export async function loadList(cid = state.collection?.id ?? null, keepKey = current()?.key ?? state.lastKey, scope = null) {
  if (cid && !requireCapability('collections')) return false;
  if (scope && (!viewCurrent(scope) || pendingList)) return false;
  const mine = ++listRequest;
  if (!scope) viewRevision++;
  const started = viewRevision;
  pendingList = mine;
  const obsolete = () => mine !== listRequest || started !== viewRevision || (scope && !viewCurrent(scope));
  try {
    let data, revision;
    do {
      revision = libraryRevision;
      data = await api('/api/index' + (cid ? '?collection=' + encodeURIComponent(cid) : ''));
      if (obsolete()) return false;
    } while (revision !== libraryRevision);
    state.roots = data.roots;
    state.collection = data.collection;
    state.items = parseRows(data.items);
    const found = keepKey ? state.items.findIndex(i => i.key === keepKey) : -1;
    state.cur = found >= 0 ? found : 0;
    state.anchor = state.cur;
    state.selection = new Set(state.items[state.cur] ? [state.items[state.cur].key] : []);
    syncViews();
    emit('list');
    emit('selection');
    emit('cur');
    if (state.mode === 'grid') scrollToIndex(state.cur, 'center');
    if (data.collection?.missing) {
      toast(`${fmtNumber(data.collection.missing)} photos in this collection could not be found (moved, deleted or offline)`);
    }
    return captureView();
  } catch (e) {
    if (obsolete()) return false;
    throw e;
  } finally {
    if (pendingList === mine) pendingList = 0;
  }
}

export async function switchCollection(cid) {
  cid = cid || null;
  if (cid === (state.collection?.id ?? null) && !pendingList) return captureView();
  try {
    const loaded = await loadList(cid, current()?.key);
    if (loaded || !pendingList) emit('collections');
    return loaded;
  } catch (e) {
    toast(e.message, {error: true});
    emit('collections');
    return false;
  }
}

/** Shows the grid, the single-photo view or the empty message, whichever applies to the mode and list. */
export function syncViews() {
  const none = !state.items.length, collections = state.mode === 'collections';
  document.getElementById('grid').hidden = state.mode !== 'grid' || none;
  document.getElementById('single').hidden = state.mode !== 'single' || none;
  document.getElementById('collections').hidden = !collections;
  document.body.classList.toggle('mode-collections', collections);
  const empty = document.getElementById('empty');
  empty.hidden = collections || !none;
  empty.textContent = state.collection ? 'This collection is empty. Select photos and press C to add some.'
    : !can('collections') ? 'No photos or videos found in this preview folder.'
    : 'No photos found. Check the library Media folder.';
}

export function setMode(mode) {
  if (mode === 'collections' && !requireCapability('collections')) return;
  if (mode === 'single' && !state.items.length) mode = 'grid';
  const was = state.mode;
  state.mode = mode;
  syncViews();
  if (mode === 'single') {
    enteredKey = current()?.key;
    showCurrent();
  } else if (mode === 'collections') {
    stopSingle();
    if (document.fullscreenElement) document.exitFullscreen();
  } else {
    stopSingle();
    if (document.fullscreenElement) document.exitFullscreen();
    if (was === 'single' && current() && current().key !== enteredKey) {
      state.selection = new Set([current().key]);
      state.anchor = state.cur;
      emit('selection');
    }
    layout();
    scrollToIndex(state.cur, 'center');
    document.getElementById('grid').focus({preventScroll: true});
  }
  emit('mode');
}

export function setCurrent(idx, align = 'nearest') {
  idx = Math.max(0, Math.min(state.items.length - 1, idx));
  const item = state.items[idx];
  if (!item) return;
  state.cur = idx;
  state.anchor = idx;
  state.selection = new Set([item.key]);
  emit('selection');
  emit('cur');
  if (state.mode === 'grid') scrollToIndex(idx, align);
}

export function step(delta) {
  const idx = Math.max(0, Math.min(state.items.length - 1, state.cur + delta));
  if (idx !== state.cur) setCurrent(idx);
}

export const goTo = idx => setCurrent(idx, 'start');

/** Keys the next action applies to: the photo on screen in single mode, else the selection (or, if asked, the current photo). */
export function targetKeys(fallbackToCurrent = false) {
  if (state.mode === 'single') return current() ? [current().key] : [];
  if (state.selection.size) return state.items.filter(i => state.selection.has(i.key)).map(i => i.key);
  return fallbackToCurrent && current() ? [current().key] : [];
}

export function removeFromList(keys) {
  const gone = new Set(keys);
  if (!state.items.some(i => gone.has(i.key))) return;
  const before = state.items.slice(0, state.cur).filter(i => gone.has(i.key)).length;
  state.items = state.items.filter(i => !gone.has(i.key));
  state.cur = Math.max(0, Math.min(state.items.length - 1, state.cur - before));
  state.anchor = state.cur;
  state.selection = new Set(state.items[state.cur] ? [state.items[state.cur].key] : []);
  if (state.collection) state.collection = {...state.collection, count: state.items.length};
  if (!state.items.length && state.mode === 'single') {
    stopSingle();
    state.mode = 'grid';
    emit('mode', false);
  }
  syncViews();
  emit('list');
  emit('selection');
  emit('cur', false); // A local removal must not cancel a pending collection navigation.
  if (state.mode === 'grid') scrollToIndex(state.cur, 'nearest');
}
