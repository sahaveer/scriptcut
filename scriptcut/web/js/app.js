// Setup gate, core workflow and optional steps.
import { passGate, loadExtensions, orderedSteps, setExtensionStep, updateExtension, flushAll, releaseStep } from "./extensions.js";
import { createPlayer } from "./player.js";
import { api } from "./api.js";
import { h, button, clear, fmtPrecise, toast } from "./dom.js";
import { state, subscribe, setProject, setStep, edit, reloadProject, saveStatus } from "./state.js";
import { renderSetup } from "./setup.js";
import { renderAdd } from "./step_add.js";
import { renderProgress, runFirstCut } from "./step_progress.js";
import { renderReview } from "./step_review.js";
import { renderExport } from "./step_export.js";
import { refreshExport } from "./export_bar.js";
import { setupPhone } from "./phone.js";

let STEPS = [["add", "Add"], ["progress", "AI first cut"], ["review", "Review"], ["export", "Export"]];
const main = document.getElementById("app");
const stepper = document.getElementById("stepper");
const rail = document.getElementById("rail");
const stage = document.getElementById("stage");
const exportSlot = document.getElementById("export-slot");
const statusbar = document.getElementById("statusbar");
// How the steps appear in the frame. The first cut runs inside Projects, Export sits in the header.
const RAIL = { add: ["Projects", "folder"], review: ["Proofread", "text"] };
let review = null;
let switching = false;
const extraSteps = new Map();
const modelButton = document.getElementById("speech-model-btn");
const modelPanel = h("div", { id: "model-panel", hidden: true });
main.after(modelPanel);
let managingModels = false;

function closeModels() {
  managingModels = false;
  modelPanel.hidden = true;
  clear(modelPanel);
  main.hidden = false;
  stepper.inert = exportSlot.inert = false;
  modelButton.removeAttribute("aria-current");
  paintStepper();
  modelButton.disabled = false;
  modelButton.focus();
}

modelButton.addEventListener("click", async () => {
  if (managingModels) return closeModels();
  modelButton.disabled = true;
  try {
    const status = await api.get("/api/setup/status");
    managingModels = true;
    main.hidden = true;
    stepper.inert = exportSlot.inert = true;
    stepper.querySelector("[aria-current]")?.removeAttribute("aria-current");
    modelButton.setAttribute("aria-current", "page");
    stage.scrollTop = 0;
    modelPanel.hidden = false;
    renderSetup(modelPanel, status, closeModels, { manage: true });
    modelPanel.querySelector("h1").setAttribute("tabindex", "-1");
    modelPanel.querySelector("h1").focus();
  } catch (err) { toast(err.message, "error"); }
  finally { if (!managingModels) modelButton.disabled = false; }
});

const canExport = () => !!state.project?.keep_segments?.length;

function paintStepper() {
  clear(stepper);
  clear(exportSlot);
  rail.hidden = stepper.hidden = state.step === "setup";
  if (stepper.hidden) return paintStatus();
  const shown = state.step === "progress" ? "add" : state.step;
  for (const [key, label] of STEPS) {
    if (key === "progress") continue;
    // Locked while the first cut runs: it opens Proofread by itself and can't be cancelled.
    const reachable = state.step !== "progress" && (key === "add" || (key === "export" ? canExport() : state.project));
    const current = key === shown;
    const [text, ic] = key === "export" ? ["Export", "download"] : RAIL[key] || [label, "panel"];
    const b = h("button", { type: "button", class: key === "export" ? "btn btn-primary step-export" : "step", "data-step": key,
      "aria-current": current ? "page" : null, disabled: !reachable || current, icon: ic },
      h("span", { class: "step-label", text }));
    b.addEventListener("click", () => go(key));
    if (key === "export") exportSlot.append(b);
    else stepper.append(h("li", {}, b));
  }
  paintStatus();
}

function paintStatus() {
  const p = state.project;
  statusbar.hidden = !p || state.step === "setup" || state.step === "progress";
  if (statusbar.hidden) return;
  const s = p.summary || {};
  const cut = p.words.filter((w) => w.is_deleted).length;
  const clips = (p.keep_segments || []).length;
  statusbar.replaceChildren(
    h("span", { class: `save-state ${saveStatus.saving ? "is-saving" : ""}`, text: saveStatus.saving ? "Saving" : "Saved" }),
    h("span", {}, "Orig ", h("b", { text: fmtPrecise(s.raw_duration) }), " → Cut ", h("b", { class: "cut-time", text: fmtPrecise(s.edited_duration, s.raw_duration) })),
    h("span", {}, "Words cut ", h("b", { text: `${cut} / ${p.words.length}` })),
    h("span", { class: "clips", text: `${clips} kept ${clips === 1 ? "clip" : "clips"}` }));
  const exportButton = exportSlot.querySelector("button");
  if (exportButton) exportButton.disabled = state.step === "export" || !canExport();
}
saveStatus.onChange = paintStatus;

