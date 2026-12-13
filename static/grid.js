import {state, on, emit, save, thumbUrl} from './state.js';
import {el, icon, fmtDay, fmtNumber} from './ui.js';

export const SIZE_LABELS = ['S', 'M', 'L', 'XL'];
const SIZES = [96, 144, 220, 340];
const GAP = 4, PAD = 12, HEADER_H = 40;

let root, spacer, frame = 0, wheelAt = 0;
let rows = [];      // {kind:'h'|'t', y, h, from, to, header?} - day headers and rows of tiles
let itemRow = [];   // item index -> index in rows
let tileSize = 100;
const rendered = new Map();

export function initGrid() {
  root = document.getElementById('grid');
  spacer = document.getElementById('grid-spacer');
  root.addEventListener('scroll', () => { if (!frame) frame = requestAnimationFrame(render); }, {passive: true});
  new ResizeObserver(() => { if (state.mode === 'grid') layout({keepPlace: true}); }).observe(root);
  root.addEventListener('click', onClick);
  root.addEventListener('dblclick', e => {
    const tile = e.target.closest('.tile');
    if (tile) emit('open', +tile.dataset.i);
  });
  root.addEventListener('wheel', e => {
    if (!(e.ctrlKey || e.metaKey)) return;
    e.preventDefault();
    if (Date.now() - wheelAt > 120) { wheelAt = Date.now(); setThumb(state.thumb + (e.deltaY < 0 ? 1 : -1)); }
  }, {passive: false});
  on('list', () => { if (state.mode === 'grid') layout(); });
  on('selection', paintAll);
  on('cur', paintAll);
}

/** What to keep where it is when the tiles are laid out again at another width (the details panel opening or closing,
 *  the window resizing): the current photo if it is on screen, else whatever is at the top. The scroll position is in
 *  pixels, and with a different number of columns the same pixels are somewhere else in the list. */
function placeOnScreen() {
  if (!rows.length || !root.clientHeight) return null;
  const top = root.scrollTop, bottom = top + root.clientHeight;
  const cur = rows[itemRow[state.cur]];
  if (cur && cur.y + cur.h > top && cur.y < bottom) return {idx: state.cur, header: false, offset: cur.y - top};
  let lo = 0, hi = rows.length - 1;
  while (lo < hi) {  // the first row with something showing; the gap under a tile does not count
    const mid = (lo + hi) >> 1;
    if (rows[mid].y + rows[mid].h - GAP <= top) lo = mid + 1; else hi = mid;
  }
  return {idx: rows[lo].from, header: rows[lo].kind === 'h', offset: rows[lo].y - top};
}

export function layout({keepPlace = false} = {}) {
  const width = root.clientWidth - PAD * 2;
  if (width <= 0) return;
  const place = keepPlace ? placeOnScreen() : null;
  const columns = Math.max(1, Math.floor((width + GAP) / (SIZES[state.thumb] + GAP)));
  tileSize = Math.floor((width - GAP * (columns - 1)) / columns);
  rows = [];
  itemRow = new Array(state.items.length);
  const items = state.items;
  let y = PAD, i = 0;
  while (i < items.length) {
    const day = items[i].day;
    let j = i;
    while (j < items.length && items[j].day === day) j++;
    const header = rows.length;
    rows.push({kind: 'h', y, h: HEADER_H, day, from: i, to: j});
    y += HEADER_H;
    for (let k = i; k < j; k += columns) {
      const to = Math.min(k + columns, j);
      for (let m = k; m < to; m++) itemRow[m] = rows.length;
      rows.push({kind: 't', y, h: tileSize + GAP, from: k, to, header});
      y += tileSize + GAP;
    }
    i = j;
  }
  spacer.style.height = (y + PAD) + 'px';
  for (const node of rendered.values()) node.remove();
  rendered.clear();
  const at = place && itemRow[place.idx] != null ? rows[itemRow[place.idx]] : null;
  if (at) root.scrollTop = Math.max(0, (place.header ? rows[at.header] : at).y - place.offset);
  render();
}

function render() {
  frame = 0;
  const top = root.scrollTop - 500, bottom = root.scrollTop + root.clientHeight + 500;
  let lo = 0, hi = rows.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (rows[mid].y + rows[mid].h < top) lo = mid + 1; else hi = mid;
  }
  const keep = new Set();
  for (let r = lo; r < rows.length && rows[r].y <= bottom; r++) {
    keep.add(r);
    if (!rendered.has(r)) {
      const node = rows[r].kind === 'h' ? makeHeader(rows[r]) : makeRow(rows[r]);
      spacer.append(node);
      rendered.set(r, node);
    }
  }
  for (const [r, node] of rendered) {
    if (keep.has(r)) continue;
    for (const img of node.querySelectorAll('img')) img.removeAttribute('src'); // cancels a thumbnail still loading
    node.remove();
    rendered.delete(r);
  }
}

function makeHeader(row) {
  const count = row.to - row.from;
  return el('div', {class: 'day-header', style: `top:${row.y}px;height:${row.h}px`, dataset: {from: row.from, to: row.to},
    title: 'Click to select this day'},
  el('strong', {}, fmtDay(row.day)), el('span', {}, `${fmtNumber(count)} ${count === 1 ? 'item' : 'items'}`));
}

function makeRow(row) {
  const tiles = [];
  for (let i = row.from; i < row.to; i++) tiles.push(makeTile(i));
  return el('div', {class: 'grid-row', style: `top:${row.y}px;height:${tileSize}px`}, tiles);
}

