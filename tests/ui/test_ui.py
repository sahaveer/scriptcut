"""UI tests in a real browser (Playwright driving the installed Edge or Chrome) at 1440x900 and 375x812.

The app runs as `python -m scriptcut` on a test port with its own empty work folders.
Screenshots go to docs/screenshots/.
"""
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.server.media_helpers import fixtures, need_model

pw = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
SHOTS = ROOT / "docs" / "screenshots"
DESKTOP = {"width": 1440, "height": 900}
PHONE = {"width": 375, "height": 812}
LONG = 600_000  # ms: transcription and export on a CPU


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    need_model()
    media = fixtures()
    work = tmp_path_factory.mktemp("ui")
    env = dict(os.environ)
    for name in ("projects", "media", "exports", "temp", "tools", "models", "runtime"):
        env[f"SCRIPTCUT_{name.upper()}_DIR"] = str(work / name)
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen([sys.executable, "-m", "scriptcut", "--port", "8610", "--no-browser"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    url, deadline = None, time.time() + 60
    while time.time() < deadline and url is None:
        line = proc.stdout.readline()
        match = re.search(r"(http://127\.0\.0\.1:\d+/\?t=\S+)", line or "")
        if match:
            url = match.group(1)
    if url is None:
        proc.kill()
        pytest.fail("ScriptCut did not start")
    time.sleep(0.8)
    yield {"url": url, "base": url.split("/?")[0], "media": media, "work": work}
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = None
        for channel in ("msedge", "chrome", None):
            try:
                b = p.chromium.launch(channel=channel, headless=True) if channel else p.chromium.launch(headless=True)
                break
            except Exception:
                continue
        if b is None:
            pytest.skip("no Chromium-based browser available")
        yield b
        b.close()


def open_page(browser, server, viewport):
    ctx = browser.new_context(viewport=viewport, device_scale_factor=1, has_touch=viewport is PHONE,
                              is_mobile=False)
    page = ctx.new_page()
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(server["url"])
    page.wait_for_selector("#app > *")
    return page, errors


def hide_save_path(page):
    """The pictures are public: no folder names from the PC that made them."""
    page.evaluate("() => { const e = document.querySelector('.save-path'); if (e) e.textContent = 'Videos\\\\Finished'; }")


def no_horizontal_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")


def small_buttons(page):
    return page.evaluate("""() => [...document.querySelectorAll('button, [role=button], a.btn, label.btn')]
        .filter(el => { const r = el.getBoundingClientRect(); const s = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden'; })
        .filter(el => el.getBoundingClientRect().height < 44 - 0.5)
        .map(el => (el.textContent || el.getAttribute('aria-label') || el.className).trim().slice(0, 40)
                   + ' ' + Math.round(el.getBoundingClientRect().height))""")


def time_saved(page):
    return page.inner_text("#time-saved")


# ------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone"])
def test_setup_gating(browser, server, viewport):
    page, errors = open_page(browser, server, viewport)
    status = page.request.get(f"{server['base']}/api/setup/status").json()
    status.update(
        ffmpeg={"ok": False, "source": None, "version": None},
        model={**status["model"], "ok": False},
        models=[{**model, "installed": False, "active": False, "fits_gpu": None} for model in status["models"]],
        active_model=None, device="cpu", gpu={"available": False, "name": None, "vram_gb": None},
        disk_free_gb=120.0, ready=False,
    )
    page.route("**/api/setup/status", lambda route: route.fulfill(json=status))
    page.reload()
    page.wait_for_selector(".setup")
    assert page.is_visible("text=Set up ScriptCut")
    assert page.query_selector(".dropzone") is None
    assert not page.is_visible("#stepper")
    assert no_horizontal_scroll(page)
    name = "desktop" if viewport is DESKTOP else "phone"
    page.screenshot(path=str(SHOTS / f"{name}-0-setup.png"))
    assert not errors, errors
    page.context.close()


def test_desktop_video_flow(browser, server):
    page, errors = open_page(browser, server, DESKTOP)
    page.wait_for_selector(".dropzone")
    page.screenshot(path=str(SHOTS / "desktop-1-add.png"))
    page.set_input_files("#file-input", str(server["media"] / "talk.mp4"))
    page.wait_for_selector(".progress-card")
    page.screenshot(path=str(SHOTS / "desktop-2-first-cut.png"))
    page.wait_for_selector(".transcript-body .w", timeout=LONG)

    # a left click plays from the word and never cuts; the same for a pause
    before = time_saved(page)
    word_id = page.locator(".w:not(.is-cut)").nth(3).get_attribute("data-id")
    word = page.locator(f'.w[data-id="{word_id}"]')
    playing = "() => !document.querySelector('video.media').paused"
    word.click()
    page.wait_for_function(playing)
    page.click(".play-btn")
    page.locator(".pause:not(.is-cut)").first.click()
    page.wait_for_function(playing)
    page.click(".play-btn")
    page.wait_for_timeout(700)
    assert time_saved(page) == before and "is-cut" not in word.get_attribute("class")

    # right click cuts, and brings back
    word.click(button="right")
    page.wait_for_selector(f'.w.is-cut[data-id="{word_id}"]', timeout=10_000)
    word.click(button="right")
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText === b", arg=before)
    pause = page.locator(".pause:not(.is-cut)").first
    pause = page.locator(f'.pause[data-pause="{pause.get_attribute("data-pause")}"]')
    for state in (True, False):
        pause.click(button="right")
        page.wait_for_function("([i, cut]) => document.querySelector(`.pause[data-pause='${i}']`).classList.contains('is-cut') === cut",
                               arg=[pause.get_attribute("data-pause"), state])

    # double click edits the text: Escape cancels, Enter saves
    original = word.inner_text()
    word.dblclick()
    page.locator(".word-editor").fill("Nope")
    page.keyboard.press("Escape")
    assert word.inner_text() == original and page.locator(".word-editor").count() == 0
    word.dblclick()
    page.locator(".word-editor").fill("Edited")
    page.keyboard.press("Enter")
    page.wait_for_function("(id) => document.querySelector(`.w[data-id='${id}']`).innerText === 'Edited'", arg=word_id)
    page.keyboard.press("Control+z")
    page.wait_for_function("([id, t]) => document.querySelector(`.w[data-id='${id}']`).innerText === t", arg=[word_id, original])
    assert page.evaluate("document.querySelector('video.media').paused")

    # Ctrl+Z restores a cut word, Ctrl+Y cuts it again
    word.click(button="right")
    page.wait_for_selector(f'.w.is-cut[data-id="{word_id}"]')
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText !== b", arg=before)
    page.keyboard.press("Control+z")
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText === b", arg=before)
    assert "is-cut" not in word.get_attribute("class")
    page.keyboard.press("Control+y")
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText !== b", arg=before)
    page.keyboard.press("Control+z")
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText === b", arg=before)

    # drag-select, Backspace cuts, Enter restores
    a, b = page.locator(".w").nth(6), page.locator(".w").nth(9)
    a.hover()
    page.mouse.down()
    b.hover()
    page.mouse.up()
    page.wait_for_selector(".selbar:not([hidden])")
    page.keyboard.press("Backspace")
    page.wait_for_function("() => document.querySelectorAll('.w.is-cut').length >= 4")
    cut_now = page.locator(".w.is-cut").count()
    a.hover()
    page.mouse.down()
    b.hover()
    page.mouse.up()
    page.wait_for_selector(".selbar:not([hidden])")
    page.keyboard.press("Enter")
    page.wait_for_function(f"() => document.querySelectorAll('.w.is-cut').length <= {cut_now - 4}")

    # right click inside a selection cuts all of it
    a.hover()
    page.mouse.down()
    b.hover()
    page.mouse.up()
    page.wait_for_selector(".selbar:not([hidden])")
    page.screenshot(path=str(SHOTS / "desktop-3a-selection.png"))
    b.click(button="right")
    page.wait_for_function(f"() => document.querySelectorAll('.w.is-cut').length >= {cut_now}")

    # "Kept only" hides what is cut and changes nothing
    now = time_saved(page)
    page.get_by_role("radio", name="Kept only").click()
    assert not page.locator(".w.is-cut").first.is_visible()
    assert time_saved(page) == now
    page.get_by_role("radio", name="All words").click()
    assert page.locator(".w.is-cut").first.is_visible()

    # Restore all asks first; the one clean-up button cuts long pauses and retakes
    page.once("dialog", lambda d: d.dismiss())
    page.click("#restore-all")
    assert time_saved(page) == now
    page.once("dialog", lambda d: d.accept())
    page.click("#restore-all")
    page.wait_for_function("() => !document.querySelector('.w.is-cut, .pause.is-cut')")
    assert page.is_disabled("#restore-all")
    page.click("#cut-silences")
    page.wait_for_function("() => document.querySelectorAll('.pause.is-cut').length > 0")
    assert page.locator(".w.is-cut").count() > 0                       # the repeated take goes too
    assert page.is_disabled(".sug-toggle")                             # so it is no longer suggested
    page.click("text=Undo")                                            # one step for all of it
    page.wait_for_function("() => !document.querySelector('.w.is-cut, .pause.is-cut')")
    assert "Words cut 0 /" in page.inner_text("#statusbar")

    # suggestions
    toggle = page.locator(".sug-toggle")
    if toggle.is_enabled():
        n = page.locator(".sug").count()
        toggle.click()
        page.screenshot(path=str(SHOTS / "desktop-3b-suggestions.png"))
        page.locator(".sug").first.get_by_role("button", name="Accept").click()
        page.wait_for_function(f"() => document.querySelectorAll('.sug').length === {n - 1}")
    else:
        pytest.fail("the talk fixture should produce at least one repeated-take suggestion")

    # pacing
    page.click("[data-pacing=tight]")
    page.wait_for_selector("[data-pacing=tight][aria-checked=true]")

    # captions on -> overlay visible
    page.click("#captions-switch")
    page.wait_for_selector(".caption-overlay:not([hidden])")
    page.click(".tile-neon")
    page.wait_for_selector(".caption-overlay[data-preset=neon]")

    # Space plays and pauses
    page.locator(".time-saved").click()
    page.evaluate("document.activeElement.blur()")
    page.keyboard.press("Space")
    page.wait_for_function("() => !document.querySelector('video.media').paused")
    time.sleep(0.6)
    page.keyboard.press("Space")
    page.wait_for_function("() => document.querySelector('video.media').paused")

    page.screenshot(path=str(SHOTS / "desktop-3-review.png"))
    assert no_horizontal_scroll(page)

    # export
    page.click('[data-step="export"]')
    page.wait_for_selector("#export-go")
    page.click("#export-go")
    page.get_by_role("button", name="Open folder").wait_for(timeout=LONG)
    hide_save_path(page)
    page.screenshot(path=str(SHOTS / "desktop-4-export.png"))
    exports = list((server["work"] / "exports").rglob("*.mp4"))
    assert exports and not any(".part" in p.name for p in exports)
    assert not errors, errors
    page.context.close()


def test_phone_audio_first_flow(browser, server):
    page, errors = open_page(browser, server, PHONE)
    page.wait_for_selector(".dropzone, .review")
    if page.query_selector(".dropzone") is None:  # the last project reopens; go back to step 1
        page.click('[data-step="add"]')
        page.wait_for_selector(".dropzone")
    assert no_horizontal_scroll(page)
    assert small_buttons(page) == []
    page.screenshot(path=str(SHOTS / "phone-1-add.png"), full_page=True)
    page.set_input_files("#file-input", str(server["media"] / "talk.mp3"))
    page.wait_for_selector(".audio-panel:not([hidden])")
    page.get_by_role("radio", name="Vertical 9:16").wait_for()
    page.get_by_role("button", name="Start AI first cut").click()
    page.wait_for_selector(".transcript-body .w", timeout=LONG)
    page.wait_for_selector(".notice:not([hidden])")
    assert page.is_visible("text=Add the matching video when you're on your computer.")
    assert no_horizontal_scroll(page)
    assert small_buttons(page) == [], small_buttons(page)

    before = time_saved(page)
    # a tap selects; Cut and Restore do the edit
    ids = [page.locator(".w:not(.is-cut)").nth(i).get_attribute("data-id") for i in (2, 3)]
    first, second = (page.locator(f'.w[data-id="{i}"]') for i in ids)
    first.tap()
    page.wait_for_selector(".selbar:not([hidden])")
    page.wait_for_timeout(500)
    second.tap()
    assert time_saved(page) == before and page.locator(".w.is-sel").count() == 2
    assert small_buttons(page) == [], small_buttons(page)
    page.screenshot(path=str(SHOTS / "phone-3a-selection.png"))
    page.locator(".selbar").get_by_role("button", name="Cut").tap()
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText !== b", arg=before)
    first.tap()
    page.wait_for_timeout(500)
    second.tap()
    page.locator(".selbar").get_by_role("button", name="Restore").tap()
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText === b", arg=before)
    page.locator(".pause:not(.is-cut)").first.tap()
    page.locator(".selbar").get_by_role("button", name="Cut").tap()
    page.wait_for_function("(b) => document.querySelector('#time-saved').innerText !== b", arg=before)
    page.screenshot(path=str(SHOTS / "phone-3-review.png"), full_page=True)

    # export is blocked until the video is attached
    page.get_by_role("button", name="Continue to export").click()
    page.wait_for_selector("text=Attach the video first")
    assert small_buttons(page) == []
    page.get_by_role("button", name="Back to review").click()

    cut_ids = page.eval_on_selector_all(".w.is-cut", "els => els.map(e => e.dataset.id)")
    page.set_input_files("#attach-input", str(server["media"] / "talk.mp4"))
    page.wait_for_selector(".notice", state="hidden", timeout=LONG)
    assert page.eval_on_selector_all(".w.is-cut", "els => els.map(e => e.dataset.id)") == cut_ids
    page.get_by_role("button", name="Continue to export").click()
    page.wait_for_selector("#export-go")
    assert small_buttons(page) == [], small_buttons(page)
    assert no_horizontal_scroll(page)
    hide_save_path(page)
    page.screenshot(path=str(SHOTS / "phone-4-export.png"), full_page=True)
    assert not errors, errors
    page.context.close()


def test_transcript_renders_10000_words_fast(browser, server):
    page, errors = open_page(browser, server, DESKTOP)
    ms = page.evaluate("""async () => {
        const { createTranscript } = await import('/js/transcript.js');
        const words = [], pauses = [];
        for (let i = 0; i < 10000; i++) {
            const s = i * 0.4;
            words.push({ id: i + 1, word: i % 12 === 11 ? 'end.' : 'word', start: s, end: s + 0.3, is_deleted: i % 7 === 0 });
            if (i % 50 === 49) pauses.push({ index: pauses.length, start: s + 0.3, end: s + 1.5, is_deleted: false, kind: 'silence' });
        }
        const box = document.createElement('div');
        box.className = 'transcript-pane';
        document.body.append(box);
        const t = createTranscript(box, { onCut() {}, onPause() {}, onSeek() {}, onFixWord() {} });
        const t0 = performance.now();
        t.render({ project_id: 'x', words, pauses });
        box.getBoundingClientRect();
        const first = performance.now() - t0;
        words[5].is_deleted = true;
        const t1 = performance.now();
        t.render({ project_id: 'x', words, pauses });
        return { first, update: performance.now() - t1, count: box.querySelectorAll('.w').length };
    }""")
    assert ms["count"] == 10000
    assert ms["first"] < 1000, ms
    assert ms["update"] < 250, ms
    assert not errors, errors
    page.context.close()
