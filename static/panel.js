import {state, on, emit, current, can} from './state.js';
import {api} from './api.js';
import {el, icon, toast, fmtFull, fmtSize} from './ui.js';
import {loadDetail, setDetail, invalidateAll} from './detail.js';

const DATE_SOURCES = {
  filename: 'file name', filename_utc: 'file name (a UTC time)', filename_date: 'file name (date only)',
  folder: 'folder name', mtime: 'file modified time',
};
const MULTILINE = new Set(['description', 'notes', 'comments']);
// Everything is edited as text. These are stored differently: comma-separated lists, and "lat, lon" as {lat, lon, source}.
const KINDS = {tags: 'list', people: 'list', location: 'latlon'};
const PLACEHOLDERS = {list: 'comma, separated', latlon: 'latitude, longitude (e.g. 49.2827, -123.1207)'};
let panel, shownKey = null, shownVersion = null, detail = null, timer = 0, ticket = 0, allMeta = false, fieldInfo = null;
let editing = false;

export function initPanel() {
  panel = document.getElementById('panel');
  on('cur', () => schedule());
  on('list', () => schedule());
  on('collections', () => schedule(!editing));
  on('rotated', () => schedule(true));
  on('opened', () => { invalidateAll(); schedule(true); });
  on('panel', applyOpen);
  on('capabilities', () => {
    if (can('edit_metadata')) refreshFields();
    schedule(true);
  });
  if (can('edit_metadata')) refreshFields();
  applyOpen();
}

function applyOpen() {
  panel.classList.toggle('closed', !state.panel);
  schedule(true);
}

function schedule(force = false) {
  const item = current();
  if (!force && item?.key === shownKey && item?.ver === shownVersion) return;
  clearTimeout(timer);
  const mine = ++ticket;
  shownKey = shownVersion = detail = null;
  editing = false;
  panel.replaceChildren(el('p', {class: 'hint'}, item ? 'Loading details…' : 'Nothing to show.'));
  if (!state.panel) return;
  timer = setTimeout(() => load(item && {key: item.key, ver: item.ver}, mine), 120);
}

async function load(item, mine) {
  if (!item || mine !== ticket) return;
  try {
    const d = await loadDetail(item.key);
    if (mine !== ticket || current()?.key !== item.key || current()?.ver !== item.ver) return;
    detail = d;
    shownKey = item.key;
    shownVersion = item.ver;
    render();
  } catch (e) {
    if (mine === ticket) panel.replaceChildren(el('p', {class: 'hint'}, 'Could not load the details: ' + e.message));
  }
}

function render() {
  const mine = ++ticket;
  const head = el('div', {class: 'panel-head'}, el('span', {}, 'Details'),
    el('label', {},
      el('input', {type: 'checkbox', checked: allMeta, disabled: editing, onchange: e => {
        if (editing) return;
        allMeta = e.target.checked;
        render();
      }}),
      'All metadata'));
  panel.replaceChildren(head, editing && can('edit_metadata') ? editor(detail, shownKey, mine) : summary(detail));
  panel.scrollTop = 0;
}

// ---- summary ----

const asList = v => Array.isArray(v) ? v.map(String) : typeof v === 'string' && v.trim() ? v.split(',').map(s => s.trim()).filter(Boolean) : [];
const row = (label, ...content) => el('div', {class: 'p-row'}, el('div', {class: 'label'}, label), ...content);
const chips = (list, extra = {}) => el('div', {class: 'chips'}, list.map(t => el('span', {class: 'chip' + (extra.link ? ' link' : ''), ...(extra.attrs?.(t) || {})}, extra.text ? extra.text(t) : t)));
const metadataEntries = d => Object.entries(d.meta || {}).filter(([, value]) => value != null
  && (typeof value !== 'string' || value.trim())
  && (typeof value !== 'object' || Object.keys(value).length));

