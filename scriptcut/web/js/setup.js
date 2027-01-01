// Setup and speech model management share the same catalog and controls.
import { api, waitForJob } from "./api.js";
import { h, button, clear } from "./dom.js";

function gb(bytes) { return (bytes / 1024 ** 3).toFixed(1); }
function row(title, detail, ok) {
  return h("li", { class: `setup-row ${ok ? "is-ok" : ""}` },
    h("span", { class: "setup-dot", icon: ok ? "check" : "download" }),
    h("div", {}, h("p", { class: "setup-title", text: title }), h("p", { class: "muted", text: detail })));
}

export function renderSetup(root, initialStatus, onReady, { manage = false } = {}) {
  let status = initialStatus;
  const wanted = status.wanted_model || status.models.find(m => m.default)?.id;  // the model used before comes first
  let selected = new Set(status.models.filter(m => m.id === wanted && !m.installed && !status.models.some(x => x.installed)).map(m => m.id));
  let busy = false;

  function render() {
    clear(root);
    const installed = status.models.filter(m => m.installed);
    const error = h("p", { class: "error-text", role: "alert", "aria-live": "assertive" });
    const step = h("p", { class: "progress-step", "aria-live": "polite" });
    const bar = h("div", { class: "progress", role: "progressbar", "aria-label": "Download progress", "aria-valuemin": "0", "aria-valuemax": "100", "aria-valuenow": "0" }, h("div", { class: "progress-fill" }));
    const total = h("p", { class: "muted", "aria-live": "polite" });
    const warning = h("p", { class: "error-text", "aria-live": "polite" });
    const install = button("Install selected", { kind: "primary", icon: "download", cls: "btn-wide" });
    const cards = h("div", { class: "model-list" });
    const modelsField = h("fieldset", { class: "model-fieldset" }, h("legend", { text: "Speech models" }), cards);
    const activeField = h("fieldset", { class: "model-fieldset" }, h("legend", { text: "Active speech model" }));
    let chosenModel = status.active_model || (installed[0] && installed[0].id);
    let chosenDevice = status.device || "cpu";
    const save = button("Save model and device", { kind: "secondary" });
    const refreshSave = () => { save.disabled = busy || !chosenModel || (chosenModel === status.active_model && chosenDevice === status.device); };

    for (const model of status.models) {
      const checkbox = h("input", { type: "checkbox", checked: selected.has(model.id), disabled: model.installed });
      checkbox.addEventListener("change", () => { if (checkbox.checked) selected.add(model.id); else selected.delete(model.id); updateTotal(); });
      const label = h("label", { class: "model-select" }, checkbox, h("span", { class: "setup-title", text: model.label }));
      const badges = h("div", { class: "model-badges" });
      if (model.installed) badges.append(h("span", { class: "model-badge", text: "Installed" }));
      if (model.active) badges.append(h("span", { class: "model-badge is-active", text: "In use" }));
      const card = h("div", { class: "setup-row model-card" }, h("div", { class: "model-card-main" },
        h("div", { class: "model-card-heading" }, label, badges),
        h("p", { class: "muted", text: model.note }),
        h("p", { class: "muted", text: `${gb(model.size)} GB download · About ${model.vram_gb} GB GPU memory · ${model.languages}` }),
        model.fits_gpu === null ? null : h("p", { class: model.fits_gpu ? "model-fit" : "muted", text: model.fits_gpu ? "Fits your GPU" : "Too big for your GPU, runs on CPU" })));
      if (model.installed && !model.active && installed.length > 1) {
        const remove = button(`Remove ${model.label}`, { icon: "trash" });
        remove.addEventListener("click", async () => {
          if (!window.confirm(`Remove ${model.label}?`)) return;
          setBusy(true); error.textContent = "";
          try { status = await api.post("/api/setup/remove", { model: model.id }); selected.delete(model.id); busy = false; render(); }
          catch (err) { error.textContent = err.message; setBusy(false); }
        });
        card.append(remove);
      }
      cards.append(card);
      if (model.installed) {
        const radio = h("input", { type: "radio", name: "active-model", value: model.id, checked: chosenModel === model.id });
        radio.addEventListener("change", () => { chosenModel = model.id; refreshSave(); });
        activeField.append(h("label", { class: "model-choice" }, radio, `Use this one: ${model.label}`));
      }
    }
    const deviceField = h("fieldset", { class: "model-fieldset device-choices" }, h("legend", { text: "Device" }));
    for (const device of ["cpu", "gpu"]) {
      const radio = h("input", { type: "radio", name: "device", value: device, checked: chosenDevice === device, disabled: device === "gpu" && !status.gpu.available });
      radio.addEventListener("change", () => { chosenDevice = device; refreshSave(); });
      deviceField.append(h("label", { class: "model-choice" }, radio, device.toUpperCase()));
    }
    if (!status.gpu.available) deviceField.append(h("p", { class: "muted", text: "GPU unavailable: no NVIDIA GPU found." }));
    save.addEventListener("click", async () => {
      setBusy(true); error.textContent = "";
      try { status = await api.post("/api/setup/active", { model: chosenModel, device: chosenDevice }); busy = false; render(); }
      catch (err) { error.textContent = err.message; setBusy(false); }
    });
    const card = h("section", { class: "setup card", "aria-labelledby": "setup-h" },
      h("h1", { id: "setup-h", text: manage ? "Speech model" : "Set up ScriptCut" }),
      h("p", { class: "lead", text: manage ? "Download models and choose which one ScriptCut uses." : "ScriptCut works on your computer. It needs two free tools, downloaded once." }),
      !manage ? h("ul", { class: "setup-list" }, row("Video tools (FFmpeg)", status.ffmpeg.ok ? (status.ffmpeg.source === "path" ? "Found on this computer" : "Installed") : "About 80 MB", status.ffmpeg.ok)) : null,
      h("p", { class: "muted", text: status.gpu.available ? `Your GPU: ${status.gpu.name}, ${status.gpu.vram_gb} GB` : "No NVIDIA GPU found. Models run on your processor (CPU)." }),
      modelsField, h("p", { class: "muted", text: "GPU memory figures are approximate." }),
      total, warning, h("div", { class: "setup-run" }, bar, step, error), install,
      installed.length ? activeField : null, installed.length ? deviceField : null, installed.length ? save : null);
    if (manage) card.append(button("Done", { onclick: onReady }));
    else if (status.ready) card.append(button("Continue", { kind: "primary", onclick: onReady }));
    root.append(card);

    function updateTotal() {
      const bytes = status.models.filter(m => !m.installed && selected.has(m.id)).reduce((sum, m) => sum + m.size, 0) + (!status.ffmpeg.ok ? 80 * 1024 ** 2 : 0);
      total.textContent = `Download: ${gb(bytes)} GB. Free space: ${status.disk_free_gb} GB.`;
      warning.textContent = bytes / 1024 ** 3 > status.disk_free_gb ? "The selected download exceeds your free disk space." : "";
      install.disabled = busy || (!selected.size && status.ffmpeg.ok);
    }
    function setBusy(value) {
      busy = value;
      card.querySelectorAll("input, button").forEach(el => { el.disabled = value; });
      if (!value) {
        card.querySelectorAll('input[type="checkbox"]').forEach((el, i) => { el.disabled = status.models[i].installed; });
        const gpu = card.querySelector('input[name="device"][value="gpu"]');
        if (gpu) gpu.disabled = !status.gpu.available;
        updateTotal(); refreshSave();
      }
    }
    install.addEventListener("click", async () => {
      const models = status.models.filter(m => !m.installed && selected.has(m.id)).map(m => m.id);
      const components = []; if (!status.ffmpeg.ok) components.push("ffmpeg"); if (models.length) components.push("model");
      setBusy(true); error.textContent = ""; bar.classList.add("is-active");
      try {
        const { job_id } = await api.post("/api/setup/install", { components, models });
        await waitForJob(job_id, job => {
          const progress = Math.round(job.progress * 100);
          bar.firstChild.style.width = `${progress}%`; bar.setAttribute("aria-valuenow", String(progress)); step.textContent = `${progress}% ${job.step || ""}`;
        });
        status = await api.get("/api/setup/status");
        selected = new Set([...selected].filter(id => status.models.some(m => m.id === id && !m.installed)));
        busy = false; render();
      } catch (err) { error.textContent = err.message; setBusy(false); }
    });
    updateTotal(); refreshSave();
  }
  render();
}
