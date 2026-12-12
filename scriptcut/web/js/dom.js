// Small DOM helpers. Text always goes in via textContent (never HTML), icons via icon().
import { icon } from "./icons.js";

export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "text") el.textContent = v;
    else if (k === "icon") el.insertAdjacentHTML("afterbegin", icon(v));
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "dataset") Object.assign(el.dataset, v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

export function button(label, { icon: ic, kind = "secondary", onclick, title, cls = "", ...rest } = {}) {
  const b = h("button", { type: "button", class: `btn btn-${kind} ${cls}`.trim(), onclick, title, ...rest });
  if (ic) b.insertAdjacentHTML("beforeend", icon(ic));
  if (label) b.append(h("span", { text: label }));
  else if (title) b.setAttribute("aria-label", title);
  return b;
}

export function clear(el) {
  while (el.firstChild) el.removeChild(el.firstChild);
  return el;
}

export function fmtTime(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  const m = Math.floor(sec / 60), s = sec % 60;
  if (m >= 60) return `${Math.floor(m / 60)}:${String(m % 60).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
  return `${m}:${String(s).padStart(2, "0")}`;
}

// m:ss.t for short recordings (one word cut is visible), m:ss for long ones.
export function fmtPrecise(sec, total) {
  if ((total || sec) >= 600) return fmtTime(sec);
  const t = Math.max(0, Math.round((sec || 0) * 10) / 10);
  const m = Math.floor(t / 60), s = (t - m * 60).toFixed(1);
  return `${m}:${s.padStart(4, "0")}`;
}

let toastTimer = null;
export function toast(message, kind = "info") {
  const box = document.getElementById("toast");
  if (!box) return;
  box.textContent = message;
  box.className = `toast show toast-${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.className = "toast"; }, kind === "error" ? 6000 : 3200);
}
