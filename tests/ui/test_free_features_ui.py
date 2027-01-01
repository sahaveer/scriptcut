"""Frame shape, several clips, export choices, the export bar and phone editing in a real browser.
The server runs in this process with fixed words instead of the speech model, so this is quick."""
import re
import threading
import time

import pytest

from scriptcut import config
from scriptcut.server import phone, routes_media
from scriptcut.server.app import create_app
from scriptcut.setup import tools
from tests.server.conftest import TOKEN
from tests.server.test_free_features import WORDS, media  # noqa: F401  (fixture)
from tests.ui.test_ui import DESKTOP, PHONE, SHOTS, browser, hide_save_path, no_horizontal_scroll, open_page, small_buttons  # noqa: F401


@pytest.fixture(scope="module")
def server(tmp_path_factory, media):  # noqa: F811
    import uvicorn
    from scriptcut.__main__ import bind_free_port

    class Heard:
        def transcribe(self, path, progress=None):
            return {"words": [{"id": i + 1, "word": w, "start": 0.5 + i * 0.6, "end": 1.0 + i * 0.6, "confidence": 1.0,
                               "is_deleted": False} for i, w in enumerate(WORDS)], "silences": []}

    work = tmp_path_factory.mktemp("free_ui")
    paths = config.Paths(*(work / n for n in ("projects", "media", "exports", "temp", "tools", "models", "runtime",
                                              "extensions"))).ensure()
    patch = pytest.MonkeyPatch()
    patch.setattr(routes_media, "transcriber", lambda models=None: Heard())
    patch.setattr(phone, "tailscale_address", lambda: "127.0.0.2")
    real = tools.status
    patch.setattr(tools, "status", lambda **k: {**real(**k), "ready": True})
    sock = bind_free_port(8630)
    port = sock.getsockname()[1]
    app = create_app(paths, TOKEN, port=port)
    srv = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    threading.Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True).start()
    deadline = time.time() + 30
    while not srv.started and time.time() < deadline:
        time.sleep(0.05)
    base = f"http://127.0.0.1:{port}"
    yield {"url": f"{base}/?t={TOKEN}", "base": base, "media": media, "app": app}
    app.state.phone.stop()
    srv.should_exit = True
    patch.undo()


def crop(page):
    return page.evaluate("""() => { const f = document.querySelector('.frame').getBoundingClientRect(),
        v = document.querySelector('video.media').getBoundingClientRect();
        return [(f.left - v.left) / v.width, f.width / v.width, f.width / f.height, v.width / v.height]; }""")


