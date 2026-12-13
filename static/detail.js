import {api} from './api.js';

// Details are shared by the side panel and the status bar, so a photo is fetched once however many ask.
const cache = new Map();

export function loadDetail(key, force = false) {
  if (!force && cache.has(key)) return cache.get(key);
  const promise = api('/api/item/' + key);
  cache.set(key, promise);
  promise.catch(() => { if (cache.get(key) === promise) cache.delete(key); });
  if (cache.size > 80) cache.delete(cache.keys().next().value);
  return promise;
}

export const setDetail = (key, data) => cache.set(key, Promise.resolve(data));
export const invalidateAll = () => cache.clear();
