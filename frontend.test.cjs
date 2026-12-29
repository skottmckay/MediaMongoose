// Run with: node --experimental-vm-modules --test frontend.test.cjs
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {setImmediate: nextTurn} = require('node:timers/promises');

const deferred = () => {
  let resolve, reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return {promise, resolve, reject};
};
const row = (key, ver = 1, video = false) => [key, '2026-01-01T12:00:00', video, 0, 0, ver];
const listing = (cid, rows) => ({
  roots: ['Library'], collection: cid ? {id: cid, name: cid, count: rows.length, missing: 0} : null, items: rows,
});
const detail = (key, title = key) => ({
  meta: {title}, readonly: [], date: '2026-01-01T12:00:00', collections: [],
  rel: key + '.jpg', root: 'Library', size: 10, local: true,
});
const capabilities = preview => ({
  edit_metadata: !preview, change_date: !preview, rotate: !preview, trim: !preview,
  panorama: !preview, collections: !preview, export: !preview, delete: true, undo: true, import: !preview,
});

class Element {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attributes = new Map();
    this.listeners = new Map();
    this.dataset = {};
    this.style = {};
    this.className = this.value = '';
    this.hidden = this.checked = this.disabled = false;
    this.clientWidth = this.clientHeight = this.scrollTop = 0;
    this.networkState = this.NETWORK_EMPTY = 0;
    this.currentTime = 3;
    this.duration = 10;
    this.classList = {
      contains: name => this.className.split(/\s+/).includes(name),
      toggle: (name, force) => {
        const names = new Set(this.className.split(/\s+/).filter(Boolean));
        const add = force ?? !names.has(name);
        if (add) names.add(name); else names.delete(name);
        this.className = [...names].join(' ');
        return add;
      },
      add: name => this.classList.toggle(name, true),
      remove: name => this.classList.toggle(name, false),
    };
  }
  append(...children) {
    for (const child of children.flat(Infinity)) {
      if (child instanceof Element) child.parent = this;
      this.children.push(child);
    }
  }
  replaceChildren(...children) {
    for (const child of this.children) if (child instanceof Element) child.parent = null;
    this.children = [];
    this.append(...children);
  }
  remove() {
    if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this);
    this.parent = null;
  }
  setAttribute(name, value) {
    this.attributes.set(name, String(value));
    if (['hidden', 'checked', 'disabled'].includes(name)) this[name] = true;
    if (['id', 'type', 'value', 'title'].includes(name)) this[name] = String(value);
    if (name === 'src' && this.tagName === 'VIDEO') this.networkState = 1;
  }
  getAttribute(name) { return this.attributes.get(name) ?? null; }
  removeAttribute(name) { this.attributes.delete(name); }
  set src(value) { this.setAttribute('src', value); }
  get src() { return this.getAttribute('src') || ''; }
  set textContent(value) { this.replaceChildren(String(value)); }
  get textContent() { return this.children.map(child => child instanceof Element ? child.textContent : String(child)).join(''); }
  addEventListener(name, fn, options = {}) {
    if (!this.listeners.has(name)) this.listeners.set(name, []);
    this.listeners.get(name).push({fn, once: !!options.once});
  }
  removeEventListener(name, fn) {
    this.listeners.set(name, (this.listeners.get(name) || []).filter(entry => entry.fn !== fn));
  }
  fire(name, extra = {}) {
    const event = {target: this, preventDefault() {}, stopPropagation() {}, ...extra};
    return Promise.all((this.listeners.get(name) || []).slice().map(entry => {
      if (entry.once) this.removeEventListener(name, entry.fn);
      return entry.fn(event);
    }));
  }
  matches(selector) {
    const attr = selector.match(/\[([-\w]+)(?:=([-\w]+))?\]/);
    if (attr && (!this.attributes.has(attr[1]) || (attr[2] && this.getAttribute(attr[1]) !== attr[2]))) return false;
    const [tag, ...classes] = selector.replace(/\[[^\]]+\]/g, '').split('.');
    return (!tag || this.tagName === tag.toUpperCase()) && classes.every(name => this.classList.contains(name));
  }
  querySelectorAll(selector) { return descendants(this).slice(1).filter(node => node.matches(selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  focus() {}
  select() {}
  scrollIntoView() {}
  click() { if (!this.disabled) return this.fire('click'); }
  canPlayType() { return ''; }
  pause() { this.paused = true; }
  play() { this.paused = false; return Promise.resolve(); }
  load() { this.networkState = 0; this.fire('emptied'); }
}

const descendants = root => [root, ...root.children.filter(child => child instanceof Element).flatMap(descendants)];
const button = (root, text) => {
  const found = descendants(root).find(node => node.tagName === 'BUTTON' && node.textContent.trim() === text);
  assert.ok(found, `Button not found: ${text}`);
  return found;
};

async function browser({preview = false, boot = false, startup = null} = {}) {
  const routes = new Map(), calls = [], timers = new Map(), images = [], modules = new Map();
  class Input extends Element { constructor() { super('input'); } }
  class Textarea extends Element { constructor() { super('textarea'); } }
  class Select extends Element { constructor() { super('select'); } }
  class Button extends Element { constructor() { super('button'); } }
  const constructors = {input: Input, textarea: Textarea, select: Select, button: Button};
  const body = new Element('body');
  const elements = new Map();
  for (const id of ['grid', 'grid-spacer', 'single', 'collections', 'empty', 'panel', 'stage', 'stage-msg',
    'photo', 'video', 'rotate', 'trim', 'prev', 'next', 'toasts', 'modal-root',
    'toolbar', 'preview-label', 'btn-grid', 'btn-single', 'btn-collections', 'btn-import', 'zoom-out', 'zoom-in',
    'btn-date', 'btn-rescan', 'btn-undo', 'btn-panel', 'coll-rename', 'coll-delete', 'btn-cleanup',
    'collection-select', 'collection-group', 'zoom-group', 'zoom-label', 'selection-actions',
    'sel-count', 'scan-status', 'loading', 'loading-text', 'position', 'path']) {
    const element = new Element(id === 'video' ? 'video' : id === 'photo' ? 'img' : 'div');
    element.setAttribute('id', id);
    elements.set(id, element);
    body.append(element);
  }
  for (const action of ['add', 'new', 'remove', 'panorama', 'export', 'delete', 'clear']) {
    const element = new Element('button');
    element.setAttribute('data-act', action);
    element.dataset.act = action;
    elements.set('act-' + action, element);
    body.append(element);
  }
  let timerId = 0;
  const documentEvents = new Element('document');
  const document = {
    body, fullscreenElement: null,
    createElement: tag => constructors[tag] ? new constructors[tag]() : new Element(tag),
    getElementById: id => descendants(body).find(node => node.id === id),
    querySelectorAll: selector => body.querySelectorAll(selector),
    querySelector: selector => body.querySelector(selector),
    addEventListener: (...args) => documentEvents.addEventListener(...args),
    removeEventListener: (...args) => documentEvents.removeEventListener(...args),
  };
  const storage = new Map();
  const context = vm.createContext({
    document, console, URLSearchParams, window: {devicePixelRatio: 1},
    localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value)},
    ResizeObserver: class { observe() {} },
    Image: class extends Element { constructor() { super('img'); images.push(this); } },
    HTMLInputElement: Input, HTMLSelectElement: Select, HTMLTextAreaElement: Textarea, HTMLButtonElement: Button,
    setTimeout(fn, ms) { const id = ++timerId; timers.set(id, {fn, ms}); return id; },
    clearTimeout(id) { timers.delete(id); },
    requestAnimationFrame(fn) { const id = ++timerId; timers.set(id, {fn, ms: 16}); return id; },
    fetch: async (url, options = {}) => {
      const call = {url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : undefined};
      calls.push(call);
      const handler = routes.get(`${call.method} ${url}`);
      let data;
      if (handler) data = await handler(call);
      else if (url === '/api/status') data = startup || {state: 'ready', capabilities: capabilities(preview)};
      else if (url === '/api/index') data = listing(null, []);
      else if (url === '/api/undo') data = {undo: null};
      else if (url === '/api/import') data = {job: null, token: 'import-token'};
      else if (url === '/api/fields') data = {predefined: [], seen: []};
      else if (url === '/api/collections') data = {collections: []};
      else if (url.startsWith('/api/prepare/')) data = {state: 'ready', codec: 'h264', url: '/prepared'};
      else throw new Error(`Unexpected request: ${call.method} ${url}`);
      return {ok: true, json: async () => data};
    },
  });
  const root = path.join(__dirname, 'static');
  const moduleFor = filename => {
    if (!modules.has(filename)) modules.set(filename,
      new vm.SourceTextModule(fs.readFileSync(filename, 'utf8'), {context, identifier: filename}));
    return modules.get(filename);
  };
  const load = async name => {
    const module = moduleFor(path.join(root, name));
    if (module.status === 'unlinked') await module.link((specifier, parent) => moduleFor(path.resolve(path.dirname(parent.identifier), specifier)));
    if (module.status === 'linked') await module.evaluate();
    return module.namespace;
  };
  const actions = await load('actions.js'), navigation = await load('navigation.js'), stateModule = await load('state.js');
  const single = await load('single.js');
  if (boot) {
    await load('app.js');
    await nextTurn();
  } else {
    stateModule.state.capabilities = capabilities(preview);
    (await load('grid.js')).initGrid();
    single.initSingle();
    actions.initActions();
  }
  return {
    actions, navigation, single, ...stateModule, calls, images, load, elements, body,
    get: id => document.getElementById(id),
    route: (method, url, fn) => routes.set(`${method} ${url}`, fn),
    seed(rows, cid = null) {
      stateModule.state.items = stateModule.parseRows(rows);
      stateModule.state.collection = listing(cid, rows).collection;
      stateModule.state.cur = stateModule.state.anchor = 0;
      stateModule.state.selection = new Set(rows.length ? [rows[0][0]] : []);
    },
    async runTimers(ms) {
      const jobs = [...timers].filter(([, timer]) => timer.ms === ms);
      for (const [id] of jobs) timers.delete(id);
      await Promise.all(jobs.map(([, timer]) => timer.fn()));
      await nextTurn();
    },
    messages: () => elements.get('toasts').textContent,
    modal: () => elements.get('modal-root'),
    key: (key, extra = {}) => documentEvents.fire('keydown', {target: document.body, key, ...extra}),
  };
}

