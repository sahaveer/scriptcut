// fetch wrapper: JSON in and out, plain-language errors, same-origin cookie auth.
export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

async function request(method, url, body) {
  const init = { method, credentials: "same-origin", headers: {} };
  if (body instanceof Blob || body instanceof ArrayBuffer) {
    init.body = body;
    init.headers["content-type"] = "application/octet-stream";
  } else if (body !== undefined) {
    init.body = JSON.stringify(body);
    init.headers["content-type"] = "application/json";
  }
  let res;
  try {
    res = await fetch(url, init);
  } catch {
    throw new ApiError(0, "ScriptCut is not running. Start it again with ScriptCut.bat.");
  }
  const type = res.headers.get("content-type") || "";
  const data = type.includes("json") ? await res.json().catch(() => null) : null;
  if (!res.ok) {
    let msg = data && data.detail;
    if (typeof msg !== "string") msg = res.status === 401 || res.status === 403
      ? "This page has expired. Close it and start ScriptCut again."
      : "That didn't work. Please try again.";
    throw new ApiError(res.status, msg);
  }
  return data;
}

export const api = {
  get: (url) => request("GET", url),
  post: (url, body = {}) => request("POST", url, body),
  put: (url, body) => request("PUT", url, body),
  del: (url) => request("DELETE", url),
};

export function isStale(err) {
  return err instanceof ApiError && err.status === 409 && /another tab/i.test(err.message);
}

export async function waitForJob(jobId, onUpdate, interval = 400) {
  for (;;) {
    const job = await api.get(`/api/jobs/${jobId}`);
    onUpdate && onUpdate(job);
    if (job.state === "done") return job.result;
    if (job.state === "error") throw new ApiError(500, job.error || "Something went wrong. Please try again.");
    await new Promise((r) => setTimeout(r, interval));
  }
}

// Chunked upload: one part at a time, each retried a few times (a resent part replaces itself).
export async function uploadFile(file, onProgress) {
  const start = await api.post("/api/uploads", { filename: file.name, size: file.size });
  const size = start.chunk_size || 8 * 1024 * 1024;
  let index = 0;
  for (let offset = 0; offset < file.size; offset += size, index++) {
    const part = file.slice(offset, Math.min(file.size, offset + size));
    let tries = 0;
    for (;;) {
      try {
        await api.put(`/api/uploads/${start.upload_id}/${index}`, part);
        break;
      } catch (err) {
        if (++tries >= 4 || (err.status && err.status < 500 && err.status !== 409)) throw err;
        await new Promise((r) => setTimeout(r, 800 * tries));
      }
    }
    onProgress && onProgress(Math.min(1, (offset + part.size) / file.size));
  }
  return start.upload_id;
}
