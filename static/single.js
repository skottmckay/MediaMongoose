import {state, on, emit, current, mediaUrl, can} from './state.js';
import {api, sleep} from './api.js';
import {icon} from './ui.js';

let photo, video, msg, rotateButton, trimButton, shownKey = null, shownVersion = null, token = 0, keep = [];
let attempt = null, watchdog = 0;

const hevcOk = !!document.createElement('video').canPlayType('video/mp4; codecs="hvc1.1.6.L93.B0"');
// A browser can know a video's length yet never decode a frame (a wedged hardware decoder), without raising an error.
const NO_PICTURE_MS = 6000;

export function initSingle() {
  photo = document.getElementById('photo');
  video = document.getElementById('video');
  msg = document.getElementById('stage-msg');
  rotateButton = document.getElementById('rotate');
  trimButton = document.getElementById('trim');
  const prev = document.getElementById('prev'), next = document.getElementById('next');
  prev.append(icon('left', 22));
  next.append(icon('right', 22));
  rotateButton.append(icon('rotate', 20));
  trimButton.append(icon('scissors', 20));
  prev.addEventListener('click', () => emit('step', -1));
  next.addEventListener('click', () => emit('step', 1));
  rotateButton.addEventListener('click', () => emit('rotate'));
  trimButton.addEventListener('click', () => emit('trim'));
  video.preload = 'auto';
  video.addEventListener('loadedmetadata', armWatchdog);
  video.addEventListener('loadeddata', () => clearTimeout(watchdog));
  video.addEventListener('error', () => { if (video.getAttribute('src')) videoFailed(); });
  document.getElementById('stage').addEventListener('wheel', e => {
    if (e.target === video || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    if (Math.abs(e.deltaY) > 4) emit('step', e.deltaY > 0 ? 1 : -1);
  }, {passive: false});
  const refresh = () => { if (state.mode === 'single') showCurrent(); };
  on('cur', refresh);
  on('list', refresh);
  on('capabilities', refresh);
}

function setMessage(text, big = false) {
  msg.textContent = text;
  msg.classList.toggle('big', big);
}

function armWatchdog() {
  clearTimeout(watchdog);
  watchdog = setTimeout(function check() {
    if (document.hidden) watchdog = setTimeout(check, 1000); // a background tab may not decode anything yet
    else videoFailed();
  }, NO_PICTURE_MS);
}

/** The browser raised an error, or knew the length but showed no picture: try the converted copy, then say so. */
function videoFailed() {
  clearTimeout(watchdog);
  const a = attempt;
  if (!a || a.mine !== token) return;
  if (a.retry) return showVideo(a.item, a.mine, false);
  stopVideo();
  setMessage('The browser could not show this video. If other videos fail too, restarting the browser usually fixes it.', true);
}

function stopVideo() {
  clearTimeout(watchdog);
  video.pause();
  video.removeAttribute('src');
  video.load();
  video.hidden = true;
}

export function stop() {
  token++;
  shownKey = shownVersion = null;
  stopVideo();
}

export function closeVideoForDelete() {
  const closed = video.networkState === video.NETWORK_EMPTY ? Promise.resolve()
    : new Promise(resolve => video.addEventListener('emptied', resolve, {once: true}));
  stop();
  return closed;
}

export function togglePlay() {
  if (video.hidden) return;
  if (video.paused) video.play().catch(() => {}); else video.pause();
}

/** Where the video on screen is and how long it is, in seconds (NaN when no video is showing). */
export function videoTimes() {
  return video.hidden ? {position: NaN, duration: NaN} : {position: video.currentTime, duration: video.duration};
}

export function pauseVideo() {
  if (!video.hidden) video.pause();
}

export function setRotating(busy) {
  rotateButton.disabled = busy;
  rotateButton.classList.toggle('busy', busy);
  trimButton.disabled = busy;
}

/** Shows the current media again, from its new version, after it was rotated. */
export function reload() {
  shownKey = null;
  showCurrent();
}

export function showCurrent() {
  const item = current();
  rotateButton.hidden = !item || !can('rotate');
  trimButton.hidden = !item || !item.video || !can('trim');
  if (!item) {
    stop();
    photo.hidden = true;
    return setMessage('');
  }
  if (item.key === shownKey && item.ver === shownVersion) return;
  shownKey = item.key;
  shownVersion = item.ver;
  const mine = ++token;
  if (item.video) showVideo(item, mine); else showImage(item, mine);
  preloadNeighbours();
}

function showImage(item, mine) {
  stopVideo();
  const online = item.flags & 2;
  setMessage(online ? 'Downloading from OneDrive…' : '');
  const loader = new Image();
  loader.onload = () => {
    if (mine !== token) return;
    photo.src = loader.src;
    photo.hidden = false;
    setMessage('');
    emit('opened', item.key);
  };
  loader.onerror = () => {
    if (mine !== token) return;
    photo.hidden = true;
    setMessage('This photo could not be opened', true);
  };
  loader.src = mediaUrl(item);
}

async function showVideo(item, mine, hevc = hevcOk) {
  photo.hidden = true;
  photo.removeAttribute('src');
  stopVideo();
  attempt = {item, mine, retry: false};
  setMessage('Loading video…', true);
  try {
    for (;;) {
      const prep = await api(`/api/prepare/${item.key}?hevc=${hevc ? 1 : 0}`);
      if (mine !== token) return;
      if (prep.state === 'ready') {
        attempt.retry = hevc && prep.codec === 'hevc'; // H.264 and the like would only load the same file again
        video.src = prep.url;
        video.hidden = false;
        setMessage('');
        video.play().catch(() => {});
        emit('opened', item.key);
        return;
      }
      if (prep.state === 'error') return setMessage('This video could not be played: ' + (prep.error || 'unknown error'), true);
      setMessage('Converting this video so the browser can play it…', true);
      await sleep(1000);
      if (mine !== token) return;
    }
  } catch (e) {
    if (mine === token)     if (mine === token) setMessage('This video could not be played: ' + e.message, true);
  }
}

function preloadNeighbours() {
  keep = [];
  for (const d of [1, -1]) {
    const item = state.items[state.cur + d];
    if (!item || item.video || item.flags & 2) continue; // never fetch online-only files that nobody asked for
    const img = new Image();
    img.src = mediaUrl(item);
    keep.push(img);
  }
}
