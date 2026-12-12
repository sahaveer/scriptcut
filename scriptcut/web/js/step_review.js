// Step 3: review. Transcript on the left, the edited preview on the right.
import { api, uploadFile, waitForJob } from "./api.js";
import { h, button, clear, fmtPrecise, toast } from "./dom.js";
import { state, edit, reloadProject } from "./state.js";
import { createTranscript } from "./transcript.js";
import { createPlayer } from "./player.js";

const PACING = [["tight", "Tight"], ["natural", "Natural"], ["relaxed", "Relaxed"]];
const PRESETS = [["bold_pop", "Bold Pop"], ["clean", "Clean"], ["neon", "Neon"], ["bilingual", "Bilingual"]];

export function renderReview(root, { onExport }) {
  clear(root);
  const sugToggle = h("button", { type: "button", class: "btn btn-secondary sug-toggle", "aria-expanded": "false", "aria-controls": "sug-panel" });
  const sugPanel = h("div", { id: "sug-panel", class: "sug-panel", hidden: true });
  const pacing = h("div", { class: "segmented", role: "radiogroup", "aria-label": "Pacing" });
  for (const [key, label] of PACING) {
    const b = h("button", { type: "button", role: "radio", class: "seg", "data-pacing": key, text: label });
    b.addEventListener("click", () => {
      if (b.getAttribute("aria-checked") === "true") return;
      edit("/api/edit/pacing", { level: key }).then((p) => p && toast(`Pacing: ${label}`));
    });
    pacing.append(b);
  }
  const top = h("div", { class: "review-top" }, sugToggle,
    h("div", { class: "pacing" }, h("span", { class: "muted", id: "pacing-l", text: "Pacing" }), pacing));
  pacing.setAttribute("aria-labelledby", "pacing-l");

  const transcriptPane = h("div", { class: "transcript-pane", "aria-label": "Transcript" });
  const playerBox = h("div", { class: "player" });
  const undoBtn = button("Undo", { icon: "undo", title: "Undo (Ctrl+Z)" });
  const redoBtn = button("Redo", { icon: "redo", title: "Redo (Ctrl+Y)" });
  const saved = h("p", { class: "time-saved", id: "time-saved", "aria-live": "polite" });
  const capSwitch = h("button", { type: "button", role: "switch", class: "switch", "aria-checked": "false", id: "captions-switch" },
    h("span", { class: "switch-track" }, h("span", { class: "switch-knob" })), h("span", { text: "Captions" }));
  const tiles = h("div", { class: "tiles", role: "radiogroup", "aria-label": "Caption style", hidden: true });
  for (const [key, label] of PRESETS) {
    const t = h("button", { type: "button", role: "radio", class: `tile tile-${key}`, "data-preset": key },
      h("span", { class: "tile-sample", text: "Aa" }), h("span", { class: "tile-name", text: label }));
    t.addEventListener("click", () => edit("/api/captions", { enabled: true, preset: key }));
    tiles.append(t);
  }
  const attach = h("div", { class: "notice", hidden: true });
  const next = button("Continue to export", { kind: "primary", cls: "btn-wide", onclick: () => onExport() });
  const side = h("aside", { class: "preview-pane" },
    playerBox,
    h("div", { class: "edit-row" }, undoBtn, redoBtn, saved),
    h("div", { class: "captions-row" }, capSwitch, tiles),
    attach, next);
  root.append(h("section", { class: "review" }, top, sugPanel, h("div", { class: "review-grid" }, transcriptPane, side)));

  const transcript = createTranscript(transcriptPane, {
    onCut: (ids, cut) => edit("/api/edit/cut", { word_ids: ids, cut }),
    onPause: (index, cut) => edit("/api/edit/pause", { pause_index: index, cut }),
    onSeek: (t, play) => player.seekRaw(t, play),
    onFixWord: (id, text) => edit("/api/edit/word_text", { word_id: id, text }),
  });
  const player = createPlayer(playerBox, { onTime: (t) => transcript.setTime(t) });

  undoBtn.addEventListener("click", () => edit("/api/undo"));
  redoBtn.addEventListener("click", () => edit("/api/redo"));
  capSwitch.addEventListener("click", () => {
    const on = capSwitch.getAttribute("aria-checked") !== "true";
    edit("/api/captions", { enabled: on, preset: state.project.captions.preset });
  });
  sugToggle.addEventListener("click", () => {
    const open = sugPanel.hidden;
    sugPanel.hidden = !open;
    sugToggle.setAttribute("aria-expanded", String(open));
  });

  function renderSuggestions(p) {
    const list = p.suggestions || [];
    sugToggle.replaceChildren();
    sugToggle.insertAdjacentHTML("afterbegin", '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/></svg>');
    sugToggle.append(h("span", { text: list.length ? `AI suggestions (${list.length})` : "No repeated takes found" }));
    sugToggle.disabled = !list.length;
    if (!list.length) { sugPanel.hidden = true; sugToggle.setAttribute("aria-expanded", "false"); }
    clear(sugPanel);
    for (const s of list) {
      sugPanel.append(h("div", { class: "sug", "data-sug": s.id },
        h("p", { class: "sug-text", text: `“${s.text}”` }),
        h("p", { class: "muted", text: s.reason }),
        h("div", { class: "sug-actions" },
          button("Listen", { icon: "headphones", onclick: () => player.seekRaw(Math.max(0, s.start - 0.3), true) }),
          button("Accept", { kind: "primary", icon: "check", onclick: () => edit(`/api/suggestions/${s.id}/accept`).then((r) => r && toast("Cut the repeated take")) }),
          button("Dismiss", { kind: "ghost", onclick: () => edit(`/api/suggestions/${s.id}/dismiss`) }))));
    }
  }

  function renderAttach(p) {
    attach.hidden = !p.media.can_attach;
    if (attach.hidden || attach.dataset.busy) return;
    const input = h("input", { type: "file", class: "visually-hidden", id: "attach-input",
      accept: ".mp4,.mov,.m4v,.mkv,.webm,.avi", "aria-label": "Choose the matching video" });
    const label = h("label", { for: "attach-input", class: "btn btn-secondary", tabindex: "0", role: "button" });
    label.insertAdjacentHTML("afterbegin", '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7 3v18M17 3v18M3 8h4M3 16h4M17 8h4M17 16h4"/></svg>');
    label.append(h("span", { text: "Attach video" }));
    label.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });
    const status = h("p", { class: "muted", "aria-live": "polite" });
    input.addEventListener("change", async () => {
      const file = input.files[0];
      if (!file) return;
      attach.dataset.busy = "1";
      label.classList.add("is-disabled");
      try {
        const uploadId = await uploadFile(file, (f) => { status.textContent = `Uploading ${Math.round(f * 100)}%`; });
        const { job_id } = await api.post(`/api/projects/${state.project.project_id}/attach/${uploadId}`);
        await waitForJob(job_id, (job) => { status.textContent = job.step; });
        delete attach.dataset.busy;
        await reloadProject();
        toast("Video attached. All your edits are kept.");
      } catch (err) {
        delete attach.dataset.busy;
        label.classList.remove("is-disabled");
        status.textContent = "";
        toast(err.message, "error");
        input.value = "";
      }
    });
    attach.replaceChildren(
      h("p", { class: "notice-title", text: "Add the matching video when you're on your computer." }),
      h("p", { class: "muted", text: "Your cuts stay exactly as they are." }),
      label, input, status);
  }

  function update(p) {
    if (!p) return;
    transcript.render(p);
    player.load(p);
    renderSuggestions(p);
    renderAttach(p);
    undoBtn.disabled = !p.can_undo;
    redoBtn.disabled = !p.can_redo;
    const s = p.summary || {};
    saved.replaceChildren(h("span", { class: "muted", text: "Cut " }),
      h("strong", { text: `${fmtPrecise(s.raw_duration)} → ${fmtPrecise(s.edited_duration, s.raw_duration)}` }));
    pacing.querySelectorAll(".seg").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.pacing === p.pacing)));
    capSwitch.setAttribute("aria-checked", String(p.captions.enabled));
    tiles.hidden = !p.captions.enabled;
    tiles.querySelectorAll(".tile").forEach((t) => t.setAttribute("aria-checked", String(t.dataset.preset === p.captions.preset)));
    next.disabled = !(p.keep_segments || []).length;
  }

  update(state.project);
  return {
    update,
    player,
    transcript,
  };
}
