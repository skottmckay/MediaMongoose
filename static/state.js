const KEY = 'mediaviewer.settings';
const saved = JSON.parse(localStorage.getItem(KEY) || '{}');

export const state = {
  capabilities: null,  // supplied by the server, never persisted
  roots: [],
  items: [],            // rows for the list on screen: {key, iso, day, video, root, flags, ver}
  collection: null,     // {id, name, count, missing} while a collection is shown, else null
  collections: [],
  mode: 'grid',         // 'grid' | 'single' | 'collections'
  cur: 0,               // index into items of the photo the details panel describes
  selection: new Set(), // item keys
  anchor: 0,            // index where a shift+click range starts
  picked: new Set(),    // collection ids selected in the collections view
  undo: null,           // {label, count} describing the deletion or trim Undo would bring back, or null
  pickCur: 0,           // index into collections of the tile with the keyboard focus there
  pickAnchor: 0,
  thumb: Math.min(3, Math.max(0, saved.thumb ?? 1)),
  panel: saved.panel ?? true,
  lastKey: saved.lastKey || null,
};

export function save() {
  localStorage.setItem(KEY, JSON.stringify({thumb: state.thumb, panel: state.panel, lastKey: state.lastKey}));
}

const handlers = new Map();
export function on(event, fn) {
  if (!handlers.has(event)) handlers.set(event, []);
  handlers.get(event).push(fn);
}
export function emit(event, ...args) {
  for (const fn of handlers.get(event) || []) fn(...args);
}

export const current = () => state.items[state.cur] || null;
export const can = capability => state.capabilities?.[capability] === true;

export function parseRows(rows) {
  return rows.map(([key, iso, video, root, flags, ver]) => ({key, iso, day: iso.slice(0, 10), video: !!video, root, flags, ver}));
}

// The version changes when the file or its rotation does, so a browser never shows a stale copy of a rotated photo.
export const thumbUrl = (item, size) => `/thumb/${item.key}?s=${size}&v=${item.ver}`;
export const mediaUrl = item => `/media/${item.key}?v=${item.ver}`;
