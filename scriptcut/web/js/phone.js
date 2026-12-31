// Phone editing: turn it on, then open the address on the phone and type the code.
import { api } from "./api.js";
import { h, button, clear } from "./dom.js";

export function setupPhone(trigger, panel) {
  const close = () => { panel.hidden = true; trigger.setAttribute("aria-expanded", "false"); };

  function paint(status, error = "") {
    clear(panel);
    const act = button(status.on ? "Turn off" : "Turn on", { kind: status.on ? "secondary" : "primary" });
    act.addEventListener("click", async () => {
      act.disabled = true;
      try { paint(await api.post(status.on ? "/api/phone/stop" : "/api/phone/start")); }
      catch (err) { paint(status, err.message); }
      panel.querySelector("button").focus();
    });
    panel.append(h("h2", { id: "phone-h", text: "Edit on your phone" }));
    if (status.on) {
      panel.append(h("p", { class: "muted", text: "With Tailscale on, open this address on your phone and type the code." }),
        h("dl", { class: "phone-facts" }, h("dt", { text: "Address" }), h("dd", { class: "phone-value", text: status.address }),
          h("dt", { text: "Code" }), h("dd", { class: "phone-value phone-code", text: `${status.code.slice(0, 4)} ${status.code.slice(4)}` })),
        h("p", { class: "muted", text: "Keep this PC on and ScriptCut open. If Windows asks about the network, choose Allow. A new code is made each time you turn this on." }));
    } else {
      panel.append(h("p", { class: "muted", text: "Uses your own free Tailscale account to connect your phone to this PC. Your videos stay on this PC." }),
        h("p", { class: "muted", text: "Install Tailscale on both and sign in to the same account. It is off each time ScriptCut starts." }));
    }
    panel.append(h("p", { class: "error-text", role: "alert", text: error }),
      h("div", { class: "phone-actions" }, act, button("Close", { kind: "ghost", onclick: () => { close(); trigger.focus(); } })));
  }

  trigger.addEventListener("click", async () => {
    if (!panel.hidden) return close();
    try { paint(await api.get("/api/phone/status")); } catch (err) { paint({ on: false }, err.message); }
    panel.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    panel.querySelector("button").focus();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !panel.hidden) { close(); trigger.focus(); } });
}