test('Preview boot hides editing and collection controls and shortcuts cannot invoke those workflows', async () => {
  const h = await browser({preview: true, boot: true});
  assert.equal(h.get('loading').hidden, true);
  assert.equal(h.get('preview-label').hidden, false);
  for (const id of ['btn-collections', 'collection-group', 'btn-cleanup']) assert.equal(h.get(id).hidden, true, id);
  assert.equal(h.get('btn-import').hidden, true);
  for (const name of ['add', 'new', 'remove', 'panorama', 'export']) {
    assert.equal(h.elements.get('act-' + name).hidden, true, name);
  }
  h.seed([row('clip', 1, true)]);
  h.emit('list');
  h.navigation.setMode('single');
  assert.equal(h.get('rotate').hidden, true);
  assert.equal(h.get('trim').hidden, true);
  const before = h.calls.length;
  for (const key of ['r', 't', 'c', 'k']) await h.key(key);
  await nextTurn();
  assert.equal(h.state.mode, 'single');
  assert.equal(h.calls.length, before);
  assert.equal(h.modal().children.length, 0);
  assert.match(h.messages(), /unavailable/);
  assert.ok(!h.calls.some(call => call.url.startsWith('/api/collections')));
  assert.ok(!h.calls.some(call => call.url.startsWith('/api/import')));
  await h.key('Escape');
  assert.equal(h.state.mode, 'grid');
});

test('first-run setup cancels without changes and validates once on confirmation', async () => {
  const startup = {state: 'setup', setup_token: 'session-token', config_path: 'D:\\app\\config.json'};
  const h = await browser({boot: true, startup});
  assert.match(h.get('loading-text').textContent, /Set up your media library/);
  assert.equal(h.state.capabilities, null);
  h.get('setup-root').value = 'D:\\New library';
  const checked = {root: 'D:\\New library', revision: 'checked'};
  h.route('POST', '/api/setup/validate', () => checked);
  await button(h.get('loading-text'), 'Cancel').fire('click');
  assert.match(h.get('loading-text').textContent, /No changes were made/);
  assert.equal(h.calls.filter(c => c.method === 'POST').length, 0);
  await button(h.get('loading-text'), 'Resume setup').fire('click');
  assert.equal(h.get('setup-root').value, 'D:\\New library');
  assert.equal(h.get('setup-create'), undefined);
  assert.doesNotMatch(h.get('loading-text').textContent, /Check folder/);
  const saving = deferred();
  h.route('POST', '/api/setup', () => saving.promise);
  const confirm = button(h.get('loading-text'), 'Use this library');
  for (const key of ['Enter', ' ']) {
    let prevented = false;
    await h.key(key, {target: confirm, preventDefault: () => { prevented = true; }});
    assert.equal(prevented, false, `Viewer shortcuts intercepted ${JSON.stringify(key)} on setup`);
  }
  const submit = confirm.fire('click');
  await confirm.fire('click');
  await nextTurn();
  assert.deepEqual(h.calls.filter(c => c.method === 'POST').map(c => c.url),
    ['/api/setup/validate', '/api/setup']);
  assert.equal(h.calls.filter(c => c.url === '/api/setup').length, 1);
  assert.deepEqual(h.calls.find(c => c.url === '/api/setup').body,
    {root: checked.root, revision: 'checked', token: 'session-token'});
  h.route('GET', '/api/status', () => ({state: 'ready', capabilities: capabilities(false)}));
  saving.resolve({started: true});
  await submit;
  await nextTurn();
  assert.equal(h.get('loading').hidden, true);
  assert.equal(h.state.capabilities.edit_metadata, true);
});

test('setup rejects an invalid folder without confirming it and validates a corrected path', async () => {
  const h = await browser({boot: true, startup: {state: 'setup', setup_token: 'token'}});
  h.get('setup-root').value = 'D:\\Mixed';
  await h.get('setup-root').fire('input');
  h.route('POST', '/api/setup/validate', () => { throw new Error('Choose an empty library and import this folder.'); });
  await button(h.get('loading-text'), 'Use this library').fire('click');
  assert.match(h.get('setup-error').textContent, /import this folder/);
  assert.equal(h.get('setup-root').disabled, false);
  assert.equal(h.calls.filter(c => c.url === '/api/setup').length, 0);
  h.get('setup-root').value = 'D:\\Other';
  await h.get('setup-root').fire('input');
  h.route('POST', '/api/setup/validate', () => ({root: 'D:\\Other', revision: 'r'}));
  h.route('POST', '/api/setup', () => ({started: true}));
  h.route('GET', '/api/status', () => ({state: 'ready', capabilities: capabilities(false)}));
  await button(h.get('loading-text'), 'Use this library').fire('click');
  assert.equal(h.calls.filter(c => c.url === '/api/setup/validate').at(-1).body.root, 'D:\\Other');
  assert.equal(h.calls.find(c => c.url === '/api/setup').body.root, 'D:\\Other');
});

test('existing configuration problems show recovery instead of first-run reset', async () => {
  const h = await browser({boot: true, startup: {
    state: 'library_unavailable', error: 'Reconnect the drive.', config_path: 'D:\\app\\config.json', setup_token: 'token',
  }});
  assert.match(h.get('loading-text').textContent, /Library unavailable/);
  assert.match(h.get('loading-text').textContent, /Reconnect the drive/);
  assert.equal(h.get('setup-root'), undefined);
  h.route('POST', '/api/setup/retry', () => ({started: true}));
  h.route('GET', '/api/status', () => ({state: 'ready', capabilities: capabilities(false)}));
  await button(h.get('loading-text'), 'Retry').fire('click');
  await nextTurn();
  assert.equal(h.get('loading').hidden, true);
  assert.equal(h.calls.filter(c => c.url === '/api/setup').length, 0);
});

test('Preview action guards block edits, export and collection mutations even with stale selections', async () => {
  const h = await browser({preview: true});
  h.seed([row('A'), row('B')], 'trip');
  h.state.collections = [{id: 'trip', name: 'Trip', count: 2}];
  h.state.picked = new Set(['trip']);
  h.state.selection = new Set(['A', 'B']);
  await h.actions.changeDate({key: 'A'});
  await h.actions.createPanorama();
  await h.actions.createCollection(['A'], 'Trip');
  await h.actions.addToCollection(['A']);
  await h.actions.newCollectionFromSelection();
  await h.actions.removeFromCollection();
  await h.actions.renameCollection();
  await h.actions.deleteCollection();
  await h.actions.switchCollection('other');
  h.state.mode = 'single';
  await h.actions.rotateCurrent();
  await h.actions.trimCurrent();
  h.state.mode = 'collections';
  assert.equal(h.actions.cleanupEligible(), false);
  assert.equal(h.actions.exportEligible(), false);
  await h.actions.cleanupCollections();
  await h.actions.exportCollection();
  await h.actions.deleteSelected();
  assert.deepEqual(h.calls, []);
  assert.equal(h.modal().children.length, 0);
  assert.match(h.messages(), /unavailable/);
});