function embeddedRows(d, technical = false) {
  const e = d.embedded || {}, rows = [];
  const make = e.camera_make || '', model = e.camera_model || '';
  const camera = model.toLowerCase().startsWith(make.toLowerCase()) ? model : [make, model].filter(Boolean).join(' ');
  if (camera) rows.push(row('Camera', camera));
  if (!technical) return rows;
  if (e.lens) rows.push(row('Lens', e.lens));
  if (e.width && e.height) rows.push(row('Dimensions', `${e.width} x ${e.height} pixels`));
  if (e.exposure_time) {
    const reciprocal = Math.round(1 / e.exposure_time);
    const exposure = e.exposure_time < 1 && Math.abs(1 / e.exposure_time - reciprocal) < 0.01
      ? `1/${reciprocal}` : String(e.exposure_time);
    rows.push(row('Exposure', `${exposure} s`));
  }
  if (e.aperture) rows.push(row('Aperture', `f/${e.aperture}`));
  if (e.iso) rows.push(row('ISO', String(e.iso)));
  if (e.focal_length) rows.push(row('Focal length', `${e.focal_length} mm`));
  return rows;
}

function summary(d) {
  const m = d.meta || {};
  const title = typeof m.title === 'string' ? m.title.trim() : '';
  const out = [el('div', {class: 'p-title' + (title ? '' : ' none')}, title || 'No title')];
  const description = m.description ?? d.embedded?.description;
  if (description) out.push(el('p', {class: 'p-desc'}, String(description)));

  const offset = d.date.match(/(?:Z|[+-]\d{2}:\d{2})$/)?.[0];
  out.push(row('Taken', fmtFull(d.date),
    el('div', {class: 'note'}, offset ? `UTC offset: ${offset === 'Z' ? '+00:00 (Z)' : offset}`
      : 'Timezone unknown (local clock only).'),
    d.inferred ? el('div', {class: 'note'}, `Approximate: worked out from the ${DATE_SOURCES[d.date_source] || d.date_source}.`) : null,
    can('change_date') ? el('div', {}, el('button', {onclick: () => emit('change-date', d)}, 'Change date and time')) : null));

  const loc = d.location;
  const place = (typeof m.place === 'string' && m.place.trim()) || d.place;
  if (loc && typeof loc === 'object' && 'lat' in loc && 'lon' in loc) {
    const coords = `${(+loc.lat).toFixed(5)}, ${(+loc.lon).toFixed(5)}`;
    out.push(row('Location',
      el('a', {href: `https://www.openstreetmap.org/?mlat=${loc.lat}&mlon=${loc.lon}#map=13/${loc.lat}/${loc.lon}`,
        target: '_blank', rel: 'noopener', title: coords}, place || coords)));
  } else if (place) {
    out.push(row('Location', place));
  }
  out.push(...embeddedRows(d, allMeta));

  const tags = asList(m.tags), people = asList(m.people);
  if (tags.length) out.push(row('Tags', chips(tags)));
  if (people.length) out.push(row('People', chips(people)));
  if (can('collections') && d.collections?.length) {
    out.push(row('Collections', chips(d.collections, {link: true, text: c => c.name,
      attrs: c => ({title: 'Show this collection', onclick: () => emit('open-collection', c.id)})})));
  }
  out.push(row('File', el('div', {}, d.rel.split(/[\\/]/).pop()), el('div', {class: 'note'}, `${d.root} · ${fmtSize(d.size)}`),
    d.local ? null : el('div', {class: 'note'}, 'Cloud original; opening it or generating an uncached thumbnail may download it.')));
  if (allMeta) {
    const summarized = new Set(['title', 'description', 'tags', 'people', 'place', 'file', 'date_taken']);
    out.push(...Object.entries(m).filter(([name]) => !summarized.has(name)).map(([name, value]) => row(name,
      el('pre', {class: 'metadata-value'}, typeof value === 'string' ? value : JSON.stringify(value, null, 2)))));
  }
  if (can('edit_metadata')) out.push(el('div', {class: 'editor-actions'},
    el('button', {onclick: () => {
      if (!can('edit_metadata')) return;
      editing = true;
      render();
    }}, icon('edit', 14), ' Edit metadata')));
  else if (!allMeta && metadataEntries(d).length) out.push(el('div', {class: 'editor-actions'},
    el('button', {onclick: () => { allMeta = true; render(); }}, icon('info', 14), ' View metadata')));
  return el('div', {}, out);
}

// ---- editor ----

function detectType(v) {
  if (typeof v === 'boolean') return 'bool';
  if (typeof v === 'number') return 'number';
  if (Array.isArray(v) && v.every(x => typeof x === 'string' || typeof x === 'number')) return 'list';
  if (v == null || typeof v === 'string') return 'text';
  return 'json';
}

