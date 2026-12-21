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

async function browser() {
  const routes = new Map(), calls = [], timers = new Map(), images = [], modules = new Map();
  const body = new Element('body');
  const elements = new Map();
  for (const id of ['grid', 'grid-spacer', 'single', 'collections', 'empty', 'panel', 'stage', 'stage-msg',
    'photo', 'video', 'rotate', 'trim', 'prev', 'next', 'toasts', 'modal-root']) {
    const element = new Element(id === 'video' ? 'video' : id === 'photo' ? 'img' : 'div');
    element.setAttribute('id', id);
    elements.set(id, element);
    body.append(element);
  }
  let timerId = 0;
  const documentEvents = new Element('document');
  const document = {
    body, fullscreenElement: null,
    createElement: tag => new Element(tag),
    getElementById: id => descendants(body).find(node => node.id === id),
    addEventListener: (...args) => documentEvents.addEventListener(...args),
    removeEventListener: (...args) => documentEvents.removeEventListener(...args),
  };
  const storage = new Map();
  const context = vm.createContext({
    document, console, URLSearchParams, window: {devicePixelRatio: 1},
    localStorage: {getItem: key => storage.get(key) ?? null, setItem: (key, value) => storage.set(key, value)},
    ResizeObserver: class { observe() {} },
    Image: class extends Element { constructor() { super('img'); images.push(this); } },
    HTMLTextAreaElement: Element, HTMLButtonElement: Element,
    setTimeout(fn, ms) { const id = ++timerId; timers.set(id, {fn, ms}); return id; },
    clearTimeout(id) { timers.delete(id); },
    requestAnimationFrame(fn) { const id = ++timerId; timers.set(id, {fn, ms: 16}); return id; },
    fetch: async (url, options = {}) => {
      const call = {url, method: options.method || 'GET', body: options.body ? JSON.parse(options.body) : undefined};
      calls.push(call);
      const handler = routes.get(`${call.method} ${url}`);
      let data;
      if (handler) data = await handler(call);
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
  (await load('grid.js')).initGrid();
  const single = await load('single.js');
  single.initSingle();
  actions.initActions();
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
  };
}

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
  assert.ok(h.get('panel').querySelectorAll('input').some(node => node.value === 'A'));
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
  for (const invalid of ['Beach', '{"lat":10,"lon":20}', '91, 0', '0, -181', 'NaN, 0', '']) {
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
  const place = h.get('panel').querySelectorAll('.field').find(node => node.children[0].textContent === 'place');
  await button(h.get('panel'), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
  place.children[1].value = ' \t ';
  await button(h.get('panel'), 'Save').fire('click');
  assert.equal(h.calls.filter(call => call.method === 'PUT').length, 0);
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