test('Standard boot retains editing and collection controls', async () => {
  const h = await browser({boot: true});
  assert.equal(h.get('loading').hidden, true);
  assert.equal(h.get('preview-label').hidden, true);
  assert.equal(h.get('btn-collections').hidden, false);
  assert.equal(h.get('collection-group').hidden, false);
  h.seed([row('clip', 1, true)]);
  h.emit('list');
  h.navigation.setMode('single');
  assert.equal(h.get('rotate').hidden, false);
  assert.equal(h.get('trim').hidden, false);
  assert.ok(h.calls.some(call => call.url === '/api/collections'));
});

test('Preview metadata inspection is text only, including structured values and missing sidecars', async () => {
  const h = await browser({preview: true});
  h.seed([row('A'), row('B')]);
  h.route('GET', '/api/item/A', () => ({
    ...detail('A'), location: {lat: -27.47, lon: 153.02}, meta: {
      title: 'A', description: 'Caption', tags: ['Holiday'], people: ['Alice'], place: 'Our beach',
      custom: '<b>literal text</b>', import_info: [{original_filename: 'old.jpg'}],
    },
  }));
  h.route('GET', '/api/item/B', () => ({...detail('B'), meta: null}));
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  assert.ok(!h.get('panel').textContent.includes('Change date and time'));
  const defaultRows = h.get('panel').querySelectorAll('.p-row').map(node => node.textContent);
  await button(h.get('panel'), 'View metadata').fire('click');
  for (const text of defaultRows) {
    assert.ok(h.get('panel').querySelectorAll('.p-row').some(node => node.textContent === text), text);
  }
  assert.match(h.get('panel').textContent, /Caption/);
  assert.match(h.get('panel').textContent, /Taken/);
  assert.match(h.get('panel').textContent, /FileA\.jpg/);
  assert.doesNotMatch(h.get('panel').textContent, /sidecar|\.json/i);
  assert.match(h.get('panel').textContent, /<b>literal text<\/b>/);
  assert.match(h.get('panel').textContent, /old\.jpg/);
  assert.equal(h.get('panel').querySelectorAll('textarea').length, 0);
  assert.equal(h.get('panel').querySelectorAll('input').length, 1); // only the All metadata checkbox
  assert.equal(h.get('panel').querySelectorAll('button').length, 0);
  h.navigation.setCurrent(1);
  await h.runTimers(120);
  assert.match(h.get('panel').textContent, /All metadata/);
  assert.doesNotMatch(h.get('panel').textContent, /View metadata|No saved metadata/);
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  assert.equal(h.get('panel').querySelectorAll('textarea').length, 0);
  assert.equal(h.get('panel').querySelectorAll('button').length, 0);
  assert.deepEqual(h.calls.map(call => call.url), ['/api/item/A', '/api/item/B']);
});

for (const preview of [true, false]) test(`${preview ? 'Preview' : 'Standard'} keeps Camera visible and shows technical photo details only in All metadata`, async () => {
  const h = await browser({preview});
  h.seed([row('A'), row('B')]);
  const embedded = {
    description: 'Embedded description', camera_make: 'Example', camera_model: 'Example Camera',
    lens: 'Example Lens', width: 20, height: 40, aperture: 2.8, exposure_time: 0.008, iso: 200, focal_length: 50,
  };
  h.route('GET', '/api/item/A', () => ({...detail('A'), meta: null, embedded}));
  h.route('GET', '/api/item/B', () => ({...detail('B'), meta: {description: 'Saved description'}, embedded}));
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  const text = h.get('panel').textContent;
  const technical = ['Example Lens', '20 x 40 pixels', 'f/2.8', '1/125 s', 'ISO200', '50 mm'];
  for (const value of ['Embedded description', 'Example Camera']) assert.ok(text.includes(value), value);
  for (const value of technical) assert.ok(!text.includes(value), value);
  assert.ok(!text.includes('Example Example Camera'));
  assert.match(text, /All metadata/);
  assert.doesNotMatch(text, /sidecar|\.json/i);
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  assert.equal(h.get('panel').querySelectorAll('textarea').length, 0);
  const toggle = h.get('panel').querySelector('input[type=checkbox]');
  toggle.checked = true;
  await toggle.fire('change');
  for (const value of ['Example Camera', ...technical]) {
    assert.ok(h.get('panel').textContent.includes(value), value);
  }
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  assert.equal(h.get('panel').querySelectorAll('textarea').length, 0);
  assert.equal(h.get('panel').querySelectorAll('select').length, 0);
  assert.match(h.get('panel').textContent, /Taken/);
  assert.match(h.get('panel').textContent, /FileA\.jpg/);
  if (preview) assert.equal(h.get('panel').querySelectorAll('button').length, 0);
  else button(h.get('panel'), 'Edit metadata');
  const reset = h.get('panel').querySelector('input[type=checkbox]');
  reset.checked = false;
  await reset.fire('change');
  for (const value of technical) assert.ok(!h.get('panel').textContent.includes(value), value);
  h.navigation.setCurrent(1);
  await h.runTimers(120);
  assert.match(h.get('panel').textContent, /Saved description/);
  assert.doesNotMatch(h.get('panel').textContent, /Embedded description/);
  assert.deepEqual(h.calls.filter(call => call.url.startsWith('/api/item/')).map(call => call.url),
    ['/api/item/A', '/api/item/B']);
  assert.ok(h.calls.every(call => call.method === 'GET'));
});

for (const expanded of [false, true]) test(`metadata Save and Cancel return to read-only while All metadata stays ${expanded ? 'checked' : 'unchecked'}`, async () => {
  const h = await browser();
  h.seed([row('A')]);
  const original = {...detail('A', 'Original title'), meta: {
    title: 'Original title', description: 'Caption', custom: {keep: true},
  }, embedded: {camera_model: 'Phone', width: 40, height: 20}};
  h.route('GET', '/api/item/A', () => original);
  h.route('PUT', '/api/item/A/meta', () => ({...original, meta: {...original.meta, title: 'Saved title'}}));
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  if (expanded) {
    const toggle = h.get('panel').querySelector('input[type=checkbox]');
    toggle.checked = true;
    await toggle.fire('change');
  }
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  assert.equal(h.get('panel').querySelector('input[type=checkbox]').disabled, true);
  h.get('panel').querySelectorAll('input').find(node => node.value === 'Original title').value = 'Discarded draft';
  const discardedSave = button(h.get('panel'), 'Save');
  await button(h.get('panel'), 'Cancel').fire('click');
  await discardedSave.fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  assert.match(h.get('panel').textContent, /Original title/);
  assert.doesNotMatch(h.get('panel').textContent, /Discarded draft/);
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  assert.equal(h.get('panel').querySelector('input[type=checkbox]').checked, expanded);
  assert.equal(h.get('panel').querySelector('input[type=checkbox]').disabled, false);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  h.get('panel').querySelectorAll('input').find(node => node.value === 'Original title').value = 'Saved title';
  await button(h.get('panel'), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 1);
  assert.match(h.get('panel').textContent, /Saved title/);
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  assert.equal(h.get('panel').querySelectorAll('textarea').length, 0);
  assert.equal(h.get('panel').querySelector('input[type=checkbox]').checked, expanded);
  assert.equal(h.get('panel').textContent.includes('Dimensions'), expanded);
  button(h.get('panel'), 'Edit metadata');
});

