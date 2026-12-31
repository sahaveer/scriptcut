// The transcript is the editing surface. A click plays from a word or pause and never cuts. Right-click cuts it or
// brings it back, double-click edits a word, and dragging selects several. On touch screens a tap selects.
// Built from one DocumentFragment, and later edits only flip classes, so 10,000 words render and update quickly.
import { h, button, toast } from "./dom.js";
import { icon } from "./icons.js";

const SENTENCE_END = /[.?!…]["')\]]?$/;
const MIN_CHIP = 0.4; // seconds; shorter gaps are normal speech rhythm

export function createTranscript(root, handlers) {
  const body = h("div", { class: "transcript-body", tabindex: "0", "aria-label": "Transcript" });
  const bar = h("div", { class: "selbar", role: "toolbar", "aria-label": "Selected words", hidden: true });
  root.append(body, bar);

  let order = [];            // word ids in time order
  let byId = new Map();      // id -> {word, el}
  let pauseEls = new Map();  // pause index -> chip
  let signature = "";
  let sel = [];              // selected ids
  let drag = null;           // {anchor, moved, pointerType}
  let selPause = null;       // pause picked by touch
  let playingEl = null;
  let editor = null;         // {id, el, input, saving}
  let keptOnly = false;

  function pauseChip(p) {
    const chip = h("button", { type: "button", class: "pause", "data-pause": String(p.index) });
    pauseEls.set(p.index, { pause: p, el: chip, cut: null });
    return chip;
  }

  function paintPause(item) {
    const { pause, el } = item;
    const cut = !!pause.is_deleted;
    if (item.cut === cut) return;
    item.cut = cut;
    const length = `${(pause.end - pause.start).toFixed(1)}s`;
    el.classList.toggle("is-cut", cut);
    el.innerHTML = icon(cut ? "scissors" : "pause");
    el.append(h("span", { text: length }));
    el.setAttribute("aria-label", `${cut ? "Cut pause" : "Pause"}, ${length}`);
    el.title = `Click: play. Right-click: ${cut ? "restore" : "cut"}.`;
  }

  function build(project) {
    const frag = document.createDocumentFragment();
    order = [];
    byId = new Map();
    pauseEls = new Map();
    const pauses = project.pauses.filter((p) => p.end - p.start >= MIN_CHIP).sort((a, b) => a.start - b.start);
    let pi = 0;
    let para = h("p", { class: "para" });
    let prev = null;
    for (const w of project.words) {
      while (pi < pauses.length && pauses[pi].start < w.start) {
        const p = pauses[pi++];
        para.append(pauseChip(p), " ");
        if (prev && SENTENCE_END.test(prev.word) && p.end - p.start >= 1.0) {
          frag.append(para);
          para = h("p", { class: "para" });
        }
      }
      const span = document.createElement("span");
      span.className = "w";
      span.dataset.id = w.id;
      span.textContent = w.word;
      para.append(span, " ");
      order.push(w.id);
      byId.set(w.id, { word: w, el: span });
      prev = w;
    }
    while (pi < pauses.length) {
      para.append(pauseChip(pauses[pi++]), " ");
    }
    frag.append(para);
    body.replaceChildren(frag);
    playingEl = null;
    editor = null;
    selPause = null;
  }

  function render(project) {
    const sig = `${project.project_id}:${project.words.length}:${project.pauses.length}`;
    if (sig !== signature) {
      signature = sig;
      build(project);
    }
    for (const w of project.words) {
      const item = byId.get(w.id);
      if (!item) continue;
      item.word = w;
      item.el.classList.toggle("is-cut", !!w.is_deleted);
      if (editor?.id !== w.id && item.el.textContent !== w.word) item.el.textContent = w.word;
    }
    for (const p of project.pauses) {
      const item = pauseEls.get(p.index);
      if (item) { item.pause = p; paintPause(item); }
    }
    paintSelection();
  }

  // ---- selection ----
  const isCut = (id) => !!byId.get(id)?.word.is_deleted;

  function paintSelection() {
    body.querySelectorAll(".is-sel").forEach((el) => el.classList.remove("is-sel"));
    for (const id of sel) byId.get(id)?.el.classList.add("is-sel");
    const picked = selPause === null ? null : pauseEls.get(selPause);
    picked?.el.classList.add("is-sel");
    const last = picked?.el || byId.get(sel[sel.length - 1])?.el;
    if (!last || drag) { bar.hidden = true; return; }
    const cuts = picked ? [picked.cut] : sel.map(isCut);
    bar.replaceChildren(
      ...[cuts.includes(false) && button("Cut", { kind: "primary", icon: "scissors", onclick: () => act(true) }),
        cuts.includes(true) && button("Restore", { kind: cuts.includes(false) ? "secondary" : "primary", icon: "restore", onclick: () => act(false) }),
        button("Play", { icon: "play", onclick: () => handlers.onSeek((picked ? picked.pause : byId.get(sel[0]).word).start, true) }),
        sel.length === 1 && button("Edit text", { icon: "pencil", onclick: () => editWord(sel[0]) }),
        button("", { kind: "ghost", icon: "x", title: "Clear selection", cls: "btn-icon", onclick: clearSelection })].filter(Boolean));
    bar.hidden = false;
    const r = last.getBoundingClientRect(), base = root.getBoundingClientRect();
    bar.style.top = `${r.bottom - base.top + root.scrollTop + 6}px`;
    bar.style.left = `${Math.max(8, Math.min(r.left - base.left, base.width - bar.offsetWidth - 8))}px`;
  }

  function select(a, b) {
    const i = order.indexOf(a), j = order.indexOf(b);
    selPause = null;
    sel = order.slice(Math.min(i, j), Math.max(i, j) + 1).filter((id) => !keptOnly || !isCut(id));
    paintSelection();
  }

  function clearSelection() {
    sel = [];
    selPause = null;
    paintSelection();
  }

  function act(cut) {
    const ids = sel.slice(), pause = selPause;
    if (!ids.length && pause === null) return;
    clearSelection();
    if (pause !== null) handlers.onPause(pause, cut);
    else handlers.onCut(ids, cut);
  }

  // ---- edit a word's text in place ----
  function editWord(id) {
    const item = byId.get(id);
    if (!item || editor) return;
    clearSelection();
    handlers.onEditStart?.();
    const input = h("input", { type: "text", class: "word-editor", value: item.word.word, maxlength: "200",
      "aria-label": "Correct this word", title: "Enter saves, Escape cancels" });
    const mine = editor = { id, input, saving: false };
    item.el.replaceChildren(input);
    const close = () => {
      if (editor === mine) editor = null;
      item.el.textContent = item.word.word;
    };
    const save = async () => {
      if (editor !== mine || mine.saving) return;
      const text = input.value.trim();
      if (!text) {
        toast("Type the word. To remove it from the video, cut it instead.", "error");
        return close();
      }
      if (text === item.word.word) return close();
      mine.saving = true;
      input.disabled = true;
      await handlers.onFixWord(id, text);
      close();
    };
    input.addEventListener("keydown", (e) => {
      if (e.isComposing || (e.key !== "Enter" && e.key !== "Escape")) return;
      e.preventDefault();
      e.stopPropagation();
      if (e.key === "Enter") save(); else close();
      body.focus({ preventScroll: true });
    });
    input.addEventListener("blur", save);
    input.focus();
    input.select();
  }

  const wordId = (target) => {
    const el = target.closest && target.closest(".w");
    return el ? Number(el.dataset.id) : null;
  };
  const chipIndex = (target) => {
    const el = target.closest && target.closest(".pause");
    return el ? Number(el.dataset.pause) : null;
  };
  const inEditor = (e) => !!editor && e.target === editor.input;

  body.addEventListener("pointerdown", (e) => {
    if (inEditor(e)) return;
    const id = wordId(e.target);
    if (id === null || e.button !== 0 || e.pointerType !== "mouse") return;
    e.preventDefault();
    editor?.input.blur();
    body.focus({ preventScroll: true });
    if (e.shiftKey && sel.length) { select(sel[0], id); return; }
    drag = { anchor: id, moved: false };
    clearSelection();
  });
  body.addEventListener("pointerover", (e) => {
    const id = wordId(e.target);
    if (id !== null && !e.target.title) e.target.title = "Click: play from here. Right-click: cut or restore. Double-click: edit text.";
    // Dragging back onto the first word selects just that word.
    if (drag && id !== null && (id !== drag.anchor || drag.moved)) { drag.moved = true; select(drag.anchor, id); }
  });
  window.addEventListener("pointerup", () => {
    if (!drag) return;
    const { anchor, moved } = drag;
    drag = null;
    if (moved) paintSelection();
    else if (byId.has(anchor)) handlers.onSeek(byId.get(anchor).word.start, true);
  });
  window.addEventListener("pointercancel", () => { drag = null; });

  body.addEventListener("click", (e) => {
    if (inEditor(e)) return;
    const touch = !!e.pointerType && e.pointerType !== "mouse";
    const chip = chipIndex(e.target), id = wordId(e.target);
    if (chip !== null) {
      if (!touch) return handlers.onSeek(pauseEls.get(chip).pause.start, true);
      sel = [];
      selPause = selPause === chip ? null : chip;
      paintSelection();
    } else if (touch && id !== null) {  // each tap adds a word to the selection or takes it out
      selPause = null;
      sel = sel.includes(id) ? sel.filter((x) => x !== id) : [...sel, id].sort((a, b) => order.indexOf(a) - order.indexOf(b));
      if (sel.length) handlers.onSeek(byId.get(id).word.start, false);
      paintSelection();
    }
  });
  body.addEventListener("dblclick", (e) => {
    const id = wordId(e.target);
    if (id === null || inEditor(e)) return;
    e.preventDefault();
    editWord(id);
  });
  body.addEventListener("contextmenu", (e) => {
    if (inEditor(e)) return;
    const id = wordId(e.target), chip = chipIndex(e.target);
    if (id === null && chip === null) return;
    e.preventDefault();
    if (e.pointerType === "touch" || editor) return;
    if (chip !== null) return handlers.onPause(chip, !pauseEls.get(chip).cut);
    const ids = sel.length > 1 && sel.includes(id) ? sel.slice() : [id];
    clearSelection();
    handlers.onCut(ids, !isCut(id));
  });
  // Pauses are buttons, so the keyboard reaches them: Backspace cuts, Enter restores a cut one.
  body.addEventListener("keydown", (e) => {
    const chip = chipIndex(e.target);
    if (chip === null || sel.length) return;
    const { cut } = pauseEls.get(chip);
    if ((e.key === "Backspace" || e.key === "Delete") && !cut) handlers.onPause(chip, true);
    else if (e.key === "Enter" && cut) handlers.onPause(chip, false);
    else return;
    e.preventDefault();
  });

  // ---- playback highlight ----
  function setTime(t) {
    let lo = 0, hi = order.length - 1, found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      const w = byId.get(order[mid]).word;
      if (w.start <= t) { found = mid; lo = mid + 1; } else hi = mid - 1;
    }
    const el = found >= 0 && byId.get(order[found]).word.end + 0.3 >= t ? byId.get(order[found]).el : null;
    if (el === playingEl) return;
    playingEl?.classList.remove("is-playing");
    playingEl = el;
    if (el) {
      el.classList.add("is-playing");
      if (el.offsetParent === null) return;  // hidden by "Kept only"
      const r = el.getBoundingClientRect(), box = root.getBoundingClientRect();
      if (r.top < box.top || r.bottom > box.bottom) el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  return {
    render,
    setTime,
    selection: () => (selPause === null ? sel.slice() : [selPause]),
    clearSelection,
    setKeptOnly(on) {
      keptOnly = on;
      body.classList.toggle("kept-only", on);
      clearSelection();
    },
    cutSelection: (cut) => act(cut),
  };
}
