export async function api(path, {method = 'GET', body} = {}) {
  const res = await fetch(path, {
    method,
    headers: {'X-Viewer': '1', ...(body ? {'Content-Type': 'application/json'} : {})},
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw Object.assign(new Error(data.error || res.statusText), {status: res.status, data});
  return data;
}

export const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
