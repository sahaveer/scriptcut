// Setup gate, core workflow and optional steps.
import { loadExtensions, orderedSteps, setExtensionStep, updateExtension, flushAll, releaseStep } from "./extensions.js";
import { createPlayer } from "./player.js";
import { api } from "./api.js";
import { h, button, clear, toast } from "./dom.js";
import { state, subscribe, setProject, setStep, edit, reloadProject } from "./state.js";
import { renderSetup } from "./setup.js";
import { renderAdd } from "./step_add.js";
import { renderProgress, runFirstCut } from "./step_progress.js";
import { renderReview } from "./step_review.js";
import { renderExport } from "./step_export.js";

let STEPS = [["add", "Add"], ["progress", "AI first cut"], ["review", "Review"], ["export", "Export"]];
const main = document.getElementById("app");
const stepper = document.getElementById("stepper");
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
  stepper.inert = false;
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
    stepper.inert = true;
    modelPanel.hidden = false;
    renderSetup(modelPanel, status, closeModels, { manage: true });
    modelPanel.querySelector("h1").setAttribute("tabindex", "-1");
    modelPanel.querySelector("h1").focus();
  } catch (err) { toast(err.message, "error"); }
  finally { if (!managingModels) modelButton.disabled = false; }
});

function paintStepper() {
  const at = STEPS.findIndex(([k]) => k === state.step);
  clear(stepper);
  stepper.hidden = state.step === "setup";
  STEPS.forEach(([key, label], i) => {
    // Locked while the first cut runs: it moves to Review by itself and can't be cancelled.
    const reachable = state.step !== "progress" && (key === "add" || (key !== "progress" && state.project));
    const b = h("button", { type: "button", class: "step", "data-step": key, "aria-label": label,
      "aria-current": i === at ? "step" : null, disabled: !reachable || i === at },
      h("span", { class: "step-n", text: String(i + 1) }), h("span", { class: "step-label", text: label }));
    if (i < at) b.classList.add("is-done");
    b.addEventListener("click", () => go(key));
    stepper.append(h("li", {}, b));
  });
}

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
  paintStepper();
  if (step === "add") renderAdd(main, { onStart: start, onOpen: openProject });
  else if (step === "review") review = renderReview(main, { onExport: () => go("export") });
  else if (step === "export") renderExport(main, { onBack: () => go("review") });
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
}

async function openProject(id) {
  try {
    setProject(await api.post(`/api/projects/${id}/open`));
    go("review");
  } catch (err) { toast(err.message, "error"); }
}

async function start(file, aspect) {
  setStep("progress");
  paintStepper();
  const ui = renderProgress(main);
  try {
    const projectId = await runFirstCut(ui, file, aspect);
    await openProject(projectId);
  } catch (err) {
    ui.fail(err.message, () => go("add"));
  }
}

subscribe((s, reason) => {
  if (reason === "step") return;
  if (s.project) updateExtension(s.project);
  if (review && s.project) review.update(s.project);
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
    status = await api.get("/api/setup/status");
  } catch (err) {
    clear(main).append(h("section", { class: "card" }, h("h1", { text: "ScriptCut can't start" }), h("p", { class: "lead", text: err.message })));
    return;
  }
  try {
    const {steps, notices} = await loadExtensions();
    STEPS = orderedSteps(STEPS, steps, notices);
    for (const step of steps) extraSteps.set(step.key, step);
    for (const notice of notices) main.before(h("p", {class: "extension-notice", role: "status", text: notice.message}));
  } catch {
    main.before(h("p", {class: "extension-notice", role: "alert", text: "Could not check installed extensions."}));
  }
  if (!status.ready) {
    state.step = "setup";
    paintStepper();
    renderSetup(main, status, () => { modelButton.hidden = false; state.step = "add"; go("add"); });
    return;
  }
  modelButton.hidden = false;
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