const toText = (type, v) => type === 'bool' ? String(!!v) : type === 'list' ? (v || []).join(', ')
  : type === 'latlon' ? (v ? `${v.lat}, ${v.lon}` : '')
  : type === 'json' ? JSON.stringify(v ?? null, null, 2) : v == null ? '' : String(v);

function makeRow(name, type, value, {readonly = false} = {}) {
  const initial = toText(type, value);
  let control;
  if (type === 'bool') {
    control = el('input', {type: 'checkbox', checked: !!value, disabled: readonly});
  } else if (type === 'json' || (type === 'text' && (name === 'description' || initial.includes('\n') || initial.length > 70))) {
    control = el('textarea', {disabled: readonly, rows: type === 'json' ? 5 : 3});
    control.value = initial;
  } else {
    control = el('input', {type: type === 'number' ? 'number' : 'text', step: type === 'number' ? 'any' : null, disabled: readonly});
    control.value = initial;
  }
  if (PLACEHOLDERS[type]) control.placeholder = PLACEHOLDERS[type];
  const r = {name, type, control, initial, readonly, removed: false};
  r.text = () => type === 'bool' ? String(control.checked) : control.value;
  r.value = () => {
    const t = r.text();
    if (type === 'bool') return control.checked;
    if (type === 'list') return toList(t);
    if (type === 'latlon') return toLatLon(t, name);
    if (type === 'number') {
      if (t.trim() === '') return null;
      if (!Number.isFinite(Number(t))) throw new Error(`“${name}” must be a number`);
      return Number(t);
    }
    if (type === 'json') {
      try { return JSON.parse(t); } catch { throw new Error(`“${name}” is not valid JSON`); }
    }
    return t;
  };
  const side = readonly ? el('span', {class: 'icon-btn', title: 'Read-only: set by the importer'}, icon('lock', 14))
    : el('button', {class: 'icon-btn', title: 'Remove this field', onclick: () => {
      r.removed = !r.removed;
      r.node.classList.toggle('removed', r.removed);
    }}, icon('x', 14));
  r.node = el('div', {class: 'field'}, el('label', {title: name}, name), control, side);
  return r;
}

const toList = text => text.split(',').map(s => s.trim()).filter(Boolean);

function toLatLon(text, name) {
  const m = text.match(/^\s*(-?\d+(?:\.\d+)?)\s*[,;\s]\s*(-?\d+(?:\.\d+)?)\s*$/);
  const lat = m && +m[1], lon = m && +m[2];
  if (!m || Math.abs(lat) > 90 || Math.abs(lon) > 180) {
    throw new Error(`“${name}” should be latitude, longitude (for example 49.2827, -123.1207)`);
  }
  return {lat, lon, source: 'manual'};
}

// A field being added: both its name and its value are typed in; the value is always text.
function newRow(name, kindOf, onName) {
  const nameInput = el('input', {type: 'text', class: 'name', placeholder: 'Property name', list: 'field-names'});
  nameInput.value = name;
  const control = !name || MULTILINE.has(name) ? el('textarea', {rows: 2}) : el('input', {type: 'text'});
  const r = {nameInput, control, dropped: false};
  r.field = () => nameInput.value.trim();
  r.text = () => control.value;
  const hint = () => { control.placeholder = PLACEHOLDERS[kindOf(r.field())] || 'Value'; };
  hint();
  nameInput.addEventListener('input', () => { hint(); onName(); });
  nameInput.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); control.focus(); } });
  const discard = el('button', {class: 'icon-btn', title: 'Discard this field', onclick: () => {
    r.dropped = true;
    r.node.remove();
    onName();
  }}, icon('x', 14));
  r.node = el('div', {class: 'field new'}, nameInput, control, discard);
  return r;
}

const refreshFields = () => api('/api/fields').then(info => fieldInfo = info).catch(() => fieldInfo || {predefined: [], seen: []});

