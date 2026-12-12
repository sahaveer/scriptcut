// The transcript is the editing surface. Click a word to cut it or bring it back; drag across words to
// select several; pause chips cut or keep a pause. Built from one DocumentFragment, and later edits only
// flip classes, so 10,000 words render and update quickly.
import { h, button } from "./dom.js";

const SENTENCE_END = /[.?!…]["')\]]?$/;
const MIN_CHIP = 0.4; // seconds; shorter gaps are normal speech rhythm

export function createTranscript(root, handlers) {
  const body = h("div", { class: "transcript-body", tabindex: "0", "aria-label": "Transcript. Click a word to cut it." });
  const bar = h("div", { class: "selbar", role: "toolbar", "aria-label": "Selected words", hidden: true });
  const menu = h("div", { class: "word-menu", role: "menu", hidden: true });
  root.append(body, bar, menu);

  let order = [];            // word ids in time order
  let byId = new Map();      // id -> {word, el}
  let pauseEls = new Map();  // pause index -> chip
  let signature = "";
  let sel = [];              // selected ids
  let drag = null;           // {anchor, moved, pointerType}
  let playingEl = null;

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
        const chip = h("button", { type: "button", class: "pause", "data-pause": String(p.index) });
        chip.textContent = `${(p.end - p.start).toFixed(1)} s pause`;
        pauseEls.set(p.index, chip);
        para.append(chip, " ");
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
      const p = pauses[pi++];
      const chip = h("button", { type: "button", class: "pause", "data-pause": String(p.index) });
      chip.textContent = `${(p.end - p.start).toFixed(1)} s pause`;
      pauseEls.set(p.index, chip);
      para.append(chip);
    }
    frag.append(para);
    body.replaceChildren(frag);
    playingEl = null;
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
      if (item.el.textContent !== w.word) item.el.textContent = w.word;
    }
    for (const p of project.pauses) {
      const chip = pauseEls.get(p.index);
      if (chip) {
        chip.classList.toggle("is-cut", !!p.is_deleted);
        chip.setAttribute("aria-pressed", String(!!p.is_deleted));
        chip.title = p.is_deleted ? "Pause cut. Click to keep it." : "Click to cut this pause.";
      }
    }
    paintSelection();
  }

  // ---- selection ----
  function paintSelection() {
    body.querySelectorAll(".w.is-sel").forEach((el) => el.classList.remove("is-sel"));
    for (const id of sel) byId.get(id)?.el.classList.add("is-sel");
    if (sel.length < 2 && !(sel.length === 1 && drag === null && bar.dataset.keep)) {
      bar.hidden = true;
      return;
    }
    const last = byId.get(sel[sel.length - 1]);
    if (!last) { bar.hidden = true; return; }
    const allCut = sel.every((id) => byId.get(id)?.word.is_deleted);
    bar.replaceChildren(
      button(allCut ? "Bring back" : "Cut", { kind: "primary", icon: allCut ? "restore" : "scissors",
        onclick: () => act(!allCut) }),
      button("Play", { icon: "play", onclick: () => { handlers.onSeek(byId.get(sel[0]).word.start, true); } }),
      sel.length === 1 ? button("Fix word", { onclick: () => fixWord(sel[0]) }) : null,
      button("", { kind: "ghost", icon: "x", title: "Clear selection", cls: "btn-icon", onclick: clearSelection }));
    bar.hidden = false;
    const r = last.el.getBoundingClientRect(), base = root.getBoundingClientRect();
    bar.style.top = `${r.bottom - base.top + root.scrollTop + 6}px`;
    bar.style.left = `${Math.max(8, Math.min(r.left - base.left, base.width - bar.offsetWidth - 8))}px`;
  }

  function select(a, b) {
    const i = order.indexOf(a), j = order.indexOf(b);
    sel = order.slice(Math.min(i, j), Math.max(i, j) + 1);
    paintSelection();
  }

  function clearSelection() {
    sel = [];
    delete bar.dataset.keep;
    paintSelection();
  }

  function act(cut) {
    if (!sel.length) return;
    const ids = sel.slice();
    clearSelection();
    handlers.onCut(ids, cut);
  }

  function fixWord(id) {
    hideMenu();
    const item = byId.get(id);
    if (!item) return;
    const text = prompt("Fix the spelling of this word", item.word.word);
    if (text && text.trim() && text !== item.word.word) handlers.onFixWord(id, text.trim());
    clearSelection();
  }

  // ---- "More" menu (right-click or long-press on a word) ----
  function showMenu(id, x, y) {
    const item = byId.get(id);
    menu.replaceChildren(
      button("Fix word", { role: "menuitem", onclick: () => fixWord(id) }),
      button("Play from here", { role: "menuitem", onclick: () => { hideMenu(); handlers.onSeek(item.word.start, true); } }));
    menu.hidden = false;
    const base = root.getBoundingClientRect();
    menu.style.top = `${y - base.top + root.scrollTop}px`;
    menu.style.left = `${Math.max(8, Math.min(x - base.left, base.width - menu.offsetWidth - 8))}px`;
    menu.querySelector("button").focus();
  }
  function hideMenu() { menu.hidden = true; }

  const wordId = (target) => {
    const el = target.closest && target.closest(".w");
    return el ? Number(el.dataset.id) : null;
  };

  body.addEventListener("pointerdown", (e) => {
    hideMenu();
    const id = wordId(e.target);
    if (id === null || e.button !== 0) return;
    drag = { anchor: id, moved: false, pointerType: e.pointerType };
    if (e.pointerType === "mouse") {
      e.preventDefault();
      if (e.shiftKey && sel.length) { select(sel[0], id); bar.dataset.keep = "1"; drag = null; return; }
      sel = [id];
      paintSelection();
    }
  });
  body.addEventListener("pointerover", (e) => {
    if (!drag || drag.pointerType !== "mouse") return;
    const id = wordId(e.target);
    // Dragging back onto the first word selects just it (so "Fix word" is reachable by mouse).
    if (id !== null && (id !== drag.anchor || drag.moved)) { drag.moved = true; select(drag.anchor, id); }
  });
  window.addEventListener("pointerup", () => {
    if (!drag) return;
    const d = drag;
    drag = null;
    if (d.pointerType === "mouse") {
      if (!d.moved) {
        const item = byId.get(d.anchor);
        sel = [];
        paintSelection();
        if (item) handlers.onCut([d.anchor], !item.word.is_deleted);
      } else {
        bar.dataset.keep = "1";
        paintSelection();
      }
    }
  });
  body.addEventListener("click", (e) => {
    const chip = e.target.closest(".pause");
    if (chip) {
      handlers.onPause(Number(chip.dataset.pause), !chip.classList.contains("is-cut"));
      return;
    }
    if (drag === null && e.pointerType && e.pointerType !== "mouse") {  // tap on touch screens
      const id = wordId(e.target);
      const item = id !== null && byId.get(id);
      if (item) handlers.onCut([id], !item.word.is_deleted);
    }
  });
  body.addEventListener("contextmenu", (e) => {
    const id = wordId(e.target);
    if (id === null) return;
    e.preventDefault();
    showMenu(id, e.clientX, e.clientY);
  });
  document.addEventListener("pointerdown", (e) => { if (!menu.contains(e.target)) hideMenu(); });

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
      const r = el.getBoundingClientRect(), box = root.getBoundingClientRect();
      if (r.top < box.top || r.bottom > box.bottom) el.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }

  return {
    render,
    setTime,
    selection: () => sel.slice(),
    clearSelection,
    cutSelection: (cut) => act(cut),
  };
}
