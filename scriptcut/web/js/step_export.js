// Step 4: export. An MP4 or a lossless master, two sound choices, then "Open folder" and "Play".
import { api, waitForJob } from "./api.js";
import { h, button, clear, fmtTime, toast } from "./dom.js";
import { exporting, isRunning, onExport, refreshExport, dismissExport, fileAction } from "./export_bar.js";
import { flushAll } from "./extensions.js";
import { state } from "./state.js";

const isOn = (sw) => sw.getAttribute("aria-checked") === "true";
const set = (sw, on) => sw.setAttribute("aria-checked", String(on));

function toggle(label, hint, on, onChange) {
  const sw = h("button", { type: "button", role: "switch", class: "switch", "aria-checked": String(on) },
    h("span", { class: "switch-track" }, h("span", { class: "switch-knob" })),
    h("span", { class: "switch-label" }, h("span", { text: label }), h("span", { class: "muted", text: hint })));
  sw.addEventListener("click", () => { set(sw, !isOn(sw)); onChange?.(isOn(sw)); });
  return sw;
}

let stopFollowing = null;

export function renderExport(root, { onBack, onProjects }) {
  stopFollowing?.();
  stopFollowing = null;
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
  let lossless = false, ready = false, fits = true;

  const format = h("div", { class: "segmented", role: "radiogroup", "aria-label": "File type" });
  for (const [value, label] of [[false, "MP4"], [true, "Lossless master"]]) {
    format.append(h("button", { type: "button", role: "radio", class: "seg", "data-lossless": String(value), "aria-checked": String(value === lossless), text: label,
      onclick: () => { lossless = value; paint(); checkSpace(); } }));
  }
  const formatHint = h("p", { class: "muted" });
  const voice = toggle("Enhance voice", "Clearer, louder speech", true, (on) => { if (on) { set(clean, false); checkSpace(); } });
  const clean = toggle("Clean voice", "Removes echo and room noise", false, (on) => { if (on) set(voice, false); checkSpace(); });
  const cleanSetup = h("div", { class: "clean-setup", hidden: true });
  const srt = toggle("Include captions file (.srt)", "For YouTube and Instagram", true);
  const quality = h("p", { class: "quality" }, h("span", { text: "Quality" }), h("span", { class: "muted", text: "Same as original" }));
  const space = h("p", { class: "muted export-space", "aria-live": "polite" });
  const go = button("Export video", { kind: "primary", icon: "download", cls: "btn-wide", id: "export-go" });
  const fill = h("div", { class: "progress-fill" });
  const bar = h("div", { class: "progress", role: "progressbar", "aria-label": "Export progress", "aria-valuemin": "0", "aria-valuemax": "100", hidden: true }, fill);
  const step = h("p", { class: "progress-step", "aria-live": "polite" });
  const away = h("div", { class: "export-away", hidden: true },
    h("p", { class: "muted", text: "You can keep working. The export goes on and shows at the bottom of the page." }),
    button("Back to Proofread", { icon: "text", onclick: onBack }), button("Open another project", { icon: "folder", onclick: onProjects }));
  const done = h("div", { class: "export-done", hidden: true });
  const extrasBox = h("div", { class: "extras" });
  card.append(
    h("p", { class: "lead" }, `${p.name}: `, h("strong", { text: fmtTime(s.edited_duration) }), ` (from ${fmtTime(s.raw_duration)})`),
    h("div", { class: "export-format" }, format, formatHint),
    h("div", { class: "options" }, voice, clean, cleanSetup, srt, extrasBox, quality),
    space, go, bar, step, away, done);

  const extras = new Map();
  let voiceTool = false, voiceKnown = false;

  function paint() {
    format.querySelectorAll(".seg").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.lossless === String(lossless))));
    formatHint.textContent = !lossless ? "Ready to post or to keep editing."
      : `Every kept frame and sound sample as recorded, in a large MKV file for other editors.${p.frame.shape === "original" ? "" : " Your frame shape is not used."}`;
    for (const el of [voice, extrasBox, quality]) el.hidden = lossless;
    clean.hidden = lossless || !voiceTool;
    cleanSetup.hidden = lossless || voiceTool || !voiceKnown;
    go.disabled = !ready || !fits || isRunning();
  }

  let asked = 0;
  async function checkSpace() {
    const mine = ++asked;
    try {
      const r = await api.get(`/api/export/space?lossless=${lossless}&clean=${!lossless && isOn(clean)}`);
      if (mine !== asked) return;
      fits = r.fits;
      space.textContent = r.message;
      space.classList.toggle("error-text", !fits);
    } catch { fits = true; space.textContent = ""; }
    paint();
  }

  function offerCleanVoice(size) {
    const status = h("p", { class: "muted", "aria-live": "polite", text: state.phone ? "Install it from ScriptCut on your PC." : `A free tool, downloaded once (${Math.round(size / 1024 ** 2)} MB).` });
    const install = button("Install", { icon: "download", title: "Install Clean voice" });
    install.hidden = !!state.phone;
    install.addEventListener("click", async () => {
      install.disabled = true;
      try {
        const { job_id } = await api.post("/api/setup/install", { components: ["voice"] });
        await waitForJob(job_id, (job) => { status.textContent = `${job.step} ${Math.round(job.progress * 100)}%`; });
        voiceTool = true;
        set(clean, true);
        set(voice, false);
        checkSpace();
        clean.focus();
      } catch (err) { status.textContent = err.message; install.disabled = false; }
    });
    cleanSetup.replaceChildren(h("div", {}, h("p", { class: "setup-title", text: "Clean voice" }), h("p", { class: "muted", text: "Removes echo and room noise" }), status), install);
  }

  // Clean voice is optional: when its status is not known, only its own row is missing.
  api.get("/api/setup/status").then(({ voice: tool }) => {
    if (!tool) return;
    voiceKnown = true;
    voiceTool = tool.ok;
    offerCleanVoice(tool.size);
    paint();
  }).catch(() => {});

  api.get("/api/export/options").then((options) => {
    for (const option of options) {
      if (!option.available) continue;
      const control = toggle(option.label, "Save an additional file", option.default);
      extras.set(option.key, { control, label: option.label });
      extrasBox.append(control);
    }
    ready = true;
    paint();
  }).catch(() => {
    step.textContent = "Could not load export options. Reopen Export to retry.";
  });

  function showResult(result) {
    step.textContent = `Saved ${result.filename}${result.has_srt ? " and its captions file" : ""}.`;
    const video = h("video", { class: "export-video", controls: true, preload: "metadata", hidden: true });
    done.replaceChildren(fileAction(result, "primary"));
    if (!result.lossless) {  // browsers can't play the lossless file
      done.append(button("Play", { icon: "play", onclick: () => { video.src = `/api/exports/${result.export_id}/file`; video.hidden = false; video.play().catch(() => {}); } }), video);
    }
    for (const file of result.outputs || []) {
      done.append(h("a", { href: `/api/exports/${file.export_id}/file`, download: file.filename, text: `Download ${file.filename}` }));
    }
    for (const error of result.option_errors || []) {
      done.append(h("p", { role: "alert", text: `${extras.get(error.key)?.label || error.key}: ${error.message}` }));
    }
    done.hidden = false;
    go.querySelector("span").textContent = "Export again";
  }

  // Follow the shared export while this screen is open.
  let following = null;
  function follow(now) {
    if (!card.isConnected) { stopFollowing?.(); stopFollowing = null; return; }
    const mine = now?.project_id === p.project_id;
    if (isRunning() && !mine) step.textContent = `Exporting ${now.name}. You can export this project when it has finished.`;
    else if (isRunning()) {
      following = now.job_id;
      done.hidden = true;
      bar.hidden = away.hidden = false;
      bar.classList.add("is-active");
      const pct = Math.round(now.job.progress * 100);
      fill.style.width = `${pct}%`;
      bar.setAttribute("aria-valuenow", String(pct));
      step.textContent = now.job.step || "";
    } else if (mine && now.job_id === following || mine && following === null) {
      following = "";
      bar.classList.remove("is-active");
      away.hidden = bar.hidden = true;
      if (now.job.state === "done") showResult(now.job.result);
      else { step.textContent = ""; toast(now.job.error, "error"); }
      dismissExport();
      checkSpace();
    } else if (!mine && following !== "") step.textContent = "";
    paint();
  }
  stopFollowing = onExport(follow);

  go.addEventListener("click", async () => {
    go.disabled = true;
    done.hidden = true;
    step.textContent = "Starting";
    try {
      await flushAll();
      const { job_id } = await api.post("/api/export", {
        revision: state.project.revision,
        options: Object.fromEntries(Array.from(extras, ([key, { control }]) => [key, isOn(control)])),
        enhance_voice: isOn(voice), clean_voice: !lossless && voiceTool && isOn(clean), lossless, srt: isOn(srt),
      });
      following = job_id;
      await refreshExport();
    } catch (err) {
      step.textContent = "";
      toast(err.message, "error");
      paint();
    }
  });

  paint();
  checkSpace();
  if (exporting.now) follow(exporting.now);
}