function editor(d, key, mine) {
  let saving = false, saveButton, cancelButton;
  const meta = d.meta || {}, locked = new Set(d.readonly || []);
  const rows = [], fresh = [];
  const fields = el('div'), added = el('div');
  const lead = ['title', 'description', 'tags', 'place'];
  const names = [...lead.filter(n => n === 'place' || n in meta), ...Object.keys(meta).filter(n => !lead.includes(n))];
  for (const n of [...names.filter(n => !locked.has(n)), ...names.filter(n => locked.has(n))]) {
    const r = makeRow(n, n === 'location' ? KINDS.location : detectType(meta[n]), meta[n], {readonly: locked.has(n)});
    rows.push(r);
    fields.append(r.node);
  }

  let common = [], chosen;
  const kindOf = n => KINDS[n] || 'text';
  const picker = el('select', {title: 'Field to add'});
  const datalist = el('datalist', {id: 'field-names'});
  const refreshPicker = () => {
    const used = new Set([...names, ...fresh.filter(r => !r.dropped).map(r => r.field())]);
    const options = common.filter(n => !used.has(n) && !locked.has(n));
    picker.replaceChildren(...options.map(n => el('option', {value: n}, n)), el('option', {value: ''}, 'Custom…'));
    picker.value = chosen === '' || options.includes(chosen) ? chosen : options[0] ?? '';
  };
  const useFields = info => {
    common = info.predefined.map(f => f.name);
    datalist.replaceChildren(...[...info.predefined, ...info.seen].map(f => el('option', {value: f.name})));
    refreshPicker();
  };
  picker.addEventListener('change', () => { chosen = picker.value; });
  if (fieldInfo) useFields(fieldInfo);
  else { refreshPicker(); refreshFields().then(useFields); }

  const addField = () => {
    const r = newRow(picker.value, kindOf, refreshPicker);
    fresh.push(r);
    added.append(r.node);
    refreshPicker();
    (r.field() ? r.control : r.nameInput).focus();
  };

  const save = async () => {
    if (!editing || !can('edit_metadata') || saving || mine !== ticket || current()?.key !== key) return;
    const set = {}, remove = [];
    try {
      for (const r of rows) {
        if (r.readonly) continue;
        if (r.removed || (r.name === 'place' && r.text() !== r.initial && !r.text().trim())) {
          if (r.name in meta) remove.push(r.name);
        }
        else if (r.text() !== r.initial) set[r.name] = r.value();
      }
      const taken = new Set(names.map(n => n.toLowerCase()));
      for (const r of fresh) {
        const name = r.field(), text = r.text();
        if (r.dropped || (!name && !text.trim())) continue;
        if (!name) throw new Error('Give the new field a property name');
        if (locked.has(name)) throw new Error(`“${name}” is read-only`);
        if (taken.has(name.toLowerCase())) throw new Error(`“${name}” is already on this photo; edit that field instead`);
        taken.add(name.toLowerCase());
        if (!text.trim()) continue;
        const kind = kindOf(name);
        const value = kind === 'list' ? toList(text) : kind === 'latlon' ? toLatLon(text, name) : text;
        if (!Array.isArray(value) || value.length) set[name] = value;
      }
    } catch (e) {
      return toast(e.message, {error: true});
    }
    if (!Object.keys(set).length && !remove.length) {
      editing = false;
      render();
      return toast('Nothing changed');
    }
    saving = true;
    saveButton.disabled = cancelButton.disabled = true;
    try {
      const data = await api(`/api/item/${key}/meta`, {method: 'PUT', body: {set, remove}});
      setDetail(key, data);
      await refreshFields();
      if (mine === ticket && current()?.key === key) {
        detail = data;
        editing = false;
        render();
      }
      toast('Metadata saved');
    } catch (e) {
      toast(e.message, {error: true});
    } finally {
      saving = false;
      saveButton.disabled = cancelButton.disabled = false;
    }
  };

  const root = el('div', {},
    el('p', {class: 'hint'}, 'Changes are saved with this item. The original photo or video is not modified.'),
    ...embeddedRows(d, true),
    fields, added,
    el('div', {class: 'add-field'}, picker, el('button', {onclick: addField}, 'Add'), datalist),
    el('div', {class: 'editor-actions'},
      saveButton = el('button', {class: 'primary', onclick: save}, 'Save'),
      el('button', {onclick: () => emit('change-date', d)}, 'Change date and time'),
      cancelButton = el('button', {onclick: () => {
        if (saving || mine !== ticket) return;
        editing = false;
        render();
      }}, 'Cancel')),
    el('p', {class: 'hint'}, 'Ctrl/Command+Enter saves. Unsaved edits are dropped when you move to another photo.'));
  root.addEventListener('keydown', e => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); save(); }
  });
  return root;
}
