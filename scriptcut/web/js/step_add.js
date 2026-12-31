// Step 1: add a recording (drop zone + file button), pick a frame shape for audio, recent projects.
import { api } from "./api.js";
import { h, button, clear, fmtTime, toast } from "./dom.js";

export const VIDEO_EXT = [".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"];
export const AUDIO_EXT = [".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"];
const ext = (name) => (name.match(/\.[^.]+$/) || [""])[0].toLowerCase();
export const kindOf = (name) => VIDEO_EXT.includes(ext(name)) ? "video" : AUDIO_EXT.includes(ext(name)) ? "audio" : null;

function shapePicker(value, onChange) {
  const shapes = [["9:16", "Vertical 9:16"], ["16:9", "Horizontal 16:9"], ["1:1", "Square"]];
  const group = h("div", { class: "segmented", role: "radiogroup", "aria-label": "Frame shape" });
  for (const [v, label] of shapes) {
    const b = h("button", { type: "button", role: "radio", class: "seg", "aria-checked": String(v === value), text: label });
    b.addEventListener("click", () => {
      group.querySelectorAll(".seg").forEach((x) => x.setAttribute("aria-checked", "false"));
      b.setAttribute("aria-checked", "true");
      onChange(v);
    });
    group.append(b);
  }
  return group;
}

export function renderAdd(root, { onStart, onOpen }) {
  clear(root);
  const input = h("input", { type: "file", id: "file-input", class: "visually-hidden", multiple: true,
    accept: [...VIDEO_EXT, ...AUDIO_EXT].join(","), "aria-label": "Choose a recording" });
  const audioPanel = h("div", { class: "audio-panel", hidden: true });

  function take(list) {
    const files = [...list], file = files[0];
    if (!file) return;
    if (files.length > 1) {
      if (files.some((f) => kindOf(f.name) !== "video")) return toast("Several recordings in one project must all be videos.", "error");
      return onStart(files, null);
    }
    const kind = kindOf(file.name);
    if (!kind) return toast("Choose a video (MP4, MOV) or audio file (MP3, WAV, M4A).", "error");
    if (kind === "video") return onStart([file], null);
    let aspect = "9:16";
    clear(audioPanel);
    audioPanel.hidden = false;
    audioPanel.append(
      h("p", { class: "audio-name" }, h("span", { icon: "mic" }), h("span", { text: file.name })),
      h("p", { class: "muted", text: "Audio only. Choose the shape of the video you'll add later." }),
      shapePicker(aspect, (v) => { aspect = v; }),
      button("Start AI first cut", { kind: "primary", icon: "sparkle", cls: "btn-wide", onclick: () => onStart([file], aspect) }));
    audioPanel.querySelector(".btn-primary").focus();
  }

  input.addEventListener("change", () => take(input.files));
  const choose = h("label", { for: "file-input", class: "btn btn-primary btn-wide", tabindex: "0", role: "button" });
  choose.insertAdjacentHTML("afterbegin", '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M17 8l-5-5-5 5"/><path d="M12 3v15"/></svg>');
  choose.append(h("span", { text: "Choose file" }));
  choose.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); input.click(); } });

  const zone = h("section", { class: "dropzone", "aria-labelledby": "add-h" },
    h("h1", { id: "add-h", text: "Add your recording" }),
    h("p", { class: "lead", text: "A talking-head video, or just the audio. ScriptCut cuts the pauses and finds repeated takes." }),
    choose, input,
    h("p", { class: "muted", text: "or drop it here. MP4, MOV, MP3, WAV, M4A. Choose several videos to join them in one project." }));
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("is-over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("is-over"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("is-over");
    take(e.dataTransfer.files);
  });

  const recent = h("section", { class: "recent", "aria-labelledby": "recent-h" },
    h("h2", { id: "recent-h", text: "Recent projects" }));
  const list = h("ul", { class: "recent-list" });
  recent.append(list);
  root.append(zone, audioPanel, recent);

  api.get("/api/projects").then((projects) => {
    if (!projects.length) {
      list.append(h("li", { class: "muted empty", text: "Your projects will show here." }));
      return;
    }
    for (const p of projects.slice(0, 12)) {
      const open = h("button", { type: "button", class: "recent-open", "data-project": p.id },
        h("span", { class: "recent-name", text: p.name }),
        h("span", { class: "muted", text: `${fmtTime(p.duration)}${p.has_video ? "" : " · audio only"}` }));
      open.addEventListener("click", () => onOpen(p.id));
      const del = button("", { kind: "ghost", icon: "trash", title: `Delete ${p.name}`, cls: "btn-icon" });
      del.addEventListener("click", async () => {
        if (!confirm(`Delete "${p.name}"? It moves to ScriptCut's trash folder.`)) return;
        try {
          await api.del(`/api/projects/${p.id}`);
          li.remove();
        } catch (err) { toast(err.message, "error"); }
      });
      const li = h("li", { class: "recent-item" }, open, del);
      list.append(li);
    }
  }).catch((err) => toast(err.message, "error"));
}
