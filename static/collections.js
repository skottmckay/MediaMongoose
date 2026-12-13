import {state, on, emit} from './state.js';
import {el, icon, fmtNumber, MONTHS} from './ui.js';
import {switchCollection, setMode, viewCurrent} from './navigation.js';

let root;

export function initCollections() {
  root = document.getElementById('collections');
  root.addEventListener('click', e => {
    const tile = e.target.closest('.coll-tile');
    if (tile) pick(+tile.dataset.i, e);
    else clearPicked();
  });
  root.addEventListener('dblclick', e => {
    const tile = e.target.closest('.coll-tile');
    if (tile) open(+tile.dataset.i);
  });
  on('mode', () => { if (state.mode === 'collections') enter(); });
  on('collections', () => { if (state.mode === 'collections') draw(); });
  on('picked', paint);
}

function enter() {
  state.picked = new Set();
  const at = state.collection ? state.collections.findIndex(c => c.id === state.collection.id) : -1;
  state.pickCur = state.pickAnchor = Math.max(0, at);
  draw();
  root.focus({preventScroll: true});
  root.querySelector('.coll-tile.cur')?.scrollIntoView({block: 'nearest'});
}

function draw() {
  const list = state.collections;
  state.picked = new Set([...state.picked].filter(id => list.some(c => c.id === id)));
  state.pickCur = Math.max(0, Math.min(state.pickCur, list.length - 1));
  const count = list.length;
  root.replaceChildren(
    el('div', {class: 'coll-head'}, el('h2', {}, 'Collections'),
      el('span', {}, count ? `${fmtNumber(count)} · click to select, double-click to open, Delete to remove selected ones`
        : '')),
    count ? el('div', {class: 'coll-grid'}, list.map(makeTile))
      : el('p', {class: 'coll-none'}, 'No collections yet. Select photos in the grid and press C to make one.'));
  emit('picked');
}

function makeTile(c, i) {
  const art = el('img', {src: `/api/collections/${encodeURIComponent(c.id)}/thumb`, alt: '', draggable: 'false'});
  const count = `${fmtNumber(c.count)} ${c.count === 1 ? 'photo' : 'photos'}`
    + (c.missing ? ` · ${fmtNumber(c.missing)} missing` : '');
  const from = c.first ? ` · ${MONTHS[+c.first.slice(5, 7) - 1]} ${c.first.slice(0, 4)}` : '';  // when its first photo was taken
  const tile = el('div', {class: 'coll-tile', dataset: {i, id: c.id}},
    el('div', {class: 'coll-art'}, art, el('span', {class: 'coll-placeholder'}, icon('layers', 44))),
    el('div', {class: 'coll-info'}, el('strong', {title: c.name}, c.name), el('span', {}, count + from)));
  art.addEventListener('error', () => tile.classList.add('noart'));
  return tile;
}

function paint() {
  if (!root) return;
  for (const tile of root.querySelectorAll('.coll-tile')) {
    tile.classList.toggle('sel', state.picked.has(tile.dataset.id));
    tile.classList.toggle('cur', +tile.dataset.i === state.pickCur);
  }
}

// ---- selection (the same gestures as for photos in the grid) ----

function range(from, to) {
  return state.collections.slice(Math.min(from, to), Math.max(from, to) + 1).map(c => c.id);
}

export function pick(i, {ctrlKey = false, metaKey = false, shiftKey = false} = {}) {
  const c = state.collections[i];
  if (!c) return;
  const additive = ctrlKey || metaKey;
  if (shiftKey) {
    const ids = range(state.pickAnchor, i);
    state.picked = additive ? new Set([...state.picked, ...ids]) : new Set(ids);
  } else if (additive) {
    const next = new Set(state.picked);
    if (!next.delete(c.id)) next.add(c.id);
    state.picked = next;
    state.pickAnchor = i;
  } else {
    state.picked = new Set([c.id]);
    state.pickAnchor = i;
  }
  state.pickCur = i;
  emit('picked');
}

export function clearPicked() {
  if (!state.picked.size) return;
  state.picked = new Set();
  emit('picked');
}

export function pickAll() {
  state.picked = new Set(state.collections.map(c => c.id));
  emit('picked');
}

export async function open(i) {
  const c = state.collections[i];
  if (!c) return;
  const loaded = await switchCollection(c.id);
  if (loaded && viewCurrent(loaded)) setMode('grid');
}

function columns() {
  const tiles = [...root.querySelectorAll('.coll-tile')];
  if (!tiles.length) return 1;
  return Math.max(1, tiles.filter(t => t.offsetTop === tiles[0].offsetTop).length);
}

function move(key, extend) {
  const n = state.collections.length;
  if (!n) return;
  let i = state.pickCur;
  if (key === 'ArrowLeft') i--;
  else if (key === 'ArrowRight') i++;
  else if (key === 'ArrowUp') i -= columns();
  else if (key === 'ArrowDown') i += columns();
  else if (key === 'Home') i = 0;
  else if (key === 'End') i = n - 1;
  i = Math.max(0, Math.min(n - 1, i));
  if (extend) {
    state.picked = new Set(range(state.pickAnchor, i));
  } else {
    state.picked = new Set([state.collections[i].id]);
    state.pickAnchor = i;
  }
  state.pickCur = i;
  emit('picked');
  root.querySelector('.coll-tile.cur')?.scrollIntoView({block: 'nearest'});
}

const MOVES = new Set(['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End']);

/** Handles a key pressed in the collections view; returns whether it did. Delete is left to the caller. */
export function onKey(e) {
  const key = e.key;
  if ((e.ctrlKey || e.metaKey) && key.toLowerCase() === 'a') { pickAll(); return true; }
  if (e.ctrlKey || e.metaKey) return false;
  if (MOVES.has(key)) { move(key, e.shiftKey); return true; }
  if (key === 'Enter') { open(state.pickCur); return true; }
  if (key === ' ') {
    const c = state.collections[state.pickCur];
    if (c) {
      const next = new Set(state.picked);
      if (!next.delete(c.id)) next.add(c.id);
      state.picked = next;
      state.pickAnchor = state.pickCur;
      emit('picked');
    }
    return true;
  }
  if (key === 'Escape') {
    if (state.picked.size) clearPicked(); else setMode('grid');
    return true;
  }
  return false;
}