function makeTile(idx) {
  const item = state.items[idx];
  const size = tileSize * (window.devicePixelRatio || 1) > 256 ? 512 : 256;
  const tile = el('div', {class: 'tile', style: `width:${tileSize}px;height:${tileSize}px`, dataset: {i: idx}});
  const img = el('img', {src: thumbUrl(item, size), alt: '', draggable: 'false'});
  img.addEventListener('load', () => {
    const width = img.naturalWidth, height = img.naturalHeight;
    tile.classList.toggle('panorama', !item.video && Math.max(width, height) >= 2 * Math.min(width, height));
  });
  img.addEventListener('error', () => tile.classList.add(item.flags & 2 ? 'offline' : 'broken'));
  tile.append(img);
  if (item.video) tile.append(el('span', {class: 'badge play'}, icon('play', 14)));
  if (item.flags & 2) tile.append(el('span', {class: 'badge cloud', title: 'Cloud original: thumbnails may download it if no preview is cached'}, icon('cloud', 14)));
  paint(tile);
  return tile;
}

function paint(tile) {
  const idx = +tile.dataset.i, item = state.items[idx];
  tile.classList.toggle('sel', !!item && state.selection.has(item.key));
  tile.classList.toggle('cur', idx === state.cur);
}

function paintAll() {
  for (const node of rendered.values()) for (const tile of node.querySelectorAll('.tile')) paint(tile);
}

// ---- selection ----

const commit = () => { emit('selection'); emit('cur'); };

function selectRange(from, to, additive) {
  const keys = state.items.slice(from, to + 1).map(i => i.key);
  state.selection = additive ? new Set([...state.selection, ...keys]) : new Set(keys);
}

export function select(idx, {ctrlKey = false, metaKey = false, shiftKey = false} = {}) {
  const item = state.items[idx];
  if (!item) return;
  const additive = ctrlKey || metaKey;
  if (shiftKey) {
    selectRange(Math.min(state.anchor, idx), Math.max(state.anchor, idx), additive);
  } else if (additive) {
    const next = new Set(state.selection);
    if (!next.delete(item.key)) next.add(item.key);
    state.selection = next;
    state.anchor = idx;
  } else {
    state.selection = new Set([item.key]);
    state.anchor = idx;
  }
  state.cur = idx;
  commit();
}

export function clearSelection() {
  if (!state.selection.size) return;
  state.selection = new Set();
  emit('selection');
}

export function selectAll() {
  state.selection = new Set(state.items.map(i => i.key));
  emit('selection');
}

export function toggleCurrent() {
  const item = state.items[state.cur];
  if (!item) return;
  const next = new Set(state.selection);
  if (!next.delete(item.key)) next.add(item.key);
  state.selection = next;
  state.anchor = state.cur;
  emit('selection');
}

function onClick(e) {
  const header = e.target.closest('.day-header');
  if (header) {
    const from = +header.dataset.from, to = +header.dataset.to - 1;
    selectRange(from, to, e.ctrlKey || e.metaKey);
    state.anchor = from;
    state.cur = from;
    return commit();
  }
  const tile = e.target.closest('.tile');
  if (tile) select(+tile.dataset.i, e);
  else clearSelection();
}

// ---- movement ----

function vertical(dir, steps = 1) {
  let r = itemRow[state.cur];
  const col = state.cur - rows[r].from;
  for (let s = 0; s < steps; s++) {
    let next = r + dir;
    while (rows[next] && rows[next].kind !== 't') next += dir;
    if (!rows[next]) break;
    r = next;
  }
  return Math.min(rows[r].from + col, rows[r].to - 1);
}

export function move(kind, extend = false) {
  const n = state.items.length;
  if (!n || !itemRow.length) return;
  const page = Math.max(1, Math.floor(root.clientHeight / (tileSize + GAP)) - 1);
  let idx = state.cur;
  if (kind === 'left') idx--;
  else if (kind === 'right') idx++;
  else if (kind === 'up') idx = vertical(-1);
  else if (kind === 'down') idx = vertical(1);
  else if (kind === 'pgup') idx = vertical(-1, page);
  else if (kind === 'pgdn') idx = vertical(1, page);
  else if (kind === 'home') idx = 0;
  else if (kind === 'end') idx = n - 1;
  idx = Math.max(0, Math.min(n - 1, idx));
  if (extend) {
    selectRange(Math.min(state.anchor, idx), Math.max(state.anchor, idx), false);
  } else {
    state.selection = new Set([state.items[idx].key]);
    state.anchor = idx;
  }
  state.cur = idx;
  commit();
  scrollToIndex(idx, 'nearest');
}

export function scrollToIndex(idx, align = 'nearest') {
  const row = rows[itemRow[idx]];
  if (!row) return;
  const view = root.clientHeight;
  if (align === 'start') root.scrollTop = rows[row.header].y - 4;
  else if (align === 'center') root.scrollTop = row.y - (view - row.h) / 2;
  else if (row.y < root.scrollTop + 4) root.scrollTop = row.y - 8;
  else if (row.y + row.h > root.scrollTop + view) root.scrollTop = row.y + row.h - view + 8;
  render();
}

export function setThumb(n) {
  n = Math.max(0, Math.min(SIZES.length - 1, n));
  if (n === state.thumb) return;
  state.thumb = n;
  save();
  emit('thumb');
  if (state.mode !== 'grid') return;
  layout();
  scrollToIndex(state.cur, 'center');
}