def test_shape_clips_and_export(browser, server):  # noqa: F811
    page, errors = open_page(browser, server, DESKTOP)
    page.set_input_files("#file-input", [str(server["media"] / "wide.mp4"), str(server["media"] / "tall.mp4")])
    page.wait_for_selector(".review", timeout=60_000)
    assert "2 clips: wide, tall" in page.inner_text(".frame-row")
    assert page.locator(".transcript-body .w").count() == 10

    # The preview shows exactly the part that the export keeps, and follows a drag.
    page.click('[data-shape="9:16"]')
    page.wait_for_selector("video.media.is-cropped")
    page.wait_for_function("() => document.querySelector('video.media').readyState >= 1")
    left, width, frame, file = crop(page)
    assert abs(frame - 202 / 360) < 0.02 and abs(file - 16 / 9) < 0.02 and abs(left + width / 2 - 0.5) < 0.01
    page.locator("#frame-position").evaluate("e => { e.value = 0; e.dispatchEvent(new Event('input')); }")
    assert abs(crop(page)[0]) < 0.01
    page.locator("#frame-position").evaluate("e => e.dispatchEvent(new Event('change'))")
    page.wait_for_function("() => document.querySelector('.save-state').textContent === 'Saved'")
    assert abs(crop(page)[0]) < 0.01
    page.locator(".w").nth(7).click()                                # a word of the second, upright clip
    page.wait_for_function("() => document.querySelector('video.media').currentTime > 4.2")
    page.wait_for_timeout(300)
    left, width, *_ = crop(page)
    assert abs(left - 0.342) < 0.02 and abs(width - 0.316) < 0.02      # between the black bars
    page.keyboard.press("Space")
    page.screenshot(path=str(SHOTS / "desktop-3c-frame.png"))
    assert no_horizontal_scroll(page)

    page.set_input_files("#clip-input", str(server["media"] / "wide2.mp4"))
    page.wait_for_function("() => document.querySelectorAll('.transcript-body .w').length === 15", timeout=60_000)
    page.click("text=Undo")
    page.wait_for_function("() => document.querySelectorAll('.transcript-body .w').length === 10")

    page.click('[data-step="export"]')
    page.wait_for_selector("#export-go:not([disabled])")
    page.wait_for_function("() => document.querySelector('.export-space').textContent.includes('needed')")
    page.wait_for_selector(".clean-setup >> text=Install")
    assert page.is_visible("text=For a good mic in a quiet room") and page.is_visible(".clean-setup >> text=For echo, fan or street noise")
    assert not page.is_visible(".switch:has-text('Clean voice')")
    page.click("text=Lossless master")
    assert page.is_visible("text=Your frame shape is not used") and not page.is_visible(".switch:has-text('Enhance')")
    page.click('.export-format >> text=MP4')
    mine = server["media"].parent / "A long folder name for my finished videos" / "Reels"
    mine.mkdir(parents=True, exist_ok=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("scriptcut.server.folder_picker.pick", lambda title: str(mine))
        page.click(".save-to >> text=Change")
        page.wait_for_function("f => document.querySelector('.save-path').textContent === f", arg=str(mine))
    for size in ({"width": 375, "height": 812}, DESKTOP):
        page.set_viewport_size(size)
        card, row = (page.locator(s).bounding_box() for s in (".export.card", ".save-to"))
        assert no_horizontal_scroll(page) and row["height"] <= 50 and row["x"] + row["width"] <= card["x"] + card["width"]
        if size["width"] == 375:
            hide_save_path(page)
            page.screenshot(path=str(SHOTS / "narrow-4a-export-choices.png"))
    hide_save_path(page)
    page.screenshot(path=str(SHOTS / "desktop-4a-export-choices.png"))
    page.click(".save-to >> text=Reset")
    page.wait_for_selector(".save-to >> text=Reset", state="hidden")

    # Minimise: leave the screen, the bar follows, also after a refresh.
    page.click("#export-go")
    page.click("text=Open another project", timeout=10_000)
    page.wait_for_selector("#export-bar:not([hidden])")
    page.wait_for_selector(".dropzone")
    page.reload()
    page.wait_for_selector("#export-bar:not([hidden])")
    page.wait_for_selector("#export-bar >> text=Saved wide_v1.mp4", timeout=60_000)
    page.screenshot(path=str(SHOTS / "desktop-5-export-bar.png"))
    page.click("#export-bar >> text=Dismiss")
    page.wait_for_selector("#export-bar", state="hidden")

    # Finished while the Export screen is open: shown there, not in the bar.
    page.click('[data-step="export"]')
    page.click("#export-go:not([disabled])")
    page.get_by_role("button", name="Open folder").wait_for(timeout=60_000)
    assert page.is_visible("text=Saved wide_v2.mp4") and not page.is_visible("#export-bar")
    page.click('[data-step="review"]')
    page.wait_for_selector(".review")
    assert not page.is_visible("#export-bar")
    assert not errors, errors
    page.context.close()


def test_export_works_without_the_clean_voice_status(browser, server):  # noqa: F811
    page, errors = open_page(browser, server, DESKTOP)
    if page.query_selector(".review") is None:
        page.set_input_files("#file-input", str(server["media"] / "wide.mp4"))
        page.wait_for_selector(".review", timeout=60_000)
    page.route("**/api/setup/status", lambda route: route.fulfill(json={"ready": True}))
    page.click('[data-step="export"]')
    page.wait_for_selector("#export-go:not([disabled])")
    assert not page.is_visible("text=Clean voice")
    assert not errors, errors
    page.context.close()


def test_phone_editing(browser, server):  # noqa: F811
    page, errors = open_page(browser, server, DESKTOP)
    page.click("#phone-btn")
    page.click("#phone-panel >> text=Turn on")
    page.wait_for_selector(".phone-code")
    address, code = page.locator(".phone-value").all_inner_texts()
    page.screenshot(path=str(SHOTS / "desktop-6-phone.png"))

    ctx = browser.new_context(viewport=PHONE, has_touch=True)
    mobile = ctx.new_page()
    problems = []
    mobile.on("pageerror", lambda e: problems.append(str(e)))
    for _ in range(30):
        try:
            mobile.goto(address)
            break
        except Exception:
            time.sleep(0.2)
    mobile.screenshot(path=str(SHOTS / "phone-6-code.png"))
    assert no_horizontal_scroll(mobile)
    mobile.fill("#code", "123")
    mobile.click("text=Continue")
    mobile.wait_for_selector("text=That code is not right")
    mobile.fill("#code", code)
    mobile.click("text=Continue")
    mobile.wait_for_selector(".review, .dropzone")
    if mobile.query_selector(".review") is None:
        mobile.set_input_files("#file-input", str(server["media"] / "wide.mp4"))
        mobile.wait_for_selector(".review", timeout=60_000)
    assert mobile.locator("#phone-btn").is_hidden() and mobile.locator("#speech-model-btn").is_hidden()
    assert no_horizontal_scroll(mobile) and small_buttons(mobile) == [], small_buttons(mobile)
    mobile.screenshot(path=str(SHOTS / "phone-3b-frame.png"), full_page=True)
    mobile.get_by_role("button", name="Continue to export").click()
    mobile.wait_for_selector("#export-go:not([disabled])")
    mobile.wait_for_selector("text=Install it from ScriptCut on your PC")
    assert small_buttons(mobile) == [], small_buttons(mobile)
    mobile.click("#export-go")
    mobile.get_by_role("link", name=re.compile("Download")).wait_for(timeout=60_000)
    assert mobile.get_by_role("button", name="Open folder").count() == 0
    assert no_horizontal_scroll(mobile)
    mobile.screenshot(path=str(SHOTS / "phone-4a-export-done.png"), full_page=True)
    page.click("#phone-panel >> text=Turn off")
    page.wait_for_selector("#phone-panel >> text=Turn on")
    assert mobile.evaluate("fetch('/api/projects').then(r => r.status, () => 0)") in (0, 400)
    assert not problems and not errors, (problems, errors)
    ctx.close()
    page.context.close()
