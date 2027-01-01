"""Browser integration for a real entry point and a project with no transcription."""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scriptcut import config
from scriptcut.server.state import Studio
from tests.server.helpers import make_project
from tests.ui.test_ui import browser


def demo_extension(folder):
    metadata = folder / "demo-1.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: demo\nVersion: 1\n")
    (metadata / "entry_points.txt").write_text("[scriptcut.extensions]\ndemo = demo:register\n")
    package = folder / "demo"
    package.mkdir()
    (package / "__init__.py").write_text("""
from pathlib import Path
from fastapi import APIRouter

def register(host):
    host.add_router(APIRouter(prefix="/api/ext/demo"))
    host.add_static("demo", Path(__file__).parent / "web")
    host.add_step("demo", "Demo", "review", "/ext/demo/step.js")
    host.add_export_option("demo_opt", "Demo option", True, lambda *args: None)
    host.set_caption_renderer("/ext/demo/renderer.js")
    host.add_review_tools("/ext/demo/tools.js")
""")
    web = package / "web"
    web.mkdir()
    (web / "step.js").write_text("""
export function render(main, ctx) {
  main.replaceChildren(ctx.h("h1", {text: "Demo page"}));
  return {async leave() {
    await new Promise(resolve => setTimeout(resolve, 120));
    window.__left = true;
  }};
}
""")
    (web / "tools.js").write_text("""
export function reviewTools({ h, button }) {
  const panel = h("p", {text: "Demo panel", hidden: true});
  return {buttons: [button("Demo tool", {onclick: () => { panel.hidden = !panel.hidden; }})], panels: [panel],
    update(project) { window.__toolProject = project.name; }};
}
""")
    (web / "renderer.js").write_text("""
export function attach(frame, player) {
  window.__rendererAttached = true;
  return {update() {}, time(t) { window.__time = t; },
    async flush() { window.__flushed = true; },
    destroy() { window.__destroyed = true; }};
}
""")


@pytest.fixture
def launch(tmp_path, monkeypatch):
    for name in ("projects", "media", "exports", "temp", "tools", "models", "runtime", "extensions"):
        monkeypatch.setenv(f"SCRIPTCUT_{name.upper()}_DIR", str(tmp_path / name))
    paths = config.paths().ensure()
    make_project(Studio(paths))
    processes = []

    def start(page, with_demo):
        if with_demo:
            demo_extension(paths.extensions)
        proc = subprocess.Popen([sys.executable, "-m", "scriptcut", "--port", "8631", "--no-browser"],
                                cwd=Path(__file__).resolve().parents[2], env=dict(os.environ))
        processes.append(proc)
        deadline = time.monotonic() + 30
        url = paths.runtime / "instance.url"
        while not url.exists() or not url.read_text():
            assert proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.1)
        page.route("**/api/setup/status", lambda route: route.fulfill(json={"ready": True}))
        page.set_default_timeout(6000)
        for _ in range(60):
            try:
                page.goto(url.read_text())
                break
            except Exception as exc:
                if "ERR_CONNECTION_REFUSED" not in str(exc):
                    raise
                time.sleep(0.1)
        page.locator(".recent-open").first.click()
        page.locator("#captions-switch").wait_for()
        assert page.locator("#export-slot [data-step=export]").is_enabled()
        return page.locator("#stepper .step-label").all_text_contents()

    yield start
    for proc in processes:
        proc.terminate()
        proc.wait(timeout=10)


def test_core_steps(browser, launch):
    page = browser.new_page()
    assert launch(page, False) == ["Projects", "Proofread"]
    page.close()


def test_extension_slots(browser, launch):
    page = browser.new_page()
    assert launch(page, True) == ["Projects", "Proofread", "Demo"]
    assert page.evaluate("window.__rendererAttached && window.__time === 0")
    assert page.evaluate("window.__toolProject") == "Test clip"
    page.get_by_role("button", name="Demo tool").click()
    assert page.get_by_text("Demo panel").is_visible()
    page.locator('[data-step="demo"]').click()
    page.get_by_text("Demo page").wait_for()
    assert page.evaluate("window.__flushed && window.__destroyed")
    page.locator('[data-step="export"]').click()
    option = page.get_by_role("switch", name="Demo option")
    option.wait_for()
    assert page.evaluate("window.__left")
    assert option.get_attribute("aria-checked") == "true"
    option.click()
    page.route("**/api/export", lambda route: route.fulfill(status=409, json={"detail": "Stopped test"}))
    with page.expect_request("**/api/export") as request:
        page.locator("#export-go").click()
    assert request.value.post_data_json["options"] == {"demo_opt": False}
    page.close()



def test_gate_comes_before_the_editor(browser, launch, tmp_path):
    folder = tmp_path / "extensions"
    demo_extension(folder)
    init = folder / "demo/__init__.py"
    init.write_text(init.read_text().replace('host.add_router(APIRouter(prefix="/api/ext/demo"))', """
    opened = []
    router = APIRouter(prefix="/api/ext/demo/gate")

    @router.post("/open")
    def open_gate():
        opened.append(True)
        return {}

    host.add_router(router)
    host.set_gate("/ext/demo/gate.js", lambda: bool(opened))
""".strip()))
    (folder / "demo/web/gate.js").write_text("""
export function render(main, { api, button }) {
  window.__stepsLoaded = document.querySelectorAll(".step").length;
  return new Promise(done => main.replaceChildren(button("Let me in", {onclick: async () => {
    await api.post("/api/ext/demo/gate/open");
    done();
  }})));
}
""")
    page = browser.new_page()
    page.add_init_script("""new MutationObserver(() => {
      const b = [...document.querySelectorAll("#app button")].find(b => b.textContent === "Let me in");
      if (b && !window.__gate) { window.__gate = true; b.click(); }
    }).observe(document, {subtree: true, childList: true})""")
    assert launch(page, False) == ["Projects", "Proofread", "Demo"]
    assert page.evaluate("window.__gate && window.__stepsLoaded === 0")
    page.close()
