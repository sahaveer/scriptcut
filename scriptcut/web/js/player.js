// Preview of the edited version: plays the original media and jumps over every cut.
// Jumps 80 ms before a kept piece ends; a 120 ms watchdog catches anything timeupdate misses.
import { h, button, fmtTime } from "./dom.js";
import { registerPlayer, unregisterPlayer } from "./extensions.js";
import { icon } from "./icons.js";

const LOOKAHEAD = 0.08;

export function editedDuration(keeps) {
  return keeps.reduce((sum, k) => sum + Math.max(0, k.end - k.start), 0);
}

export function createPlayer(root, { onTime } = {}) {
  const media = h("video", { class: "media", playsinline: true, preload: "metadata", tabindex: "-1" });
  const audioCard = h("div", { class: "audio-only", hidden: true },
    h("span", { icon: "mic" }), h("p", { text: "Audio only" }));
  const caption = h("div", { class: "caption-overlay", "aria-live": "off", hidden: true });
  const frame = h("div", { class: "frame" }, media, audioCard, caption);
  const playBtn = button("", { kind: "primary", icon: "play", title: "Play (Space)", cls: "btn-icon btn-round play-btn" });
  const clock = h("span", { class: "clock", text: "0:00 / 0:00" });
  const seek = h("input", { type: "range", class: "scrub", min: "0", max: "1000", value: "0", "aria-label": "Position in the edited video" });
  const controls = h("div", { class: "player-controls" }, playBtn, seek, clock);
  root.append(frame, controls);

  let parts = [], shownPart = null;
  // Show only the part of the picture that the export keeps. Each clip has its own.
  function crop(position) {
    const t = media.currentTime || 0;
    const part = parts.findLast((c) => c.start <= t + 0.001) || parts[0];
    if (!part || (part === shownPart && position === undefined)) return;
    shownPart = part;
    const [x, y, w, height] = position === undefined || !part.range ? part.crop
      : part.range[0].map((from, i) => from + (part.range[1][i] - from) * position);
    const whole = w > 0.999 && height > 0.999;
    media.classList.toggle("is-cropped", !whole);
    Object.assign(media.style, whole ? { left: "", top: "", width: "", height: "" }
      : { left: `${-x / w * 100}%`, top: `${-y / height * 100}%`, width: `${100 / w}%`, height: `${100 / height}%` });
  }

  let keeps = [], total = 0, cues = [], showCaptions = false, preset = "bold_pop", src = null, watchdog = null;
  let stopAt = null;  // set while one word plays on its own, cut or not

  function inKeep(t) {
    for (let i = 0; i < keeps.length; i++) {
      if (t < keeps[i].start - 0.001) return { index: i, inside: false };
      if (t < keeps[i].end - LOOKAHEAD) return { index: i, inside: true };
    }
    return { index: keeps.length, inside: false };
  }

  function editedAt(t) {
    let acc = 0;
    for (const k of keeps) {
      if (t >= k.end) acc += k.end - k.start;
      else { if (t > k.start) acc += t - k.start; break; }
    }
    return acc;
  }

  function rawAt(edited) {
    let acc = 0;
    for (const k of keeps) {
      const len = k.end - k.start;
      if (edited <= acc + len) return k.start + (edited - acc);
      acc += len;
    }
    return keeps.length ? keeps[keeps.length - 1].end : 0;
  }

  function skip() {
    if (!keeps.length || stopAt !== null) return;
    const t = media.currentTime;
    const { index, inside } = inKeep(t);
    if (inside) return;
    if (index >= keeps.length) {
      media.pause();
      media.currentTime = keeps[keeps.length - 1].end;
      return;
    }
    const target = keeps[index].start;
    if (Math.abs(target - t) > 0.01) media.currentTime = target;
  }

  function paint() {
    const t = media.currentTime || 0;
    const e = editedAt(t);
    crop();
    clock.textContent = `${fmtTime(e)} / ${fmtTime(total)}`;
    if (document.activeElement !== seek) seek.value = String(total ? Math.round((e / total) * 1000) : 0);
    if (renderer) renderer.time(e);
    else if (showCaptions) {
      // While paused, preview the next caption so the chosen style is always visible.
      const cue = cues.find((c) => c.start <= t && t < c.end) ||
        (media.paused ? (cues.find((c) => c.start >= t) || cues[0]) : null);
      caption.textContent = cue ? cue.text : "";
      caption.hidden = !cue;
    }
    onTime && onTime(t);
  }

  media.addEventListener("timeupdate", () => { if (!media.paused) skip(); paint(); });
  media.addEventListener("play", () => {
    skip();
    playBtn.innerHTML = icon("pause");
    playBtn.setAttribute("aria-label", "Pause (Space)");
    clearInterval(watchdog);
    watchdog = setInterval(() => { skip(); paint(); }, 120);
  });
  media.addEventListener("pause", () => {
    stopAt = null;
    playBtn.innerHTML = icon("play");
    playBtn.setAttribute("aria-label", "Play (Space)");
    clearInterval(watchdog);
    paint();
  });
  media.addEventListener("seeked", paint);
  playBtn.addEventListener("click", () => toggle());
  seek.addEventListener("input", () => {
    stopAt = null;
    media.currentTime = rawAt((Number(seek.value) / 1000) * total);
  });

  function toggle() {
    if (!src) return;
    if (media.paused) {
      const { index, inside } = inKeep(media.currentTime);
      if (!inside && index >= keeps.length && keeps.length) media.currentTime = keeps[0].start;
      media.play().catch(() => {});
    } else media.pause();
  }

  let renderer;
  const player = {
    load(project) {
      keeps = project.keep_segments || [];
      total = editedDuration(keeps);
      cues = project.captions.cues || [];
      showCaptions = project.captions.enabled;
      if (preset !== project.captions.preset || !caption.dataset.preset) {
        preset = project.captions.preset;
        caption.dataset.preset = preset;
      }
      if (!showCaptions) caption.hidden = true;
      const isAudio = project.media.kind === "audio";
      audioCard.hidden = !isAudio;
      frame.dataset.shape = project.canvas.height > project.canvas.width ? "tall"
        : project.canvas.height === project.canvas.width ? "square" : "wide";
      parts = project.frame?.clips || [];
      shownPart = null;
      frame.style.aspectRatio = parts.some((c) => c.crop[2] < 0.999 || c.crop[3] < 0.999)
        ? `${project.canvas.width} / ${project.canvas.height}` : "";
      if (project.media.url && project.media.url !== src) {
        src = project.media.url;
        media.src = src;
      }
      renderer?.update(project);
      paint();
    },
    flush() { return renderer?.flush?.(); },
    destroy() {
      clearInterval(watchdog);
      media.pause();
      unregisterPlayer(player);
      renderer?.destroy();
      renderer = null;
    },
    toggle,
    previewPosition: crop,
    playOnly(start, end) {
      stopAt = end;
      media.currentTime = start;
      media.play().catch(() => { stopAt = null; });
      const watch = () => {
        if (stopAt !== end) return;
        if (!media.seeking && media.currentTime >= end) media.pause();
        else requestAnimationFrame(watch);
      };
      watch();
    },
    seekRaw(t, play) {
      stopAt = null;
      media.currentTime = t;
      if (play) media.play().catch(() => {});
    },
    pause() { media.pause(); },
    get element() { return media; },
  };
  renderer = registerPlayer(player, frame);
  return player;
}
