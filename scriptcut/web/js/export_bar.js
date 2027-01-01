// The running export, followed on every screen and after a refresh. The Export screen shows it in full.
import { api } from "./api.js";
import { h, button, clear, toast } from "./dom.js";
import { state, subscribe } from "./state.js";

const listeners = new Set();
const bar = document.getElementById("export-bar");
export const exporting = { now: null };  // {job_id, project_id, name, job}
let timer = null, painted = "", fill = null, step = null;

export const isRunning = () => ["queued", "running"].includes(exporting.now?.job.state);

export function onExport(fn) { listeners.add(fn); return () => listeners.delete(fn); }

export async function refreshExport() {
  clearTimeout(timer);
  try { exporting.now = await api.get("/api/export/current"); } catch { /* the next check may work */ }
  paint();
  for (const fn of listeners) fn(exporting.now);
  if (isRunning()) timer = setTimeout(refreshExport, 700);
}

export async function dismissExport() {
  exporting.now = null;
  paint();
  await api.post("/api/export/current/dismiss").catch(() => {});
}

// What to do with a finished file: open its folder on the PC, download it on another device.
export function fileAction(result, kind = "secondary") {
  if (state.remote) return h("a", { class: `btn btn-${kind}`, href: `/api/exports/${result.export_id}/file`, download: result.filename, icon: "download" }, "Download");
  return button("Open folder", { kind, icon: "folder",
    onclick: () => api.post(`/api/exports/${result.export_id}/reveal`).catch((e) => toast(e.message, "error")) });
}

function paint() {
  const now = exporting.now;
  const shownInFull = state.step === "export" && state.project?.project_id === now?.project_id;
  bar.hidden = !now || shownInFull || state.step === "setup";
  if (bar.hidden) { painted = ""; return; }
  const { job } = now, key = `${now.job_id} ${isRunning() ? "run" : job.state}`;
  if (key !== painted) {  // rebuilt only when the state changes, so focus and screen readers stay calm
    painted = key;
    clear(bar);
    const text = isRunning() ? `Exporting ${now.name}` : job.state === "done" ? `Saved ${job.result.filename}` : `Export of ${now.name} failed. ${job.error}`;
    bar.classList.toggle("is-error", job.state === "error");
    bar.append(h("p", { class: "export-bar-text", role: "status", text }));
    if (isRunning()) {
      fill = h("div", { class: "progress-fill" });
      step = h("span", { class: "muted" });
      bar.append(h("div", { class: "progress is-active", role: "progressbar", "aria-label": "Export progress", "aria-valuemin": "0", "aria-valuemax": "100" }, fill), step);
    } else {
      if (job.state === "done") bar.append(fileAction(job.result));
      bar.append(button("Dismiss", { kind: "ghost", onclick: dismissExport }));
    }
  }
  if (isRunning()) {
    const pct = Math.round(job.progress * 100);
    fill.style.width = `${pct}%`;
    fill.parentNode.setAttribute("aria-valuenow", String(pct));
    step.textContent = `${pct}%`;
  }
}

subscribe((_, reason) => { if (reason === "step" || reason === "load") paint(); });
