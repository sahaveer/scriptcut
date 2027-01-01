// Step 4: export. An MP4 or a lossless master, two sound choices, then "Open folder" and "Play".
import { api, waitForJob } from "./api.js";
import { h, button, clear, fmtTime, toast } from "./dom.js";
import { exporting, isRunning, onExport, refreshExport, dismissExport, fileAction } from "./export_bar.js";
import { flushAll } from "./extensions.js";
import { state } from "./state.js";

const isOn = (sw) => sw.getAttribute("aria-checked") === "true";
const set = (sw, on) => sw.setAttribute("aria-checked", String(on));

const ENHANCE = "Makes your voice fuller, clearer and louder. Echo and noise stay";
const CLEAN = "Removes echo and background noise, then makes your voice clearer and louder. Takes longer";

function toggle(label, hint, on, onChange, note = "") {
  const sw = h("button", { type: "button", role: "switch", class: "switch", "aria-checked": String(on), title: hint },
    h("span", { class: "switch-track" }, h("span", { class: "switch-knob" })),
    h("span", { class: "switch-label" }, h("span", { text: label }), note && h("span", { class: "muted", text: note })));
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
  for (const [value, label, hint] of [[false, "MP4", "Ready to post or to keep editing"],
    [true, "Lossless master", "Every kept frame and sound sample as recorded, in a large MKV file for other editors"]]) {
    format.append(h("button", { type: "button", role: "radio", class: "seg", "data-lossless": String(value), "aria-checked": String(value === lossless), text: label, title: hint,
      onclick: () => { lossless = value; paint(); checkSpace(); } }));
  }
  const shapeWarning = h("p", { class: "muted", role: "status", text: "Your frame shape is not used in a lossless master.", hidden: true });
  const voice = toggle("Enhance voice", ENHANCE, true, (on) => { if (on) { set(clean, false); checkSpace(); } }, "For a good mic in a quiet room");
  const clean = toggle("Clean voice", CLEAN, false, (on) => { if (on) set(voice, false); checkSpace(); }, "For echo, fan or street noise");
  const cleanSetup = h("div", { class: "clean-setup", hidden: true });
  const srt = toggle("Include captions file (.srt)", "For YouTube and Instagram", true);
  const quality = h("p", { class: "quality" }, h("span", { text: "Quality" }), h("span", { class: "muted", text: "Same as original" }));
  const place = h("span", { class: "muted save-path" });
  const change = button("Change", { title: "Choose where exports are saved. ScriptCut remembers it", onclick: () => setFolder("choose") });
  const usual = button("Reset", { kind: "ghost", title: "Save to ScriptCut's own exports folder again", onclick: () => setFolder("reset") });
  const saveTo = h("div", { class: "save-to", hidden: true }, h("span", { text: "Save to" }), place, change, usual);
  const space = h("p", { class: "muted export-space", "aria-live": "polite" });
  const go = button("Export video", { kind: "primary", icon: "download", cls: "btn-wide", id: "export-go" });
  const fill = h("div", { class: "progress-fill" });
  const bar = h("div", { class: "progress", role: "progressbar", "aria-label": "Export progress", "aria-valuemin": "0", "aria-valuemax": "100", hidden: true }, fill);
  const step = h("p", { class: "progress-step", "aria-live": "polite" });
  const away = h("div", { class: "export-away", hidden: true },
    button("Back to Proofread", { icon: "text", title: "The export goes on while you work", onclick: onBack }), button("Open another project", { icon: "folder", onclick: onProjects }));
  const done = h("div", { class: "export-done", hidden: true });
  const extrasBox = h("div", { class: "extras" });
  card.append(
    h("p", { class: "lead" }, `${p.name}: `, h("strong", { text: fmtTime(s.edited_duration) }), ` (from ${fmtTime(s.raw_duration)})`),
    h("div", { class: "export-format" }, format, shapeWarning),
    h("div", { class: "options" }, voice, clean, cleanSetup, srt, extrasBox, quality),
    saveTo, space, go, bar, step, away, done);

  const extras = new Map();
  // Start with the choices of the last export, unless a switch was touched already.
  let touched = false;
  for (const sw of [voice, clean, srt]) sw.addEventListener("click", () => { touched = true; });
  const remembered = api.get("/api/export/settings").catch(() => ({}));
  let voiceTool = false, voiceKnown = false, chosen = null;

  function useChosen() {
    if (chosen !== "voice_df" || !voiceTool) return;
    chosen = null;
    set(clean, true);
    set(voice, false);
    checkSpace();
  }

  function paint() {
    format.querySelectorAll(".seg").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.lossless === String(lossless))));
    shapeWarning.hidden = !lossless || p.frame.shape === "original";
    for (const el of [voice, extrasBox, quality]) el.hidden = lossless;
    clean.hidden = lossless || !voiceTool;
    cleanSetup.hidden = lossless || voiceTool || !voiceKnown;
    go.disabled = !ready || !fits || isRunning();
  }

  function showFolder({ folder, custom }) {
    place.textContent = place.title = folder;
    usual.hidden = !custom;
    saveTo.hidden = false;
  }

  async function setFolder(action) {
    change.disabled = usual.disabled = true;
    try { showFolder(await api.post(`/api/export/folder/${action}`)); checkSpace(); }
    catch (err) { toast(err.message, "error"); }
    change.disabled = usual.disabled = false;
    if (action === "choose" || usual.hidden) change.focus();
  }

  // The folder is on this PC, so another device does not show it.
  if (!state.remote) api.get("/api/export/folder").then(showFolder).catch(() => {});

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
    const status = h("p", { class: "muted", "aria-live": "polite", text: state.remote ? "Install it from ScriptCut on your PC." : `For echo, fan or street noise. ${Math.round(size / 1024 ** 2)} MB, one time` });
    const install = button("Install", { icon: "download", title: "Install Clean voice" });
    install.hidden = !!state.remote;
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
    cleanSetup.replaceChildren(h("div", { title: CLEAN }, h("p", { class: "setup-title", text: "Clean voice" }), status), install);
  }

  // Clean voice is optional: when its status is not known, only its own row is missing.
  api.get("/api/setup/status").then(async ({ voice: tool }) => {
    if (!tool) return;
    voiceKnown = true;
    voiceTool = tool.ok;
    if (!touched) {
      const last = await remembered;
      if (last.srt !== undefined) set(srt, last.srt);
      if (last.enhance !== undefined) set(voice, last.enhance);
      if (last.clean !== undefined) set(clean, last.clean && voiceTool);
    }
    useChosen();
    offerCleanVoice(tool.size);
    paint();
  }).catch(() => {});

  // A sound chosen while proofreading sets the switches once; they can still be changed here.
  api.get("/api/export/voice").then(({ preset }) => {
    chosen = preset;
    if (preset && preset !== "voice_df") {
      voice.querySelector(".switch-label span").textContent = `Enhance voice (${preset === "voice_natural" ? "natural" : "punchy"})`;
    }
    useChosen();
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
      step.textContent = `${pct}% ${now.job.step || ""}`;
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
