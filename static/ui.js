import {can} from './state.js';

const ICONS = {
  grid: '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/>',
  image: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/>',
  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>',
  panel: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M15 3v18"/>',
  trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6M10 11v6M14 11v6"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  minus: '<path d="M5 12h14"/>',
  calendar: '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
  refresh: '<path d="M23 4v6h-6M1 20v-6h6"/><path d="M3.5 9a9 9 0 0114.8-3.4L23 10M1 14l4.7 4.4A9 9 0 0020.5 15"/>',
  left: '<path d="M15 18l-6-6 6-6"/>',
  right: '<path d="M9 18l6-6-6-6"/>',
  close: '<path d="M18 6L6 18M6 6l12 12"/>',
  folder: '<path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z"/>',
  folderPlus: '<path d="M22 19a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2h5l2 3h9a2 2 0 012 2z"/><path d="M12 11v6M9 14h6"/>',
  cloud: '<path d="M18 10h-1.3A8 8 0 109 20h9a5 5 0 000-10z"/>',
  play: '<polygon points="6 3 20 12 6 21 6 3" fill="currentColor"/>',
  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 018 0v4"/>',
  pin: '<path d="M21 10c0 7-9 13-9 13S3 17 3 10a9 9 0 0118 0z"/><circle cx="12" cy="10" r="3"/>',
  x: '<path d="M18 6L6 18M6 6l12 12"/>',
  rotate: '<path d="M23 4v6h-6"/><path d="M20.5 15a9 9 0 11-2.1-9.4L23 10"/>',
  scissors: '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4L8.12 15.88M14.47 14.48L20 20M8.12 8.12L12 12"/>',
  undo: '<path d="M1 4v6h6"/><path d="M3.5 15a9 9 0 102.1-9.4L1 10"/>',
  layers: '<path d="M12 2L2 7l10 5 10-5-10-5z"/><path d="M2 17l10 5 10-5M2 12l10 5 10-5"/>',
};

export function icon(name, size = 16) {
  const span = document.createElement('span');
  span.className = 'icon';
  span.innerHTML = `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" ` +
    `stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICONS[name]}</svg>`;
  return span;
}

export function el(tag, attrs = {}, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k === 'class') node.className = v;
    else if (k === 'dataset') Object.assign(node.dataset, v);
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else if (v === true) node.setAttribute(k, '');
    else if (v !== false && v != null) node.setAttribute(k, v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) node.append(kid);
  return node;
}

export function setButton(button, iconName, label) {
  const text = label?.trim();
  button.replaceChildren(icon(iconName), ...(text ? [el('span', {class: 'lbl'}, text)] : []));
  if (text && !button.title) button.title = text;
}

// ---- formatting ----

// UTC is only a formatting device: keep the capture clock, without converting its offset.
const parse = iso => {
  const clock = iso.replace(/(?:Z|[+-]\d{2}:\d{2})$/, '');
  return new Date((clock.length === 10 ? clock + 'T00:00:00' : clock) + 'Z');
};
const longDay = new Intl.DateTimeFormat('en-AU', {weekday: 'long', day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC'});
const full = new Intl.DateTimeFormat('en-AU', {dateStyle: 'full', timeStyle: 'medium', timeZone: 'UTC'});
const short = new Intl.DateTimeFormat('en-AU', {day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZone: 'UTC'});
export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export const MONTH_NAMES = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
  'October', 'November', 'December'];
export const fmtDay = iso => longDay.format(parse(iso));
export const fmtFull = iso => full.format(parse(iso));
export const fmtShort = iso => short.format(parse(iso));
export const fmtNumber = n => n.toLocaleString('en-AU');
export function fmtSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 ** 2) return (bytes / 1024).toFixed(0) + ' KB';
  if (bytes < 1024 ** 3) return (bytes / 1024 ** 2).toFixed(1) + ' MB';
  return (bytes / 1024 ** 3).toFixed(2) + ' GB';
}

// ---- toasts and dialogs ----

export function requireCapability(capability) {
  if (can(capability)) return true;
  toast('This operation is unavailable in this viewer.', {error: true});
  return false;
}

export function toast(message, {error = false, ms = 3500, action = null, sticky = false} = {}) {
  const node = el('div', {class: 'toast' + (error ? ' error' : '')}, el('span', {}, message));
  const close = () => node.remove();
  if (action) node.append(el('button', {onclick: () => { close(); action.fn(); }}, action.label));
  document.getElementById('toasts').append(node);
  if (!sticky) setTimeout(close, error ? Math.max(ms, 6000) : ms);
  return {close};
}

let modals = 0;
export const modalOpen = () => modals > 0;

/** Shows a dialog. build(close) returns its body; the promise resolves with the value of the button
 *  pressed (a function value is called first), with `close(value)`, or with null on Escape (or a click outside),
 *  unless canClose() says not now. */
export function modal({title, build, buttons = [], width = 420, canClose = () => true}) {
  return new Promise(resolve => {
    modals++;
    const overlay = el('div', {class: 'modal-overlay'});
    const box = el('div', {class: 'modal', style: `width:${width}px`});
    const close = value => {
      document.removeEventListener('keydown', onKey, true);
      overlay.remove();
      modals--;
      resolve(value);
    };
    const result = b => close(typeof b.value === 'function' ? b.value() : 'value' in b ? b.value : b.label);
    const onKey = e => {
      if (e.key === 'Escape') {
        e.preventDefault(); e.stopPropagation();
        if (canClose()) close(null);
      } else if (e.key === 'Enter' && !(e.target instanceof HTMLTextAreaElement) && !(e.target instanceof HTMLButtonElement)) {
        const primary = buttons.find(b => b.primary);
        if (primary) { e.preventDefault(); e.stopPropagation(); result(primary); }
      }
    };
    box.append(el('h2', {}, title), build(close));
    if (buttons.length) {
      box.append(el('div', {class: 'modal-buttons'},
        buttons.map(b => el('button', {class: b.primary ? 'primary' : b.danger ? 'danger' : '', onclick: () => result(b)}, b.label))));
    }
    overlay.append(box);
    overlay.addEventListener('mousedown', e => { if (e.target === overlay && canClose()) close(null); });
    document.addEventListener('keydown', onKey, true);
    document.getElementById('modal-root').append(overlay);
    (box.querySelector('[autofocus]') || box.querySelector('input') || box.querySelector('button.primary'))?.focus();
    box.querySelector('input[autofocus]')?.select();
  });
}

export async function askText(title, value = '', placeholder = '', okLabel = 'OK') {
  let input;
  const answer = await modal({
    title,
    build: () => (input = el('input', {type: 'text', value, placeholder, autofocus: true})),
    buttons: [{label: 'Cancel', value: null}, {label: okLabel, primary: true, value: () => input.value.trim() || null}],
  });
  return answer;
}

export async function askConfirm(title, message, okLabel = 'Delete') {
  const answer = await modal({
    title,
    build: () => el('p', {}, message),
    buttons: [{label: 'Cancel', value: false}, {label: okLabel, primary: true, value: true}],
  });
  return answer === true;
}
