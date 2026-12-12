// ScriptCut UI: setup gate, then four steps (Add, AI first cut, Review, Export).
import { api } from "./api.js";
import { h, button, clear, toast } from "./dom.js";
import { state, subscribe, setProject, setStep, edit } from "./state.js";
import { renderSetup } from "./setup.js";
import { renderAdd } from "./step_add.js";
import { renderProgress, runFirstCut } from "./step_progress.js";
import { renderReview } from "./step_review.js";
import { renderExport } from "./step_export.js";

const STEPS = [["add", "Add"], ["progress", "AI first cut"], ["review", "Review"], ["export", "Export"]];
const main = document.getElementById("app");
const stepper = document.getElementById("stepper");
let review = null;

function paintStepper() {
  const at = STEPS.findIndex(([k]) => k === state.step);
  clear(stepper);
  stepper.hidden = state.step === "setup";
  STEPS.forEach(([key, label], i) => {
    // Locked while the first cut runs: it moves to Review by itself and can't be cancelled.
    const reachable = state.step !== "progress" && (key === "add" || ((key === "review" || key === "export") && state.project));
    const b = h("button", { type: "button", class: "step", "data-step": key,
      "aria-current": i === at ? "step" : null, disabled: !reachable || i === at },
      h("span", { class: "step-n", text: String(i + 1) }), h("span", { class: "step-label", text: label }));
    if (i < at) b.classList.add("is-done");
    b.addEventListener("click", () => go(key));
    stepper.append(h("li", {}, b));
  });
}

function go(step) {
  if (step !== "review") review = null;
  setStep(step);
  paintStepper();
  if (step === "add") renderAdd(main, { onStart: start, onOpen: openProject });
  else if (step === "review") review = renderReview(main, { onExport: () => go("export") });
  else if (step === "export") renderExport(main, { onBack: () => go("review") });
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
  if (review && s.project) review.update(s.project);
  if (reason === "closed") go("add");
});

// ---- keyboard: Space play/pause, Backspace cut, Enter restore, Ctrl+Z undo, Ctrl+Y redo ----
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") return hideHelp();
  if (state.step !== "review" || !review) return;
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
  if (!status.ready) {
    state.step = "setup";
    paintStepper();
    renderSetup(main, status, () => { state.step = "add"; go("add"); });
    return;
  }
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
