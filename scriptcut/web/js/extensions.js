// Extension API v1. Each same-origin step exports render(main, ctx) returning
// {update?(project), leave?()}. ctx has api, state, edit, subscribe, h, toast,
// player (createPlayer), go, setProject and reloadProject. A renderer exports
// attach(frame, player) returning {update(project), time(editedSeconds), flush?(), destroy()}.
// A review tools module exports reviewTools(ctx) returning {buttons, panels, update?(project)};
// ctx has api, state, edit, setProject, h, button, toast and player (the open preview).
// Navigation waits for edits, leave and renderer flush before removing players.
import { api } from "./api.js";
import { h, button, clear } from "./dom.js";
import { editsSettled } from "./state.js";

// Extension files load under the same versioned address as this file.
const own = url => new URL("../" + url.slice(1), import.meta.url).href;

let registry;
let renderer;
let activeStep;
const players = new Set();
const reviewModules = [];

async function discover() {
  const {steps, export_options, caption_renderer, review_tools, notices} = await api.get("/api/extensions");
  const loaded = [];
  for (const step of steps) {
    try {
      const module = await import(own(step.module_url));
      if (typeof module.render !== "function") throw new Error();
      loaded.push({...step, render: module.render});
    } catch {
      notices.push({message: `${step.label} could not load. Restart after checking the extension.`});
    }
  }
  if (caption_renderer) {
    try {
      const module = await import(own(caption_renderer));
      if (typeof module.attach !== "function") throw new Error();
      renderer = module;
    } catch {
      notices.push({message: "The caption renderer could not load. Using the standard preview."});
    }
  }
  for (const tool of review_tools) {
    try {
      const module = await import(own(tool.module_url));
      if (typeof module.reviewTools !== "function") throw new Error();
      reviewModules.push(module);
    } catch {
      notices.push({message: "Some Proofreading tools could not load. Restart ScriptCut to try again."});
    }
  }
  return {steps: loaded, exportOptions: export_options, renderer, notices};
}

// Runs before anything else. A gate module exports render(main, ctx), which resolves once it has opened.
export async function passGate(main) {
  const { gate } = await api.get("/api/extensions");
  if (!gate || gate.open) return;
  let module;
  try {
    module = await import(own(gate.module_url));
  } catch {
    throw new Error("The sign-in screen could not load. Close ScriptCut and start it again.");
  }
  await module.render(main, { api, h, button });
  clear(main);
}

export function loadExtensions() {
  return registry ??= discover();
}

export function orderedSteps(core, steps, notices) {
  const result = [];
  const seen = new Set(core.map(([key]) => key));
  const inserted = new Set();
  function append(key, label) {
    result.push([key, label]);
    for (const step of steps) {
      if (step.after !== key || seen.has(step.key)) continue;
      seen.add(step.key);
      inserted.add(step);
      append(step.key, step.label);
    }
  }
  for (const [key, label] of core) append(key, label);
  for (const step of steps) {
    if (!inserted.has(step)) notices.push({message: `Could not position the ${step.label} step.`});
  }
  return result;
}

// Adds every extension's tools to an open review. A failing extension never breaks the editor.
export function openReviewTools(ctx) {
  return reviewModules.flatMap((module) => {
    try { return [module.reviewTools(ctx)]; } catch (err) { console.error(err); return []; }
  });
}

export function registerPlayer(player, frame) {
  players.add(player);
  return renderer?.attach(frame, player);
}

export function unregisterPlayer(player) {
  players.delete(player);
}

export function setExtensionStep(step) { activeStep = step; }
export function updateExtension(project) { activeStep?.update?.(project); }

export async function flushAll() {
  await editsSettled();
  await activeStep?.leave?.();
  await editsSettled();
  for (const player of players) await player.flush();
}

export function releaseStep() {
  activeStep = null;
  for (const player of players) player.destroy();
}

