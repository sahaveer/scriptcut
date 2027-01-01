// Restart ScriptCut, keep this page, and come back to the same project.
import { api } from "./api.js";
import { flushAll } from "./extensions.js";
import { state } from "./state.js";

const KEY = "scriptcut-reopen";

// The project that was open before the restart. Asked once.
export function projectToReopen() {
  const id = sessionStorage.getItem(KEY);
  sessionStorage.removeItem(KEY);
  return id;
}

// begin(): asks the server to restart. Resolves only if ScriptCut does not come back in time.
export async function restartApp(begin = () => api.post("/api/restart"), minutes = 2) {
  await flushAll();
  const before = (await api.get("/api/restart")).id;
  await begin();
  await comeBack(before, minutes);
}

export async function comeBack(before, minutes) {
  if (state.project) sessionStorage.setItem(KEY, state.project.project_id);
  for (const end = Date.now() + minutes * 60000; Date.now() < end;) {
    await new Promise((r) => setTimeout(r, 700));
    try {
      if ((await api.get("/api/restart")).id !== before) { location.reload(); return new Promise(() => {}); }
    } catch { /* not back yet */ }
  }
  throw new Error("ScriptCut did not start again. Open it from the Start menu.");
}
