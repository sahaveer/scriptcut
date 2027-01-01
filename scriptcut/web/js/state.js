// The one open project, its revision, and edits queued one at a time (so quick clicks never race).
import { api, isStale } from "./api.js";
import { toast } from "./dom.js";

const listeners = new Set();
export const state = { project: null, step: "add", busy: false, remote: false };

export function subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); }
function emit(reason) { for (const fn of listeners) fn(state, reason); }

export function setProject(project, reason = "load") {
  state.project = project;
  emit(reason);
}

export function setStep(step) {
  state.step = step;
  emit("step");
}

export async function reloadProject() {
  try {
    const project = await api.get("/api/project?if_open=1");
    setProject(project, project ? "reload" : "closed");
  } catch {
    setProject(null, "closed");
  }
}

let queue = Promise.resolve();
let waiting = 0;
// The status bar shows "Saving" while an edit is on its way. Extensions only see project changes.
export const saveStatus = { saving: false, onChange: null };
function countSave(step) {
  waiting += step;
  if (saveStatus.saving === waiting > 0) return;
  saveStatus.saving = waiting > 0;
  saveStatus.onChange?.();
}
export function editsSettled() { return queue; }

// POST an edit with the current revision. A stale revision reloads the project and says so.
export function edit(url, body = {}) {
  const run = async () => {
    if (!state.project) return null;
    try {
      const project = await api.post(url, { ...body, revision: state.project.revision });
      setProject(project, "edit");
      return project;
    } catch (err) {
      if (isStale(err)) {
        await reloadProject();
        toast("Updated from another tab");
      } else {
        toast(err.message, "error");
      }
      return null;
    }
  };
  countSave(1);
  queue = queue.then(run, run).finally(() => countSave(-1));
  return queue;
}
