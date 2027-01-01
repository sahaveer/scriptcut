// Step 2: upload, then the AI first cut with plain progress steps. Moves on to Review by itself.
import { uploadFile, api, waitForJob } from "./api.js";
import { setProject } from "./state.js";
import { h, button, clear } from "./dom.js";

const STEPS = ["Copying into ScriptCut", "Listening to your audio", "Finding pauses", "Looking for repeated takes", "Preparing preview"];
const COPY = 0.1;  // share of the bar: speech takes most of the time

// Upload one more recording and put it at the end of the open project.
export async function addClip(projectId, file, onUpdate) {
  const uploadId = await uploadFile(file, (f) => onUpdate(f * COPY, STEPS[0]));
  const { job_id } = await api.post(`/api/projects/${projectId}/clips/${uploadId}`);
  await waitForJob(job_id, (job) => onUpdate(COPY + job.progress * (1 - COPY), job.step));
}

export function renderProgress(root, { title = "AI first cut", steps = STEPS } = {}) {
  clear(root);
  const fill = h("div", { class: "progress-fill" });
  const which = h("p", { class: "muted", "aria-live": "polite", hidden: true });
  const bar = h("div", { class: "progress is-active", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" }, fill);
  const count = h("p", { class: "progress-count" });
  const began = Date.now();
  let shown = 0;
  const paint = () => {
    const s = Math.floor((Date.now() - began) / 1000);
    count.replaceChildren(h("strong", { text: `${shown}%` }), h("span", { class: "muted", text: `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")} so far` }));
  };
  const clock = setInterval(() => (count.isConnected ? paint() : clearInterval(clock)), 1000);
  const list = h("ol", { class: "steplist" }, ...steps.map((s) => h("li", { text: s })));
  const error = h("div", { class: "error-box", role: "alert", hidden: true });
  root.append(h("section", { class: "progress-card card", "aria-labelledby": "prog-h" },
    h("h1", { id: "prog-h", text: title }), which, h("div", {}, bar, count), list, error));
  paint();

  return {
    set(fraction, stepText) {
      const pct = Math.round(Math.max(0, Math.min(1, fraction)) * 100);
      shown = pct;
      paint();
      fill.style.width = `${pct}%`;
      bar.setAttribute("aria-valuenow", String(pct));
      if (!stepText) return;
      const at = steps.findIndex((s) => stepText.startsWith(s));
      if (at < 0) return;
      [...list.children].forEach((li, i) => {
        li.classList.toggle("is-done", i < at);
        li.classList.toggle("is-now", i === at);
      });
    },
    clip(number, total, name) {
      which.textContent = `Recording ${number} of ${total}: ${name}`;
      which.hidden = total < 2;
    },
    fail(message, onRetry) {
      bar.classList.remove("is-active");
      clearInterval(clock);
      clear(error).append(h("p", { text: message }), button("Try again", { kind: "primary", icon: "restore", onclick: onRetry }));
      error.hidden = false;
    },
  };
}

// Upload + transcribe, then add any further recordings. The project is open when this resolves.
export async function runFirstCut(ui, files, aspect) {
  const [file, ...more] = files;
  ui.clip(1, files.length, file.name);
  // One bar for all recordings, each with its share by size.
  const size = files.reduce((sum, f) => sum + f.size, 0) || 1;
  let before = 0;
  const share = (f, step) => ui.set((before + f * current.size) / size, step);
  let current = file;
  share(0, STEPS[0]);
  const uploadId = await uploadFile(file, (f) => share(f * COPY, STEPS[0]));
  const { job_id } = await api.post(`/api/uploads/${uploadId}/finish`, { ...(aspect && { aspect }), more: more.length > 0 });
  const result = await waitForJob(job_id, (job) => share(COPY + job.progress * (1 - COPY), job.step));
  const id = result.project_id;
  setProject(await api.post(`/api/projects/${id}/open`));
  for (const [i, next] of more.entries()) {
    ui.clip(i + 2, files.length, next.name);
    before += current.size;
    current = next;
    try {
      await addClip(id, next, share);
    } catch (err) {
      throw new Error(`${next.name}: ${err.message} The recordings before it are saved in Projects.`);
    }
  }
  if (more.length) setProject(await api.get("/api/project"));
}
