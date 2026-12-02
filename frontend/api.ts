export async function api(path: string, body?: object) {
  const response = await fetch('/api/v1' + path, body ? {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  } : undefined);
  const data = await response.json().catch(() => { throw new Error('本地服务未返回 JSON'); });
  if (!response.ok) {
    throw new Error(typeof data.detail === 'string' ? data.detail : `请求失败 · HTTP ${response.status}`);
  }
  return data;
}
