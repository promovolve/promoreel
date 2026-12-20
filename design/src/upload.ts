// Sends one file to Promoreel's storage: presign, then PUT + register (R2) or POST the bytes (disk), or
// nothing when the server already has it. Returns the file's sha256.

async function sha256(bytes: Uint8Array): Promise<string> {
  const d = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes as BufferSource));
  return [...d].map(b => b.toString(16).padStart(2, '0')).join('');
}

/** The response's JSON (null when it has none); a non-2xx throws its `error`. */
export async function ok(r: Response): Promise<any> {
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new Error(data?.error || `HTTP ${r.status}`);
  return data;
}

export async function upload(bytes: Uint8Array, ext: string, fetchFn: typeof fetch): Promise<string> {
  const post = (url: string, body: unknown) =>
    fetchFn(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(ok);
  const sha = await sha256(bytes);
  const got = await post('/api/assets/presign', { sha256: sha, ext, size: bytes.length });
  if (got.put) {
    await fetchFn(got.put, { method: 'PUT', headers: { 'Content-Type': got.content_type }, body: bytes as BodyInit }).then(ok);
    await post('/api/assets/register', { sha256: sha, ext, upload: got.upload });
  } else if (got.upload) {
    await fetchFn(got.upload, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: bytes as BodyInit }).then(ok);
  }
  return sha;
}
