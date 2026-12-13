import {el, modal} from './ui.js';

/** "m:ss" for a number of seconds. */
export const fmtTime = seconds => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}`;

/** "m:ss", or "m:ss.t" when seconds is not whole (a copied part starts at a key frame). */
export const fmtStart = seconds => {
  const tenths = Math.floor(seconds * 10) % 10;
  return Number.isInteger(seconds) || !tenths ? fmtTime(seconds) : `${fmtTime(seconds)}.${tenths}`;
};

/** Asks which part of a video to keep. run(start, end) gets the times as typed and does the trim; its result
 *  closes the dialog (and is what the promise resolves with), its error is shown so the times can be corrected.
 *  Resolves with null if cancelled. */
export function askTrim(position, duration, run) {
  let busy = false;
  return modal({
    title: 'Trim video',
    width: 400,
    canClose: () => !busy,
    build: close => {
      const at = Number.isFinite(position) ? position : 0;
      const start = el('input', {type: 'text', id: 'trim-start', value: '0:00', autofocus: true, spellcheck: 'false'});
      const end = el('input', {type: 'text', id: 'trim-end', spellcheck: 'false', placeholder: 'the end',
        value: Number.isFinite(duration) ? fmtTime(Math.ceil(duration)) : ''});
      const now = (input, seconds) => el('button', {type: 'button', title: 'Where the video is paused',
        onclick: () => { input.value = fmtTime(seconds); input.focus(); }}, `Now (${fmtTime(seconds)})`);
      const error = el('p', {class: 'trim-error', hidden: true});
      const cancel = el('button', {type: 'button', onclick: () => close(null)}, 'Cancel');
      const ok = el('button', {type: 'button', class: 'primary', onclick: () => submit()}, 'Trim');
      const nowStart = now(start, Math.floor(at)), nowEnd = now(end, Math.ceil(at));
      const controls = [start, end, nowStart, nowEnd, cancel, ok];

      async function submit() {
        if (busy) return;
        busy = true;
        controls.forEach(c => { c.disabled = true; });
        ok.textContent = 'Trimming…';
        error.hidden = true;
        try {
          close(await run(start.value.trim(), end.value.trim()));
        } catch (e) {
          error.textContent = e.message;
          error.hidden = false;
          ok.textContent = 'Trim';
          controls.forEach(c => { c.disabled = false; });
          busy = false;
          start.focus();
        }
      }

      for (const input of [start, end]) {
        input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });
      }
      const fields = el('div', {class: 'trim-fields'},
        el('label', {for: 'trim-start'}, 'Start'), start, nowStart,
        el('label', {for: 'trim-end'}, 'End'), end, nowEnd);
      return el('div', {}, fields,
        el('p', {class: 'hint'}, 'Type seconds (75) or minutes:seconds (1:15). Only the part between is kept; the '
          + 'the original goes to Trash and Undo brings it back. The part is usually copied in a few seconds, '
          + 'starting at the key frame just before the start (up to 2 s early). Otherwise it is encoded again, exactly, '
          + 'as an .mp4, which takes up to twice as long as the part kept takes to play.'),
        error,
        el('div', {class: 'modal-buttons'}, cancel, ok));
    },
  });
}
