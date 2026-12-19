// Step 4: export. One button; two options; then "Open folder" and "Play".
import { api, waitForJob } from "./api.js";
import { h, button, clear, fmtTime, toast } from "./dom.js";
import { flushAll } from "./extensions.js";
import { state } from "./state.js";

function toggle(label, hint, on) {
  const sw = h("button", { type: "button", role: "switch", class: "switch", "aria-checked": String(on) },
    h("span", { class: "switch-track" }, h("span", { class: "switch-knob" })),
    h("span", { class: "switch-label" }, h("span", { text: label }), h("span", { class: "muted", text: hint })));
  sw.addEventListener("click", () => sw.setAttribute("aria-checked", String(sw.getAttribute("aria-checked") !== "true")));
  return sw;
}

export function renderExport(root, { onBack }) {
  clear(root);
  const p = state.project;
  const card = h("section", { class: "export card", "aria-labelledby": "exp-h" }, h("h1", { id: "exp-h", text: "Export" }));
  root.append(card);
  if (!p) return;
  if (p.media.kind !== "video") {
    card.append(h("p", { class: "lead", text: "Attach the video first. Your edits are already saved." }),
      button("Back to review", { kind: "primary", icon: "film", onclick: onBack }));
    return;
  }
  const s = p.summary || {};
  const voice = toggle("Enhance voice", "Clearer, louder speech", true);
  const srt = toggle("Include captions file (.srt)", "For YouTube and Instagram", true);
  const go = button("Export video", { kind: "primary", icon: "download", cls: "btn-wide", id: "export-go" });
  const fill = h("div", { class: "progress-fill" });
  const bar = h("div", { class: "progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100", hidden: true }, fill);
  const step = h("p", { class: "progress-step", "aria-live": "polite" });
  const done = h("div", { class: "export-done", hidden: true });
  card.append(
    h("p", { class: "lead" }, `${p.name}: `, h("strong", { text: fmtTime(s.edited_duration) }), ` (from ${fmtTime(s.raw_duration)})`),
    h("div", { class: "options" }, voice, srt,
      h("p", { class: "quality" }, h("span", { text: "Quality" }), h("span", { class: "muted", text: "Same as original" }))),
    go, bar, step, done);

  const extras = new Map();
  go.disabled = true;
  api.get("/api/export/options").then(options => {
    for (const option of options) {
      if (!option.available) continue;
      const control = toggle(option.label, "Save an additional file", option.default);
      extras.set(option.key, { control, label: option.label });
      card.querySelector(".quality").before(control);
    }
    go.disabled = false;
  }).catch(() => {
    step.textContent = "Could not load export options. Reopen Export to retry.";
  });

  go.addEventListener("click", async () => {
    go.disabled = true;
    done.hidden = true;
    bar.hidden = false;
    bar.classList.add("is-active");
    try {
      await flushAll();
      const { job_id } = await api.post("/api/export", {
        revision: state.project.revision,
        options: Object.fromEntries(Array.from(extras, ([key, { control }]) =>
          [key, control.getAttribute("aria-checked") === "true"])),
        enhance_voice: voice.getAttribute("aria-checked") === "true",
        srt: srt.getAttribute("aria-checked") === "true",
      });
      const result = await waitForJob(job_id, (job) => {
        fill.style.width = `${Math.round(job.progress * 100)}%`;
        step.textContent = job.step || "";
      }, 600);
      bar.classList.remove("is-active");
      step.textContent = `Saved ${result.filename}${result.has_srt ? " and its captions file" : ""}.`;
      const video = h("video", { class: "export-video", controls: true, preload: "metadata", hidden: true });
      done.replaceChildren(
        button("Open folder", { kind: "primary", icon: "folder", onclick: () => api.post(`/api/exports/${result.export_id}/reveal`).catch((e) => toast(e.message, "error")) }),
        button("Play", { icon: "play", onclick: () => { video.src = `/api/exports/${result.export_id}/file`; video.hidden = false; video.play().catch(() => {}); } }),
        video);
      for (const file of result.outputs || []) {
        done.append(h("a", { href: `/api/exports/${file.export_id}/file`, download: file.filename,
          text: `Download ${file.filename}` }));
      }
      for (const error of result.option_errors || []) {
        done.append(h("p", { role: "alert", text: `${extras.get(error.key)?.label || error.key}: ${error.message}` }));
      }
      done.hidden = false;
      go.querySelector("span").textContent = "Export again";
    } catch (err) {
      bar.classList.remove("is-active");
      step.textContent = "";
      toast(err.message, "error");
    }
    go.disabled = false;
  });
}