test('failed metadata save keeps the draft editable and unchanged Save exits without a write', async () => {
  const h = await browser();
  h.seed([row('A')]);
  h.route('GET', '/api/item/A', () => detail('A', 'Original'));
  h.route('PUT', '/api/item/A/meta', () => { throw new Error('Metadata could not be saved'); });
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  await button(h.get('panel'), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  h.get('panel').querySelectorAll('input').find(node => node.value === 'Original').value = 'Draft';
  await button(h.get('panel'), 'Save').fire('click');
  assert.match(h.messages(), /Metadata could not be saved/);
  assert.equal(button(h.get('panel'), 'Save').disabled, false);
  assert.equal(button(h.get('panel'), 'Cancel').disabled, false);
  assert.ok(h.get('panel').querySelectorAll('input').some(node => node.value === 'Draft'));
  await button(h.get('panel'), 'Cancel').fire('click');
  assert.match(h.get('panel').textContent, /Original/);
});

test('Preview delete and Undo refresh the grid without requesting collections', async () => {
  const h = await browser({preview: true});
  h.seed([row('A')]);
  h.route('POST', '/api/delete', () => ({deleted: ['A'], errors: [], undo: {label: 'Deleted A', count: 1}}));
  h.route('POST', '/api/undo', () => ({
    restored: {photos: ['A'], collections: []}, errors: [], undo: null, label: 'Deleted A',
  }));
  h.route('GET', '/api/index', () => listing(null, [row('A')]));
  await h.actions.deleteSelected();
  assert.equal(h.state.items.length, 0);
  assert.equal(h.state.undo.count, 1);
  await h.actions.undoDelete();
  assert.equal(h.state.items[0].key, 'A');
  assert.equal(h.state.undo, null);
  assert.deepEqual(h.calls.map(call => call.url), ['/api/delete', '/api/undo', '/api/index']);
});

const importJob = (state, extra = {}) => ({
  id: 'a'.repeat(32), state, source: 'D:\\Camera', destination: 'D:\\Library\\Media',
  phase: 'Import progress', done: 0, total: 2, committed: 0,
  preflight: {supported: 2, unsupported: 1, cloud_only: 1, bytes: 2048, available_bytes: 4096},
  counts: {imported: 0, merged: 0, already_imported: 0, skipped: 0, needs_review: 0, failed: 0},
  issues: [], issues_total: 0, duplicate_count: 1000, date_changes: 20,
  first_duplicate: {existing: {file: 'existing.jpg', title: 'Existing'},
    incoming: {file: 'incoming.jpg', title: 'Incoming'}}, ...extra,
});

test('Standard empty grid offers Import and one batch preference/date choice after copy preflight', async () => {
  const h = await browser({boot: true});
  assert.equal(h.get('btn-import').hidden, false);
  const imports = await h.load('imports.js');
  const closed = imports.openImport();
  await nextTurn();
  h.get('import-source').value = 'D:\\Camera';
  h.route('POST', '/api/import', () => importJob('scanning'));
  await button(h.modal(), 'Scan source').fire('click');
  assert.equal(h.calls.filter(c => c.method === 'POST' && c.url === '/api/import').length, 1);
  h.route('GET', '/api/import/' + 'a'.repeat(32), () => importJob('preflight'));
  await h.runTimers(500);
  assert.match(h.modal().textContent, /2 supported/);
  assert.match(h.modal().textContent, /1 cloud-only/);
  assert.match(h.modal().textContent, /Originals remain unchanged/);
  h.route('POST', '/api/import/' + 'a'.repeat(32) + '/continue', () => importJob('awaiting_preference'));
  await button(h.modal(), 'Copy to library').fire('click');
  const firstContinue = h.calls.find(c => c.url.endsWith('/continue'));
  assert.deepEqual(firstContinue.body, {allow_download: false, token: 'import-token'});
  assert.match(h.modal().textContent, /every duplicate/);
  assert.match(h.modal().textContent, /Missing values are always preserved/);
  assert.match(h.modal().textContent, /20 possible capture-date/);
  h.get('import-preference').value = 'incoming';
  const dates = h.modal().querySelectorAll('input').at(-1);
  dates.checked = true;
  h.route('GET', '/api/import/' + 'a'.repeat(32), () => importJob('awaiting_preference'));
  await h.runTimers(500);
  assert.equal(h.get('import-preference').value, 'incoming');
  assert.equal(dates.checked, true);
  h.route('GET', '/api/index', () => listing(null, []));
  h.route('POST', '/api/import/' + 'a'.repeat(32) + '/continue', () =>
    importJob('completed', {committed: 2, counts: {imported: 1, merged: 1}}));
  await button(h.modal(), 'Continue import').fire('click');
  const writes = h.calls.filter(c => c.url.endsWith('/continue'));
  assert.equal(writes.length, 2); // copy approval plus one preference for all duplicates
  assert.deepEqual(writes[1].body, {
    token: 'import-token', allow_download: false, prefer: 'incoming', update_dates: true,
  });
  assert.match(h.modal().textContent, /1 imported/);
  assert.match(h.modal().textContent, /1 merged/);
  await button(h.modal(), 'Close').fire('click');
  await closed;
});

test('Import offers the Apple Photos library and exports it before the usual copy confirmation', async () => {
  const library = '/Users/me/Pictures/Photos Library.photoslibrary';
  const h = await browser({boot: true});
  h.route('GET', '/api/import', () => ({job: null, token: 'import-token',
    photos: {library, osxphotos: true, install: 'Install osxphotos.'}}));
  const imports = await h.load('imports.js');
  assert.equal(imports.isPhotosLibrary(library + '/'), true);
  assert.equal(imports.isPhotosLibrary('/Users/me/Old/iPhoto Library.photolibrary/Masters'), true);
  assert.equal(imports.isPhotosLibrary('/Users/me/Pictures/Exports'), false);
  const closed = imports.openImport();
  await nextTurn();
  await button(h.modal(), 'Use Apple Photos library').fire('click');
  assert.equal(h.get('import-source').value, library);
  assert.match(h.modal().textContent, /Full Disk Access/);
  const origin = {kind: 'apple_photos', library};
  h.route('POST', '/api/import', () => importJob('exporting', {origin, source: '/app/imports/x/photos-export/media'}));
  await button(h.modal(), 'Export from Photos').fire('click');
  assert.equal(h.calls.find(c => c.method === 'POST' && c.url === '/api/import').body.source, library);
  assert.match(h.modal().textContent, /Exporting from Apple Photos/);
  assert.match(h.modal().textContent, /Source: Apple Photos library \/Users\/me\/Pictures/);
  h.route('GET', '/api/import/' + 'a'.repeat(32), () => importJob('preflight', {origin}));
  await h.runTimers(500);
  assert.doesNotMatch(h.modal().textContent, /Allow downloading cloud-only/);
  h.route('POST', '/api/import/' + 'a'.repeat(32) + '/continue', () => importJob('importing', {origin}));
  await button(h.modal(), 'Copy to library').fire('click');
  assert.deepEqual(h.calls.find(c => c.url.endsWith('/continue')).body, {allow_download: false, token: 'import-token'});
  await button(h.modal(), 'Close').fire('click');
  await closed;
});

test('Import reconnect reads status instead of repeating a lost start request and closing only stops polling', async () => {
  const h = await browser();
  h.seed([row('A')]);
  const imports = await h.load('imports.js');
  await imports.initImport();
  const closed = imports.openImport();
  await nextTurn();
  h.get('import-source').value = 'D:\\Camera';
  h.route('POST', '/api/import', () => { throw new Error('Connection lost after starting import'); });
  await button(h.modal(), 'Scan source').fire('click');
  assert.match(h.modal().textContent, /Connection lost/);
  h.route('GET', '/api/import', () => ({job: importJob('planning'), token: 'new-token'}));
  await button(h.modal(), 'Retry').fire('click');
  assert.match(h.modal().textContent, /Checking for duplicates|Import progress/);
  assert.equal(h.calls.filter(c => c.method === 'POST' && c.url === '/api/import').length, 1);
  await button(h.modal(), 'Close').fire('click');
  await closed;
  const count = h.calls.length;
  await h.runTimers(500);
  assert.equal(h.calls.length, count);
  const reopened = imports.openImport();
  await nextTurn();
  assert.match(h.modal().textContent, /Import progress/);
  h.route('POST', '/api/import/' + 'a'.repeat(32) + '/cancel', () => importJob('cancelled'));
  await button(h.modal(), 'Cancel import').fire('click');
  assert.deepEqual(h.calls.find(c => c.url.endsWith('/cancel')).body, {token: 'new-token'});
  await button(h.modal(), 'Close').fire('click');
  await reopened;
});

test('Import offers explicit recovery and late completion cannot override later navigation', async () => {
  const h = await browser();
  h.seed([row('A'), row('B')]);
  h.route('GET', '/api/import', () => ({job: importJob('interrupted'), token: 'import-token'}));
  const imports = await h.load('imports.js');
  await imports.initImport();
  const closed = imports.openImport();
  await nextTurn();
  assert.match(h.modal().textContent, /recover safely/);
  assert.ok(!h.modal().textContent.includes('Cancel import'));
  const summaries = deferred();
  h.route('GET', '/api/collections', () => summaries.promise);
  const completed = importJob('completed', {committed: 1, counts: {imported: 1}});
  h.route('POST', '/api/import/' + 'a'.repeat(32) + '/resume', () => completed);
  const resuming = button(h.modal(), 'Resume import').fire('click');
  await nextTurn();
  h.navigation.setCurrent(1);
  h.navigation.setMode('single');
  summaries.resolve({collections: []});
  await resuming;
  assert.equal(h.state.items[h.state.cur].key, 'B');
  assert.equal(h.state.mode, 'single');
  assert.ok(!h.calls.some(c => c.url === '/api/index'));
  await button(h.modal(), 'Close').fire('click');
  await closed;
  h.navigation.setMode('grid');
  h.route('GET', '/api/import', () => ({job: completed, token: 'import-token'}));
  h.route('GET', '/api/index', () => listing(null, [row('A'), row('B'), row('C')]));
  const reopened = imports.openImport();
  await nextTurn();
  assert.deepEqual(Array.from(h.state.items, item => item.key), ['A', 'B', 'C']);
  assert.equal(h.state.items[h.state.cur].key, 'B');
  assert.equal(h.state.mode, 'grid');
  await button(h.modal(), 'Close').fire('click');
  await reopened;
});

test('cancelling an uncommitted import and refreshing collections keep a metadata draft', async () => {
  const h = await browser({boot: true});
  h.seed([row('A')]);
  h.route('GET', '/api/item/A', () => detail('A', 'Original title'));
  h.emit('list');
  await h.runTimers(120);
  const panel = h.get('panel');
  await button(panel, 'Edit metadata').fire('click');
  const title = () => panel.querySelectorAll('input').find(input => /title/i.test(input.value));
  title().value = 'Unsaved title';
  h.route('GET', '/api/import', () => ({job: importJob('preflight'), token: 'import-token'}));
  h.route('POST', '/api/import/' + 'a'.repeat(32) + '/cancel', () => importJob('cancelled'));
  const closed = (await h.load('imports.js')).openImport();
  await nextTurn();
  const before = h.calls.length;
  await button(h.modal(), 'Cancel import').fire('click');
  await button(h.modal(), 'Close').fire('click');
  await closed;
  assert.equal(h.calls.slice(before).some(call => ['/api/index', '/api/collections'].includes(call.url)), false);
  await h.navigation.refreshCollections();
  await h.runTimers(120);
  assert.equal(title().value, 'Unsaved title');
  assert.equal(button(panel, 'Save').disabled, false);
});

test('date editor uses the original wall clock and follows the renamed item after saving', async () => {
  const h = await browser();
  h.seed([row('A')]);
  h.route('GET', '/api/item/A/date', () => ({
    date: '2020-12-10T02:09:44', original: '2020-12-10T12:09:44',
    rel: '2020\\12\\20201210-020944.photo.jpg', organized: true, prefixed: true,
  }));
  h.route('GET', '/api/item/A/date?date=2020-12-10T12%3A09%3A44', () => ({
    rel: '2020\\12\\20201210-120944.photo.jpg',
  }));
  h.route('PUT', '/api/item/A/date', () => ({key: 'B', changed: true, undo: {label: 'Changed date', count: 1}}));
  h.route('GET', '/api/index', () => listing(null, [row('B')]));
  const changing = h.actions.changeDate({key: 'A'});
  await nextTurn();
  await button(h.modal(), 'Use original time').fire('click');
  await nextTurn();
  assert.equal(h.modal().querySelector('input').value, '2020-12-10T12:09:44');
  assert.match(h.modal().textContent, /20201210-120944/);
  await button(h.modal(), 'Save').fire('click');
  await changing;
  assert.deepEqual(h.calls.find(call => call.method === 'PUT').body, {date_taken: '2020-12-10T12:09:44'});
  assert.equal(h.current().key, 'B');
  assert.equal(h.state.undo.count, 1);
});

test('capture formatting keeps local dates across browser timezones and DST gaps', async () => {
  const previous = process.env.TZ;
  try {
    for (const zone of ['UTC', 'America/New_York', 'Australia/Sydney', 'Asia/Tokyo']) {
      process.env.TZ = zone;
      const h = await browser(), ui = await h.load('ui.js');
      assert.match(ui.fmtFull('2017-01-15T09:28:36+09:00'), /9:28:36 am/);
      assert.match(ui.fmtDay('2017-01-15T00:28:36+09:00'), /15 January 2017/);
      assert.match(ui.fmtFull('2020-03-08T02:30:00'), /2:30:00 am/);
    }
  } finally {
    if (previous === undefined) delete process.env.TZ; else process.env.TZ = previous;
  }
});

test('date editor original preset splits and saves the explicit capture offset without conversion', async () => {
  const h = await browser();
  h.seed([row('A')]);
  h.route('GET', '/api/item/A/date', () => ({
    date: '2017-01-15T00:28:36Z', original: '2017-01-15T09:28:36+09:00',
    rel: 'photo.jpg', organized: false, prefixed: false,
  }));
  h.route('GET', '/api/item/A/date?date=2017-01-15T09%3A28%3A36%2B09%3A00', () => ({rel: 'photo.jpg'}));
  h.route('PUT', '/api/item/A/date', () => ({key: 'A', changed: true, undo: {label: 'Date changed', count: 1}}));
  h.route('GET', '/api/index', () => listing(null, [row('A')]));
  const changing = h.actions.changeDate({key: 'A'});
  await nextTurn();
  await button(h.modal(), 'Use original time').fire('click');
  await nextTurn();
  assert.equal(h.modal().querySelector('input[type=datetime-local]').value, '2017-01-15T09:28:36');
  assert.equal(h.modal().querySelector('input[type=text]').value, '+09:00');
  await button(h.modal(), 'Save').fire('click');
  await changing;
  assert.equal(h.calls.find(call => call.method === 'PUT').body.date_taken, '2017-01-15T09:28:36+09:00');
});

test('date editor is available beside Taken in the Details panel', async () => {
  const h = await browser();
  h.seed([row('A')]);
  h.route('GET', '/api/item/A', () => ({...detail('A'), key: 'A'}));
  h.route('GET', '/api/item/A/date', () => ({
    date: '2020-12-10T02:09:44', original: null, rel: 'photo.jpg', organized: false, prefixed: false,
  }));
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  await button(h.get('panel'), 'Change date and time').fire('click');
  await nextTurn();
  assert.equal(h.modal().querySelector('input').type, 'datetime-local');
  await button(h.modal(), 'Cancel').fire('click');
  await nextTurn();
});

test('date editor keeps failed saves open and prevents duplicate submissions', async () => {
  const h = await browser(), save = deferred();
  h.seed([row('A')]);
  h.route('GET', '/api/item/A/date', () => ({
    date: '2020-12-10T02:09:44', original: null, rel: 'holiday\\photo.jpg', organized: false, prefixed: false,
  }));
  h.route('PUT', '/api/item/A/date', () => save.promise);
  const changing = h.actions.changeDate({key: 'A'});
  await nextTurn();
  assert.equal(button(h.modal(), 'Use original time').disabled, true);
  assert.match(h.modal().textContent, /folder will not be changed/);
  assert.match(h.modal().textContent, /No timestamp prefix will be added/);
  const saving = button(h.modal(), 'Save').fire('click');
  await button(h.modal(), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 1);
  save.reject(new Error('Destination already exists'));
  await saving;
  assert.match(h.modal().textContent, /Destination already exists/);
  assert.equal(button(h.modal(), 'Save').disabled, false);
  await button(h.modal(), 'Cancel').fire('click');
  await changing;
});

test('date editor refuses a stale item after navigation', async () => {
  const h = await browser();
  h.seed([row('A'), row('B')]);
  h.route('GET', '/api/item/A/date', () => ({
    date: '2020-12-10T02:09:44', original: null, rel: 'photo.jpg', organized: false, prefixed: false,
  }));
  const changing = h.actions.changeDate({key: 'A'});
  await nextTurn();
  h.navigation.setCurrent(1);
  await button(h.modal(), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  assert.match(h.modal().textContent, /current photo changed/);
  await button(h.modal(), 'Cancel').fire('click');
  await changing;
});

test('metadata sessions invalidate immediately and cannot save an old draft to the next item', async () => {
  const h = await browser(), bDetails = deferred(), savedB = deferred();
  h.seed([row('A'), row('B')]);
  h.route('GET', '/api/item/A', () => detail('A'));
  h.route('GET', '/api/item/B', () => bDetails.promise);
  h.route('PUT', '/api/item/B/meta', () => savedB.promise);
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  const oldSave = button(h.get('panel'), 'Save');
  h.get('panel').querySelectorAll('input').find(node => node.value === 'A').value = 'Draft from A';
  h.navigation.setCurrent(1);
  assert.match(h.get('panel').textContent, /Loading details/);
  await oldSave.fire('click');
  const loading = h.runTimers(120);
  await oldSave.fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  bDetails.resolve(detail('B'));
  await loading;
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  h.get('panel').querySelectorAll('input').find(node => node.value === 'B').value = 'Draft from B';
  const save = button(h.get('panel'), 'Save');
  const firstSave = save.fire('click');
  await save.fire('click');
  assert.deepEqual(h.calls.filter(call => call.method === 'PUT'), [
    {url: '/api/item/B/meta', method: 'PUT', body: {set: {title: 'Draft from B'}, remove: []}},
  ]);
  h.navigation.setCurrent(0);
  savedB.resolve(detail('B', 'Draft from B'));
  await firstSave;
  assert.match(h.get('panel').textContent, /Loading details/);
  await h.runTimers(120);
  assert.match(h.get('panel').textContent, /A/);
  assert.equal(h.get('panel').querySelectorAll('input').length, 1);
  button(h.get('panel'), 'Edit metadata');
});

for (const existing of [false, true]) test(`location ${existing ? 'edits' : 'additions'} validate coordinates and offer place`, async () => {
  const h = await browser(), data = detail('A');
  if (existing) data.meta.location = {lat: -27.47, lon: 153.02, source: 'exif'};
  h.seed([row('A')]);
  h.route('GET', '/api/item/A', () => data);
  h.route('GET', '/api/fields', () => ({predefined: [{name: 'location'}, {name: 'place'}], seen: []}));
  h.route('PUT', '/api/item/A/meta', () => data);
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  const picker = h.get('panel').querySelector('select');
  assert.ok(h.get('panel').querySelectorAll('.field').some(node => node.children[0].textContent === 'place'));
  assert.ok(!picker.children.some(node => node.value === 'place'));
  if (!existing) {
    picker.value = 'location';
    await picker.fire('change');
    await button(h.get('panel'), 'Add').fire('click');
  }
  const field = h.get('panel').querySelectorAll('.field').find(node =>
    existing ? node.children[0].textContent === 'location' : node.children[0].value === 'location');
  const control = field.children[1];
  if (existing) assert.equal(control.value, '-27.47, 153.02');
  for (const invalid of ['Beach', '{"lat":10,"lon":20}', '91, 0', '0, -181', 'NaN, 0', ...(existing ? [''] : [])]) {
    control.value = invalid;
    await button(h.get('panel'), 'Save').fire('click');
    assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
    if (invalid) assert.match(h.messages(), /latitude, longitude/);
  }
  control.value = '-90, 180';
  await button(h.get('panel'), 'Save').fire('click');
  assert.deepEqual(h.calls.filter(call => call.method === 'PUT').map(call => call.body), [
    {set: {location: {lat: -90, lon: 180, source: 'manual'}}, remove: []},
  ]);
});

test('place is shown by default and saved directly without adding a field', async () => {
  const h = await browser();
  h.seed([row('A')]);
  h.route('GET', '/api/item/A', () => detail('A'));
  h.route('GET', '/api/fields', () => ({predefined: [{name: 'location'}, {name: 'place'}], seen: []}));
  h.route('PUT', '/api/item/A/meta', () => detail('A'));
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  const places = h.get('panel').querySelectorAll('.field').filter(node => node.children[0].textContent === 'place');
  assert.equal(places.length, 1);
  assert.equal(places[0].children[1].value, '');
  places[0].children[1].value = 'Our favourite beach';
  await button(h.get('panel'), 'Save').fire('click');
  assert.deepEqual(h.calls.find(call => call.method === 'PUT').body, {
    set: {place: 'Our favourite beach'}, remove: [],
  });
});

for (const noSidecar of [false, true]) test(`blank default place is not saved (${noSidecar ? 'no sidecar' : 'existing metadata'})`, async () => {
  const h = await browser(), data = detail('A');
  if (noSidecar) data.meta = null;
  h.seed([row('A')]);
  h.route('GET', '/api/item/A', () => data);
  h.route('GET', '/api/fields', () => ({predefined: [{name: 'notes'}, {name: 'place'}], seen: []}));
  h.route('PUT', '/api/item/A/meta', () => data);
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  await button(h.get('panel'), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  const place = h.get('panel').querySelectorAll('.field').find(node => node.children[0].textContent === 'place');
  place.children[1].value = ' \t ';
  await button(h.get('panel'), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  const picker = h.get('panel').querySelector('select');
  picker.value = 'notes';
  await picker.fire('change');
  await button(h.get('panel'), 'Add').fire('click');
  h.get('panel').querySelector('.field.new').children[1].value = 'A note';
  await button(h.get('panel'), 'Save').fire('click');
  assert.deepEqual(h.calls.find(call => call.method === 'PUT').body, {set: {notes: 'A note'}, remove: []});
});

test('an existing place is shown once and clearing it removes the saved field', async () => {
  const h = await browser(), data = detail('A');
  data.meta.place = 'Our beach';
  h.seed([row('A')]);
  h.route('GET', '/api/item/A', () => data);
  h.route('PUT', '/api/item/A/meta', () => data);
  (await h.load('panel.js')).initPanel();
  await h.runTimers(120);
  await button(h.get('panel'), 'Edit metadata').fire('click');
  const places = h.get('panel').querySelectorAll('.field').filter(node => node.children[0].textContent === 'place');
  assert.equal(places.length, 1);
  assert.equal(places[0].children[1].value, 'Our beach');
  places[0].children[1].value = '   ';
  await button(h.get('panel'), 'Save').fire('click');
  assert.deepEqual(h.calls.find(call => call.method === 'PUT').body, {set: {}, remove: ['place']});
});

test('Details prefers saved place names, then derived names, then coordinates, retaining the map link', async () => {
  for (const [saved, derived, coordinates, expected] of [
    ['  Our beach  ', 'Brisbane, Australia', true, 'Our beach'],
    ['', 'Brisbane, Australia', true, 'Brisbane, Australia'],
    ['', null, true, '-27.47000, 153.02000'],
    ['Our beach', null, false, 'Our beach'],
  ]) {
    const h = await browser(), data = detail('A');
    data.meta.place = saved;
    data.place = derived;
    if (coordinates) data.location = {lat: -27.47, lon: 153.02};
    h.seed([row('A')]);
    h.route('GET', '/api/item/A', () => data);
    (await h.load('panel.js')).initPanel();
    await h.runTimers(120);
    const location = h.get('panel').querySelectorAll('.p-row').find(node => node.children[0].textContent === 'Location');
    assert.equal(location.textContent, 'Location' + expected);
    if (coordinates) {
      const link = location.querySelector('a');
      assert.match(link.getAttribute('href'), /mlat=-27.47&mlon=153.02/);
      assert.equal(link.title, '-27.47000, 153.02000');
    }
  }
});

test('an old detail response cannot render during the next navigation debounce', async () => {
  const h = await browser(), aDetails = deferred();
  h.seed([row('A'), row('B')]);
  h.route('GET', '/api/item/A', () => aDetails.promise);
  h.route('GET', '/api/item/B', () => detail('B', 'Current B'));
  (await h.load('panel.js')).initPanel();
  const loadingA = h.runTimers(120);
  h.navigation.setCurrent(1);
  aDetails.resolve(detail('A', 'Obsolete A'));
  await loadingA;
  assert.doesNotMatch(h.get('panel').textContent, /Obsolete A/);
  await h.runTimers(120);
  assert.match(h.get('panel').textContent, /Current B/);
});

test('latest collection navigation wins, including returning to the already displayed All photos', async () => {
  const h = await browser(), a = deferred(), b = deferred();
  h.seed([row('all')]);
  h.route('GET', '/api/index?collection=A', () => a.promise);
  h.route('GET', '/api/index?collection=B', () => b.promise);
  const openingA = h.actions.switchCollection('A'), openingB = h.actions.switchCollection('B');
  b.resolve(listing('B', [row('B-photo')]));
  await openingB;
  a.resolve(listing('A', [row('A-photo')]));
  assert.equal(await openingA, false);
  assert.equal(h.state.collection.id, 'B');
  assert.equal(h.current().key, 'B-photo');

  h.route('GET', '/api/index', () => listing(null, [row('all')]));
  await h.actions.switchCollection(null);
  const late = deferred();
  h.route('GET', '/api/index?collection=A', () => late.promise);
  const pending = h.actions.switchCollection('A');
  await h.actions.switchCollection(null);
  late.reject(new Error('Obsolete request failed'));
  assert.equal(await pending, false);
  assert.equal(h.state.collection, null);
  assert.equal(h.current().key, 'all');
  assert.doesNotMatch(h.messages(), /Obsolete request failed/);
});

test('collection remove and rename completions reconcile only their captured collection', async () => {
  const h = await browser(), removed = deferred(), renamed = deferred();
  h.seed([row('kept')], 'A');
  h.state.collections = [{id: 'A', name: 'A', count: 1}, {id: 'B', name: 'B', count: 1}];
  h.route('POST', '/api/collections/A/remove', () => removed.promise);
  h.route('GET', '/api/index', () => listing(null, [row('kept')]));
  const removing = h.actions.removeFromCollection();
  await h.actions.switchCollection(null);
  removed.resolve({});
  await removing;
  assert.equal(h.current().key, 'kept');
  assert.equal(h.state.items.length, 1);

  h.route('GET', '/api/index?collection=A', () => listing('A', [row('kept')]));
  h.route('GET', '/api/index?collection=B', () => listing('B', [row('other')]));
  await h.actions.switchCollection('A');
  h.route('POST', '/api/collections/A/rename', () => renamed.promise);
  h.route('GET', '/api/collections', () => ({collections: [
    {id: 'A', name: 'Renamed A', count: 1}, {id: 'B', name: 'B', count: 1},
  ]}));
  const renaming = h.actions.renameCollection();
  h.modal().querySelector('input').value = 'Renamed A';
  await button(h.modal(), 'Rename').fire('click');
  await nextTurn();
  await h.actions.switchCollection('B');
  renamed.resolve({});
  await renaming;
  assert.equal(h.state.collection.id, 'B');
  assert.equal(h.state.collection.name, 'B');
  assert.equal(h.current().key, 'other');
  assert.equal(h.state.collections.find(c => c.id === 'A').name, 'Renamed A');
});

test('opening a collection cannot override a later photo-mode navigation', async () => {
  const h = await browser(), pending = deferred();
  h.seed([row('current')]);
  h.state.collections = [{id: 'A', name: 'A', count: 1}];
  h.route('GET', '/api/index?collection=A', () => pending.promise);
  h.navigation.setMode('collections');
  const opening = (await h.load('collections.js')).open(0);
  h.navigation.setMode('single');
  pending.resolve(listing('A', [row('other')]));
  await opening;
  assert.equal(h.state.mode, 'single');
  assert.equal(h.current().key, 'current');
});

test('collection deletion preserves later navigation and Undo even when summary refresh fails', async () => {
  const h = await browser(), deleted = deferred();
  h.seed([row('A-photo')], 'A');
  h.route('DELETE', '/api/collections/A', () => deleted.promise);
  h.route('GET', '/api/index?collection=B', () => listing('B', [row('B-photo')]));
  h.route('GET', '/api/collections', () => { throw new Error('Summaries offline'); });
  const deleting = h.actions.deleteCollection();
  await button(h.modal(), 'Delete collection').fire('click');
  await nextTurn();
  await h.actions.switchCollection('B');
  const undo = {label: 'Deleted collection A', count: 1};
  deleted.resolve({undo});
  await deleting;
  assert.equal(h.state.collection.id, 'B');
  assert.equal(h.current().key, 'B-photo');
  assert.deepEqual(h.state.undo, undo);
  assert.match(h.messages(), /Deleted the collection/);
  assert.match(h.messages(), /change was saved, but the view could not be refreshed/);
  assert.equal(h.calls.filter(call => call.url === '/api/index').length, 0);
});

test('video rotation unloads playback, saves once and reloads the new revision', async () => {
  const h = await browser(), saving = deferred();
  h.seed([row('video', 1, true)]);
  h.route('GET', '/api/prepare/video?hevc=0', () => ({state: 'ready', codec: 'h264', url: '/video?v=' + h.current().ver}));
  h.navigation.setMode('single');
  await nextTurn();
  assert.equal(h.get('rotate').hidden, false);
  assert.equal(h.get('video').src, '/video?v=1');
  h.route('POST', '/api/item/video/rotate', () => {
    assert.equal(h.get('video').src, '');
    assert.equal(h.get('video').networkState, h.get('video').NETWORK_EMPTY);
    return saving.promise;
  });
  const rotating = h.actions.rotateCurrent();
  await nextTurn();
  assert.equal(h.get('rotate').disabled, true);
  await h.actions.rotateCurrent();
  await h.actions.trimCurrent();
  saving.resolve({row: row('video', 2, true), in_file: true});
  await rotating;
  await nextTurn();
  assert.equal(h.current().ver, 2);
  assert.equal(h.get('video').src, '/video?v=2');
  assert.equal(h.get('rotate').disabled, false);
  assert.equal(h.calls.filter(call => call.method === 'POST').length, 1);
});

test('failed video rotation reopens the original and completion preserves later navigation', async () => {
  const h = await browser(), saving = deferred();
  h.seed([row('video', 1, true), row('photo', 1)]);
  h.navigation.setMode('single');
  await nextTurn();
  h.route('POST', '/api/item/video/rotate', () => { throw new Error('Cannot preserve this track'); });
  await h.actions.rotateCurrent();
  await nextTurn();
  assert.equal(h.get('video').hidden, false);
  assert.match(h.messages(), /Cannot preserve this track/);
  h.route('POST', '/api/item/video/rotate', () => saving.promise);
  const rotating = h.actions.rotateCurrent();
  await nextTurn();
  h.state.cur = 1;
  h.emit('cur');
  const images = h.images.length;
  saving.resolve({row: row('video', 2, true), in_file: true});
  await rotating;
  assert.equal(h.current().key, 'photo');
  assert.equal(h.images.length, images);
  assert.equal(h.state.items[0].ver, 2);
});

test('trim records Undo before a failed refresh and retries only the refresh', async () => {
  const h = await browser();
  h.seed([row('video', 1, true)]);
  h.navigation.setMode('single');
  await nextTurn();
  const undo = {label: 'Trimmed video', count: 1};
  h.route('POST', '/api/item/video/trim', () => ({key: 'trimmed', start: 0, end: 10, copied: true, undo}));
  h.route('GET', '/api/index', () => { throw new Error('Index offline'); });
  const trimming = h.actions.trimCurrent();
  await button(h.modal(), 'Trim').fire('click');
  await trimming;
  assert.deepEqual(h.state.undo, undo);
  assert.match(h.messages(), /Trimmed to/);
  assert.match(h.messages(), /change was saved, but the view could not be refreshed: Index offline/);
  h.route('GET', '/api/index', () => listing(null, [row('trimmed', 2, true)]));
  await button(h.get('toasts'), 'Retry refresh').fire('click');
  await nextTurn();
  assert.equal(h.current().key, 'trimmed');
  assert.equal(h.calls.filter(call => call.method === 'POST' && call.url.endsWith('/trim')).length, 1);
});

test('a completed panorama preserves later navigation and refresh failure is not a creation error', async () => {
  const h = await browser(), panorama = deferred();
  h.seed([row('A'), row('B')]);
  h.state.selection = new Set(['A', 'B']);
  h.route('POST', '/api/panorama', () => panorama.promise);
  h.route('GET', '/api/collections', () => { throw new Error('Collections offline'); });
  const creating = h.actions.createPanorama();
  h.navigation.setMode('collections');
  panorama.resolve({key: 'panorama'});
  await creating;
  assert.equal(h.state.mode, 'collections');
  assert.match(h.messages(), /Panorama created/);
  assert.match(h.messages(), /change was saved, but the view could not be refreshed/);
  assert.equal(h.modal().children.length, 0);
  assert.equal(h.calls.filter(call => call.url.startsWith('/api/index')).length, 0);
});

test('missing-member cleanup requires preview and confirmation and cancellation changes nothing', async () => {
  const h = await browser();
  h.state.mode = 'grid';
  await h.actions.cleanupCollections();
  assert.equal(h.calls.length, 0);
  h.state.mode = 'collections';
  h.route('GET', '/api/collections/missing', () => ({
    revision: 'preview-1', collections: [{id: 'A', name: 'Trip A', items: ['gone', 'also-gone']}],
  }));
  const cleanup = h.actions.cleanupCollections();
  await nextTurn();
  assert.equal(h.actions.cleanupEligible(), false);
  await h.actions.cleanupCollections();
  assert.match(h.modal().textContent, /2 missing memberships/);
  assert.match(h.modal().textContent, /Trip A: 2 missing/);
  assert.match(h.modal().textContent, /backed up/);
  await button(h.modal(), 'Cancel').fire('click');
  await cleanup;
  assert.equal(h.calls.length, 1);
  assert.equal(h.actions.cleanupEligible(), true);
  h.route('GET', '/api/collections/missing', () => ({revision: 'empty', collections: []}));
  await h.actions.cleanupCollections();
  assert.match(h.messages(), /No missing collection members/);
  assert.equal(h.modal().children.length, 0);
  assert.equal(h.calls.filter(c => c.method === 'POST').length, 0);
});

test('confirmed cleanup sends its preview revision and preserves later navigation', async () => {
  const h = await browser(), result = deferred();
  h.seed([row('A')]);
  h.state.mode = 'collections';
  h.route('GET', '/api/collections/missing', () => ({
    revision: 'preview-1', collections: [{id: 'A', name: 'Trip A', items: ['gone']}],
  }));
  h.route('POST', '/api/collections/prune-missing', () => result.promise);
  const cleanup = h.actions.cleanupCollections();
  await nextTurn();
  await button(h.modal(), 'Remove missing members').fire('click');
  await nextTurn();
  assert.deepEqual(h.calls.find(c => c.method === 'POST').body, {revision: 'preview-1'});
  h.navigation.setMode('grid');
  result.resolve({removed: 1, collections: 1, backup: 'D:\\collections\\_backups\\batch', errors: []});
  await cleanup;
  assert.match(h.messages(), /Removed 1 missing memberships/);
  assert.match(h.messages(), /Backups: D:\\collections/);
  assert.equal(h.state.mode, 'grid');
  assert.equal(h.calls.filter(c => c.url.startsWith('/api/index')).length, 0);
});

test('cleanup surfaces stale-preview errors and partial collection failures', async () => {
  for (const fail of [true, false]) {
    const h = await browser();
    h.state.mode = 'collections';
    h.route('GET', '/api/collections/missing', () => ({
      revision: 'preview-1', collections: [{id: 'A', name: 'Trip A', items: ['gone']}],
    }));
    h.route('POST', '/api/collections/prune-missing', () => {
      if (fail) throw new Error('Collections changed; preview the cleanup again');
      return {removed: 0, collections: 0, backup: 'D:\\backup',
        errors: [{collection: 'Trip A', error: 'backup unavailable'}]};
    });
    h.route('GET', '/api/index', () => listing(null, []));
    const cleanup = h.actions.cleanupCollections();
    await nextTurn();
    await button(h.modal(), 'Remove missing members').fire('click');
    await cleanup;
    assert.match(h.messages(), fail ? /preview the cleanup again/ : /Trip A.*backup unavailable/);
    assert.equal(h.actions.cleanupEligible(), true);
  }
});

test('export requires exactly one selected collection and cancellation copies nothing', async () => {
  const h = await browser();
  h.state.mode = 'collections';
  h.state.collections = [{id: 'A', name: 'Trip A'}, {id: 'B', name: 'Trip B'}];
  for (const picked of [[], ['A', 'B'], ['gone']]) {
    h.state.picked = new Set(picked);
    assert.equal(h.actions.exportEligible(), false);
    await h.actions.exportCollection();
    assert.equal(h.modal().children.length, 0);
  }
  h.state.picked = new Set(['A']);
  h.state.mode = 'grid';
  assert.equal(h.actions.exportEligible(), false);
  h.state.mode = 'collections';
  assert.equal(h.actions.exportEligible(), true);
  const exporting = h.actions.exportCollection();
  await button(h.modal(), 'Export').fire('click');
  assert.match(h.modal().textContent, /Enter the full path/);
  await button(h.modal(), 'Cancel').fire('click');
  await exporting;
  assert.equal(h.calls.length, 0);
  assert.equal(h.actions.exportEligible(), true);
});

test('export captures the selected collection and prevents duplicate submissions', async () => {
  const h = await browser(), copied = deferred();
  h.state.mode = 'collections';
  h.state.collections = [{id: 'A', name: 'Trip A'}, {id: 'B', name: 'Trip B'}];
  h.state.picked = new Set(['A']);
  h.route('POST', '/api/collections/A/export', () => copied.promise);
  const exporting = h.actions.exportCollection();
  assert.equal(h.actions.exportEligible(), false);
  await h.actions.exportCollection();
  assert.equal(h.modal().children.length, 1);
  h.state.picked = new Set(['B']);
  h.get('export-folder').value = '  D:\\exports\\Trip A  ';
  const submit = button(h.modal(), 'Export');
  const copying = submit.fire('click');
  await submit.fire('click');
  assert.equal(button(h.modal(), 'Cancel').disabled, true);
  assert.deepEqual(h.calls, [
    {url: '/api/collections/A/export', method: 'POST', body: {folder: 'D:\\exports\\Trip A'}},
  ]);
  copied.resolve({items: 3, folder: 'D:\\exports\\Trip A', copied: 4, skipped: 2});
  await copying;
  await exporting;
  assert.equal(h.modal().children.length, 0);
  assert.match(h.messages(), /3 photos\/videos.*4 files copied; 2 identical files skipped/);
  assert.equal(h.state.picked.has('B'), true);
});

test('export errors keep the destination editable and allow retrying', async () => {
  const h = await browser();
  h.state.mode = 'collections';
  h.state.collections = [{id: 'A', name: 'Trip A'}];
  h.state.picked = new Set(['A']);
  h.route('POST', '/api/collections/A/export', () => { throw new Error('Different file already exists'); });
  const exporting = h.actions.exportCollection();
  const input = h.get('export-folder');
  input.value = 'D:\\existing';
  await button(h.modal(), 'Export').fire('click');
  assert.match(h.modal().textContent, /Different file already exists/);
  assert.equal(input.disabled, false);
  assert.equal(input.value, 'D:\\existing');
  h.route('POST', '/api/collections/A/export', () => ({items: 1, folder: 'D:\\new', copied: 2, skipped: 0}));
  input.value = 'D:\\new';
  await button(h.modal(), 'Export').fire('click');
  await exporting;
  assert.equal(h.calls.length, 2);
  assert.equal(h.modal().children.length, 0);
  assert.match(h.messages(), /Exported 1 photos\/videos to D:\\new/);
});

test('single view reloads a changed revision and rejects obsolete image completion', async () => {
  const h = await browser();
  h.seed([row('photo', 1)]);
  h.navigation.setMode('single');
  const oldImage = h.images.at(-1);
  assert.equal(oldImage.src, '/media/photo?v=1');
  h.state.items = h.parseRows([row('photo', 2)]);
  h.emit('list');
  const newImage = h.images.at(-1);
  assert.equal(newImage.src, '/media/photo?v=2');
  newImage.onload();
  oldImage.onload();
  assert.equal(h.get('photo').src, '/media/photo?v=2');
  const count = h.images.length;
  h.emit('cur');
  assert.equal(h.images.length, count);
});

test('photo deletion refreshes summaries and a pending list cannot restore pre-mutation rows', async () => {
  const h = await browser(), oldList = deferred();
  h.seed([row('gone')], 'A');
  h.state.collections = [{id: 'A', count: 1}, {id: 'B', count: 2}];
  let reads = 0;
  h.route('GET', '/api/index?collection=B', () => ++reads === 1 ? oldList.promise : listing('B', [row('kept')]));
  h.route('POST', '/api/delete', () => ({deleted: ['gone'], errors: [], undo: {label: 'Deleted photo', count: 1}}));
  h.route('GET', '/api/collections', () => ({collections: [{id: 'A', count: 0}, {id: 'B', count: 1}]}));
  const navigating = h.actions.switchCollection('B');
  await h.actions.deleteSelected();
  assert.equal(h.state.collections.find(c => c.id === 'B').count, 1);
  oldList.resolve(listing('B', [row('gone'), row('kept')]));
  await navigating;
  assert.deepEqual(Array.from(h.state.items, item => item.key), ['kept']);
  assert.equal(reads, 2);
  assert.equal(h.state.undo.count, 1);
});

test('an obsolete rejected detail request cannot evict a newer saved detail', async () => {
  const h = await browser(), old = deferred();
  const details = await h.load('detail.js');
  h.route('GET', '/api/item/A', () => old.promise);
  const loading = details.loadDetail('A');
  const saved = detail('A', 'Saved title');
  details.setDetail('A', saved);
  old.reject(new Error('Old request failed'));
  await assert.rejects(loading, /Old request failed/);
  assert.equal(await details.loadDetail('A'), saved);
  assert.equal(h.calls.filter(call => call.url === '/api/item/A').length, 1);
});