async function go(step) {
  if (switching || !STEPS.some(([key]) => key === step)) return;
  switching = true;
  try {
    await flushAll();
    releaseStep();
    review = null;
    await showStep(step);
  } catch (err) {
    toast(err.message || "Could not switch steps.", "error");
  } finally {
    switching = false;
  }
}

async function showStep(step) {
  setStep(step);
  main.dataset.view = step;
  paintStepper();
  if (step === "add") renderAdd(main, { onStart: start, onOpen: openProject });
  else if (step === "review") review = renderReview(main, { onExport: () => go("export") });
  else if (step === "export") renderExport(main, { onBack: () => go("review"), onProjects: () => go("add") });
  else if (extraSteps.has(step)) {
    clear(main);
    const ctx = {api, state, edit, subscribe, h, toast, player: createPlayer, createPlayer,
      go, setProject, reloadProject};
    try {
      setExtensionStep(await extraSteps.get(step).render(main, ctx));
    } catch (err) {
      main.append(h("p", {role: "alert", text: err.message || "Could not open this step."}));
    }
  }
  main.focus({ preventScroll: true });
  window.scrollTo(0, 0);
  stage.scrollTop = 0;
}

async function openProject(id) {
  try {
    setProject(await api.post(`/api/projects/${id}/open`));
    go("review");
  } catch (err) { toast(err.message, "error"); }
}

async function start(files, aspect) {
  setStep("progress");
  main.dataset.view = "progress";
  paintStepper();
  const ui = renderProgress(main);
  try {
    await runFirstCut(ui, files, aspect);
    await go("review");
  } catch (err) {
    ui.fail(err.message, () => go("add"));
  }
}

subscribe((s, reason) => {
  if (reason === "step") return;
  if (s.project) updateExtension(s.project);
  if (review && s.project) review.update(s.project);
  paintStatus();
  if (reason === "closed") go("add");
});

// ---- keyboard: Space play/pause, Backspace cut, Enter restore, Ctrl+Z undo, Ctrl+Y redo ----
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") return hideHelp();
  if (managingModels || state.step !== "review" || !review) return;
  const tag = (e.target.tagName || "").toLowerCase();
  if (tag === "input" || tag === "textarea" || e.target.isContentEditable) return;
  const ctrl = e.ctrlKey || e.metaKey;
  if (ctrl && !e.shiftKey && e.key.toLowerCase() === "z") { e.preventDefault(); edit("/api/undo"); return; }
  if (ctrl && (e.key.toLowerCase() === "y" || (e.shiftKey && e.key.toLowerCase() === "z"))) { e.preventDefault(); edit("/api/redo"); return; }
  if (ctrl || e.altKey) return;
  const onButton = tag === "button" || e.target.getAttribute("role") === "button";
  if (e.key === " " && !onButton) { e.preventDefault(); review.player.toggle(); return; }
  const selected = review.transcript.selection().length > 0;
  if ((e.key === "Backspace" || e.key === "Delete") && selected) { e.preventDefault(); review.transcript.cutSelection(true); return; }
  if (e.key === "Enter" && selected && !onButton) { e.preventDefault(); review.transcript.cutSelection(false); return; }
  if (e.key === "?") { e.preventDefault(); showHelp(); }
});

// ---- "?" shortcuts ----
const help = document.getElementById("help");
function showHelp() { help.hidden = false; help.querySelector("button").focus(); }
function hideHelp() { help.hidden = true; }
document.getElementById("help-btn").addEventListener("click", () => (help.hidden ? showHelp() : hideHelp()));
help.querySelector("button").addEventListener("click", hideHelp);

async function boot() {
  let status;
  try {
    await passGate(main);
    status = await api.get("/api/setup/status");
  } catch (err) {
    clear(main).append(h("section", { class: "card" }, h("h1", { text: "ScriptCut can't start" }), h("p", { class: "lead", text: err.message })));
    return;
  }
  try { state.phone = (await api.get("/api/session")).phone; } catch { /* the PC layout is a safe default */ }
  const phoneButton = document.getElementById("phone-btn");
  phoneButton.hidden = state.phone;
  setupPhone(phoneButton, document.getElementById("phone-panel"));
  try {
    const {steps, notices} = await loadExtensions();
    STEPS = orderedSteps(STEPS, steps, notices);
    for (const step of steps) extraSteps.set(step.key, step);
    for (const notice of notices) main.before(h("p", {class: "extension-notice", role: "status", text: notice.message}));
  } catch {
    main.before(h("p", {class: "extension-notice", role: "alert", text: "Could not check installed extensions."}));
  }
  if (!status.ready) {
    state.step = main.dataset.view = "setup";
    paintStepper();
    renderSetup(main, status, () => { modelButton.hidden = state.phone; state.step = "add"; go("add"); });
    return;
  }
  modelButton.hidden = state.phone;  // models are managed on the PC
  refreshExport();
  try {
    const current = await api.get("/api/project?if_open=1");
    if (!current) return go("add");
    setProject(current);
    go("review");
  } catch {
    go("add");
  }
}

boot();
