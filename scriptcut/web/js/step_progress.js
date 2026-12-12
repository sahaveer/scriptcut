// Step 2: upload, then the AI first cut with plain progress steps. Moves on to Review by itself.
import { uploadFile, api, waitForJob } from "./api.js";
import { h, button, clear } from "./dom.js";

const STEPS = ["Uploading", "Listening to your audio", "Finding pauses", "Looking for repeated takes"];

export function renderProgress(root, { title = "AI first cut", steps = STEPS } = {}) {
  clear(root);
  const fill = h("div", { class: "progress-fill" });
  const bar = h("div", { class: "progress is-active", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" }, fill);
  const list = h("ol", { class: "steplist" }, ...steps.map((s) => h("li", { text: s })));
  const error = h("div", { class: "error-box", role: "alert", hidden: true });
  root.append(h("section", { class: "progress-card card", "aria-labelledby": "prog-h" },
    h("h1", { id: "prog-h", text: title }), bar, list, error));

  return {
    set(fraction, stepText) {
      const pct = Math.round(Math.max(0, Math.min(1, fraction)) * 100);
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
    fail(message, onRetry) {
      bar.classList.remove("is-active");
      clear(error).append(h("p", { text: message }), button("Try again", { kind: "primary", icon: "restore", onclick: onRetry }));
      error.hidden = false;
    },
  };
}

// Upload + transcribe. Resolves with the new project id.
export async function runFirstCut(ui, file, aspect) {
  ui.set(0, "Uploading");
  const uploadId = await uploadFile(file, (f) => ui.set(f * 0.25, "Uploading"));
  const { job_id } = await api.post(`/api/uploads/${uploadId}/finish`, aspect ? { aspect } : {});
  const result = await waitForJob(job_id, (job) => ui.set(0.25 + job.progress * 0.75, job.step));
  return result.project_id;
}
