import {state, current} from './state.js';
import {el, modal, MONTHS, MONTH_NAMES, fmtNumber} from './ui.js';

/** Builds year -> month -> day counts (with the index of each period's first photo) from the list on screen. */
function buildCalendar(items) {
  const years = new Map();
  items.forEach((item, i) => {
    const y = +item.day.slice(0, 4), m = +item.day.slice(5, 7), d = +item.day.slice(8, 10);
    if (!years.has(y)) years.set(y, {count: 0, first: i, months: new Map()});
    const year = years.get(y);
    year.count++;
    if (!year.months.has(m)) year.months.set(m, {count: 0, first: i, days: new Map()});
    const month = year.months.get(m);
    month.count++;
    if (!month.days.has(d)) month.days.set(d, {count: 0, first: i});
    month.days.get(d).count++;
  });
  return years;
}

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

/** Resolves with the index of the photo to jump to, or null if the dialog was cancelled. */
export function openNavigator() {
  const calendar = buildCalendar(state.items);
  if (!calendar.size) return Promise.resolve(null);
  const now = current();
  const here = now ? {y: +now.day.slice(0, 4), m: +now.day.slice(5, 7), d: +now.day.slice(8, 10)} : {};
  let year = null, month = null;

  return modal({
    title: 'Go to a date',
    width: 460,
    buttons: [{label: 'Cancel', value: null}],
    build: close => {
      const body = el('div');
      const cell = (label, count, active, onclick) => el('button',
        {class: 'cal-cell' + (active ? ' active' : ''), disabled: !count, onclick},
        el('span', {}, label), el('small', {}, count ? fmtNumber(count) : ''));

      const crumbs = () => {
        const parts = [el('button', {onclick: () => { year = month = null; draw(); }}, 'All years')];
        if (year != null) parts.push('›', el('button', {onclick: () => { month = null; draw(); }}, String(year)));
        if (month != null) parts.push('›', el('span', {}, MONTH_NAMES[month - 1]));
        return el('div', {class: 'cal-crumbs'}, parts);
      };

      const draw = () => {
        const parts = [crumbs()];
        if (year == null) {
          const ys = [...calendar.keys()];
          const lo = Math.min(...ys), hi = Math.max(...ys), cells = [];
          for (let y = lo; y <= hi; y++) {
            const info = calendar.get(y);
            cells.push(cell(String(y), info?.count || 0, y === here.y, () => { year = y; draw(); }));
          }
          parts.push(el('div', {class: 'cal-grid years'}, cells));
        } else if (month == null) {
          const info = calendar.get(year);
          parts.push(el('div', {class: 'cal-grid months'}, MONTHS.map((name, i) => {
            const m = info.months.get(i + 1);
            return el('button', {class: 'cal-cell' + (year === here.y && i + 1 === here.m ? ' active' : ''), disabled: !m,
              onclick: () => { month = i + 1; draw(); }}, el('span', {}, name), el('small', {}, m ? fmtNumber(m.count) : ''));
          })));
          parts.push(el('p', {class: 'hint'}, el('button', {onclick: () => close(info.first)}, `Go to the start of ${year}`)));
        } else {
          const info = calendar.get(year).months.get(month);
          const lead = (new Date(year, month - 1, 1).getDay() + 6) % 7; // weeks start on Monday
          const days = new Date(year, month, 0).getDate();
          const cells = WEEKDAYS.map(w => el('div', {class: 'cal-dow'}, w));
          for (let i = 0; i < lead; i++) cells.push(el('div'));
          for (let d = 1; d <= days; d++) {
            const day = info.days.get(d);
            cells.push(cell(String(d), day?.count || 0, year === here.y && month === here.m && d === here.d,
              () => close(day.first)));
          }
          parts.push(el('div', {class: 'cal-grid days'}, cells));
          parts.push(el('p', {class: 'hint'},
            el('button', {onclick: () => close(info.first)}, `Go to the start of ${MONTH_NAMES[month - 1]} ${year}`)));
        }
        body.replaceChildren(...parts);
      };

      draw();
      return body;
    },
  });
}
