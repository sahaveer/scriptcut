// First-run setup: shown instead of everything else until FFmpeg and the speech model are ready.
import { api, waitForJob } from "./api.js";
import { h, button, clear } from "./dom.js";

function gb(bytes) { return (bytes / 1024 ** 3).toFixed(1).replace(/\.0$/, "") + " GB"; }

function row(title, detail, ok) {
  return h("li", { class: `setup-row ${ok ? "is-ok" : ""}` },
    h("span", { class: "setup-dot", icon: ok ? "check" : "download" }),
    h("div", {}, h("p", { class: "setup-title", text: title }), h("p", { class: "muted", text: detail })));
}

export function renderSetup(root, status, onReady) {
  clear(root);
  const missing = [];
  if (!status.ffmpeg.ok) missing.push("ffmpeg");
  if (!status.model.ok) missing.push("model");

  const bar = h("div", { class: "progress", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": "100" },
    h("div", { class: "progress-fill" }));
  const step = h("p", { class: "progress-step", "aria-live": "polite" });
  const error = h("p", { class: "error-text", role: "alert" });
  const install = button(missing.length ? "Install" : "Continue", { kind: "primary", icon: missing.length ? "download" : "check", cls: "btn-wide" });

  const card = h("section", { class: "setup card", "aria-labelledby": "setup-h" },
    h("h1", { id: "setup-h", text: "Set up ScriptCut" }),
    h("p", { class: "lead", text: "ScriptCut works on your computer. It needs two free tools, downloaded once." }),
    h("ul", { class: "setup-list" },
      row("Video tools (FFmpeg)",
        status.ffmpeg.ok ? (status.ffmpeg.source === "path" ? "Found on this computer" : "Installed") : "About 80 MB",
        status.ffmpeg.ok),
      row("Speech model", status.model.ok ? "Installed" : `About ${gb(status.model.size)}`, status.model.ok)),
    h("p", { class: "muted small-gap", text: `Free space: ${status.disk_free_gb} GB. ScriptCut needs at least 3 GB.` }),
    h("div", { class: "setup-run" }, bar, step, error),
    install);

  install.addEventListener("click", async () => {
    if (!missing.length) return onReady();
    install.disabled = true;
    error.textContent = "";
    bar.classList.add("is-active");
    try {
      const { job_id } = await api.post("/api/setup/install", { components: missing });
      const result = await waitForJob(job_id, (job) => {
        bar.firstChild.style.width = `${Math.round(job.progress * 100)}%`;
        bar.setAttribute("aria-valuenow", String(Math.round(job.progress * 100)));
        step.textContent = job.step || "";
      });
      if (result && result.ready) return onReady();
      error.textContent = "Setup finished but something is still missing. Press Retry.";
    } catch (err) {
      error.textContent = err.message;
    }
    install.disabled = false;
    install.querySelector("span").textContent = "Retry";
  });
  root.append(card);
}
