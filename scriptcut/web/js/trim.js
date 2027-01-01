// Moves the start or end of one word by whole frames. Cuts and pauses keep their state.
import { h, button } from "./dom.js";

const STEPS = [-5, -1, 1, 5];

export function createTrim({ onStep, onPlay }) {
  let word = null;
  const name = h("span", { class: "trim-word", text: "Trim word" });
  const play = button("", { icon: "play", cls: "btn-icon", title: "Play this word", onclick: () => onPlay(word) });
  const edges = ["start", "end"].map((edge) => {
    const label = edge === "start" ? "Start" : "End";
    const time = h("output", { text: "--" });
    const buttons = STEPS.map((n) => {
      const count = `${Math.abs(n)} ${Math.abs(n) === 1 ? "frame" : "frames"}`;
      const text = `${label} ${count} ${n < 0 ? "earlier" : "later"}`;
      return button(`${n > 0 ? "+" : ""}${n}f`, { title: text, "aria-label": text, onclick: () => onStep(word.id, edge, n) });
    });
    return { edge, time, el: h("div", { class: `trim-edge trim-${edge}`, role: "group", "aria-label": `${label} of the word` },
      h("span", { class: "muted", text: label }), time, buttons) };
  });
  const el = h("div", { class: "trim", role: "group", "aria-label": "Trim word" }, name, play, edges.map((e) => e.el));

  function show(next) {
    word = next;
    el.classList.toggle("is-empty", !word);
    name.textContent = word ? word.word : "Trim word";
    for (const { edge, time } of edges) time.textContent = word ? `${word[edge].toFixed(3)}s` : "--";
    el.querySelectorAll("button").forEach((b) => { b.disabled = !word; });
  }
  show(null);
  return { el, show };
}
