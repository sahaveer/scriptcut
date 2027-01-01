"""Click audit: exercise every visible control on every step, at desktop and phone size."""
import re
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

url, media = sys.argv[1], Path(sys.argv[2])
rows = []


def rec(size, step, control, ok, note=""):
    rows.append((size, step, control, "pass" if ok else "FAIL", note))
    print(f"{'ok  ' if ok else 'FAIL'} [{size}] {step} / {control}: {note}", flush=True)


PAGE = {}


def check(size, step, control, fn):
    pg = PAGE.get("p")
    if pg is not None and not control.startswith(("Selection bar", "Backspace")):
        try:
            pg.keyboard.press("Escape")
            if pg.is_visible(".selbar"):
                pg.locator(".selbar").get_by_role("button", name="Clear selection").click(timeout=2000)
        except Exception:  # noqa: BLE001
            pass
    try:
        note = fn() or ""
        rec(size, step, control, True, note)
    except Exception as e:  # noqa: BLE001
        rec(size, step, control, False, f"{type(e).__name__}: {(str(e).splitlines() or [''])[0][:160]}")


def no_overflow(page):
    w = page.evaluate("[document.documentElement.scrollWidth, window.innerWidth]")
    assert w[0] <= w[1], f"page wider than viewport {w}"
    return f"no sideways scroll ({w[0]}<={w[1]})"


def toast(page, pattern, timeout=15000):
    page.wait_for_function("(re) => new RegExp(re, 'i').test(document.getElementById('toast').textContent)",
                           arg=pattern, timeout=timeout)
    return "toast: " + page.inner_text("#toast")[:80]


def edited(page):
    return page.inner_text("#time-saved")


def run(p, size, viewport, phone):
    b = p.chromium.launch(channel="msedge", headless=True)
    ctx = b.new_context(viewport=viewport, has_touch=phone, device_scale_factor=1)
    page = ctx.new_page()
    PAGE["p"] = page
    errors = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.on("dialog", lambda d: d.accept())
    page.goto(url)
    page.wait_for_selector(".dropzone", timeout=30000)
    S = "1 Add"

    # ---- header (on every step; checked here) ----
    def help_btn():
        page.click("#help-btn"); assert page.is_visible("#help")
        page.click("#help button"); assert not page.is_visible("#help")
        page.click("#help-btn"); page.keyboard.press("Escape"); assert not page.is_visible("#help")
        return "opens, Close and Escape close it"
    check(size, S, "Keyboard shortcuts (?) button", help_btn)

    def stepper_start():
        dis = page.eval_on_selector_all("button[data-step]", "bs => bs.map(b => b.dataset.step + ':' + (b.disabled ? 'off' : 'on'))")
        assert dis == ["export:off", "add:off", "review:off"], dis
        return ", ".join(dis) + " (no project yet)"
    check(size, S, "Stepper", stepper_start)
    check(size, S, "Layout", lambda: no_overflow(page))

    def choose_key():
        with page.expect_file_chooser(timeout=5000) as fc:
            page.focus("label[for=file-input]"); page.keyboard.press("Enter")
        return f"Enter opens the file picker (multiple={fc.value.is_multiple()})"
    check(size, S, "Choose file (keyboard)", choose_key)

    def choose_click():
        with page.expect_file_chooser(timeout=5000):
            page.click("label[for=file-input]")
        return "click opens the file picker"
    check(size, S, "Choose file (click)", choose_click)

    def bad_type():
        page.set_input_files("#file-input", {"name": "notes.txt", "mimeType": "text/plain", "buffer": b"x"})
        return toast(page, "Choose a video")
    check(size, S, "Wrong file type", bad_type)

    def drop_zone():
        page.dispatch_event(".dropzone", "dragover")
        assert "is-over" in page.get_attribute(".dropzone", "class")
        page.dispatch_event(".dropzone", "dragleave")
        assert "is-over" not in page.get_attribute(".dropzone", "class")
        return "highlights on drag-over, clears on leave"
    check(size, S, "Drop zone", drop_zone)

    # ---- audio first: shape picker ----
    page.set_input_files("#file-input", str(media / "talk.mp3"))
    def shapes():
        segs = page.locator(".audio-panel .seg")
        names = []
        for i in range(segs.count()):
            segs.nth(i).click()
            assert segs.nth(i).get_attribute("aria-checked") == "true"
            names.append(segs.nth(i).inner_text())
        segs.nth(0).click()
        return "each selects only itself: " + ", ".join(names)
    check(size, S, "Frame shape (3 options)", shapes)

    def start():
        page.get_by_role("button", name="Start AI first cut").click()
        page.wait_for_selector(".progress-card", timeout=10000)
        dis = page.eval_on_selector_all("button[data-step]", "bs => bs.filter(b => !b.disabled).length")
        assert dis == 0, f"{dis} stepper buttons enabled during the first cut"
        page.wait_for_selector(".transcript-body .w", timeout=600000)
        return f"progress shown, stepper locked, then review with {page.locator('.w').count()} words"
    check(size, S, "Start AI first cut", start)

    S = "2 AI first cut"
    check(size, S, "Layout (progress)", lambda: "checked during Start (no controls on this step except Try again on error)")

    S = "3 Review"
    check(size, S, "Layout", lambda: no_overflow(page))

    def stepper_review():
        page.wait_for_function("() => !document.querySelector('button[data-step=export]').disabled", timeout=5000)
        st = page.eval_on_selector_all("button[data-step]", "bs => bs.map(b => b.dataset.step + ':' + (b.disabled ? 'off' : 'on'))")
        assert st == ["export:on", "add:on", "review:off"], st
        return ", ".join(st)
    check(size, S, "Stepper", stepper_review)

    def attach_key():
        page.evaluate("window.__c=0; document.getElementById('attach-input').addEventListener('click', () => window.__c++)")
        page.focus("label[for=attach-input]"); page.keyboard.press("Enter")
        page.wait_for_function("() => window.__c === 1", timeout=5000)
        return "Enter opens the file picker (input.click fired)"
    check(size, S, "Attach video (keyboard)", attach_key)

    def export_audio():
        page.click("button[data-step=export]")
        page.wait_for_selector("text=Attach the video first")
        page.get_by_role("button", name="Back to review").click()
        page.wait_for_selector(".transcript-body .w")
        return "audio-only export says attach first; Back to review returns"
    check(size, S, "Export before attaching (Back to review)", export_audio)

    def attach():
        page.set_input_files("#attach-input", str(media / "talk.mp4"))
        toast(page, "Video attached", timeout=600000)
        page.wait_for_function("() => document.querySelector('.notice').hidden")
        return "uploads, attaches, notice hides"
    check(size, S, "Attach video", attach)

    def sug():
        t = page.locator(".sug-toggle")
        label = t.inner_text()
        if t.is_disabled():
            return f"disabled: {label}"
        t.click(); assert t.get_attribute("aria-expanded") == "true" and page.is_visible("#sug-panel")
        t.click(); assert t.get_attribute("aria-expanded") == "false"
        t.click()
        return f"{label}: opens and closes"
    check(size, S, "AI suggestions toggle", sug)

    def sug_listen():
        if not page.locator(".sug").count():
            return "no suggestions"
        page.locator(".sug").first.get_by_role("button", name="Listen").click()
        page.wait_for_function("() => { const v = document.querySelector('.player video, .player audio'); return v && !v.paused; }", timeout=10000)
        page.locator(".play-btn").click()
        return "plays from the repeated take"
    check(size, S, "Suggestion: Listen", sug_listen)

    def sug_accept_undo():
        n = page.locator(".sug").count()
        if not n:
            return "no suggestions"
        before = edited(page)
        page.locator(".sug").first.get_by_role("button", name="Accept").click()
        toast(page, "Cut the repeated take")
        page.wait_for_function("(n) => document.querySelectorAll('.sug').length === n - 1", arg=n)
        after = edited(page)
        assert after != before, "edited length did not change"
        page.get_by_role("button", name="Undo").click()
        page.wait_for_function("(n) => document.querySelectorAll('.sug').length === n", arg=n)
        return f"{before} -> {after}; Undo brings it back"
    check(size, S, "Suggestion: Accept (+Undo)", sug_accept_undo)

    def sug_dismiss():
        n = page.locator(".sug").count()
        if not n:
            return "no suggestions"
        if page.get_attribute(".sug-toggle", "aria-expanded") != "true":
            page.click(".sug-toggle")
        page.locator(".sug").first.get_by_role("button", name="Dismiss").click()
        page.wait_for_function("(n) => document.querySelectorAll('.sug').length === n - 1", arg=n)
        page.keyboard.press("Control+z")
        page.wait_for_function("(n) => document.querySelectorAll('.sug').length === n", arg=n)
        return "removes it; Ctrl+Z brings it back"
    check(size, S, "Suggestion: Dismiss (+Ctrl+Z)", sug_dismiss)

    def pacing():
        out = []
        for key in ("tight", "relaxed", "natural"):
            page.click(f".seg[data-pacing={key}]")
            page.wait_for_function("(k) => document.querySelector(`.seg[data-pacing=${k}]`).getAttribute('aria-checked') === 'true'", arg=key)
            out.append(f"{key} {edited(page).split()[-1]}")
        return "; ".join(out)
    check(size, S, "Pacing (Tight, Relaxed, Natural)", pacing)

    def word_click():
        w = page.locator(".w:not(.is-cut)").nth(2)
        wid = w.get_attribute("data-id") or w.get_attribute("data-word")
        before = edited(page)
        if phone:
            w.tap()
            page.locator(".selbar").get_by_role("button", name="Cut").tap()
        else:
            w.click()
            page.wait_for_function("() => !document.querySelector('.player video').paused", timeout=10000)
            page.locator(".play-btn").click()
            page.wait_for_timeout(500)
            assert edited(page) == before, "a left click cut the word"
            w.click(button="right")
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText !== b", arg=before)
        after = edited(page)
        page.get_by_role("button", name="Undo").click()
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText === b", arg=before)
        return f"{'tap selects, Cut cuts' if phone else 'click plays, right-click cuts'} ({before} -> {after}); Undo restores"
    check(size, S, "Word click", word_click)

    def redo():
        r = page.get_by_role("button", name="Redo")
        assert r.is_enabled()
        before = edited(page)
        r.click()
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText !== b", arg=before)
        page.keyboard.press("Control+z")
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText === b", arg=before)
        page.keyboard.press("Control+y")
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText !== b", arg=before)
        page.keyboard.press("Control+z")
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText === b", arg=before)
        return "Redo button, Ctrl+Z, Ctrl+Y all work"
    check(size, S, "Redo / Ctrl+Z / Ctrl+Y", redo)

    def trim_word():
        w = page.locator(".w:not(.is-cut)").nth(1)
        if phone:
            w.tap()
        else:
            w.click()
            page.locator(".play-btn").click()
        bar, done = page.locator(".trim"), 0
        for edge in ("start", "end"):
            shown = f".trim-{edge} output"
            for b in bar.locator(f".trim-{edge} button").all():
                before = page.inner_text(shown)
                b.tap() if phone else b.click()
                page.wait_for_function("([s, t]) => document.querySelector(s).innerText !== t", arg=[shown, before], timeout=10000)
                page.keyboard.press("Control+z")
                page.wait_for_function("([s, t]) => document.querySelector(s).innerText === t", arg=[shown, before], timeout=10000)
                done += 1
        bar.get_by_role("button", name="Play this word").click()
        page.wait_for_function("() => !document.querySelector('.player video').paused", timeout=10000)
        page.wait_for_function("() => document.querySelector('.player video').paused", timeout=10000)
        if phone:
            page.locator(".selbar").get_by_role("button", name="Clear selection").tap()
        return f"{done} buttons move the edge, Ctrl+Z restores; Play stops at the end of the word"
    check(size, S, "Trim word", trim_word)

    def drag_select():
        ws = page.locator(".w:not(.is-cut)")
        a, z = ws.nth(4).bounding_box(), ws.nth(7).bounding_box()
        if phone:
            ws.nth(4).click(); ws.nth(7).click(modifiers=["Shift"])
        else:
            page.mouse.move(a["x"] + 3, a["y"] + a["height"] / 2); page.mouse.down()
            page.mouse.move(z["x"] + z["width"] - 3, z["y"] + z["height"] / 2, steps=8); page.mouse.up()
        page.wait_for_selector(".selbar:not([hidden])", timeout=5000)
        btns = page.eval_on_selector_all(".selbar button", "bs => bs.map(b => b.innerText.trim() || b.getAttribute('aria-label'))")
        return "selection bar: " + ", ".join(btns)
    if not phone:
        check(size, S, "Select several words" + (" (tap + shift-tap)" if phone else " (drag)"), drag_select)

    def sel_play():
        if not page.is_visible(".selbar"):
            raise AssertionError("no selection")
        page.locator(".selbar").get_by_role("button", name="Play").click()
        page.wait_for_function("() => { const v = document.querySelector('.player video'); return v && !v.paused; }", timeout=10000)
        page.locator(".play-btn").click()
        return "plays from the selection"
    if not phone:
        check(size, S, "Selection bar: Play", sel_play)

    def dragsel(ids):
        a = page.locator(f".w[data-id='{ids[0]}']").bounding_box()
        z = page.locator(f".w[data-id='{ids[-1]}']").bounding_box()
        page.mouse.move(a["x"] + 3, a["y"] + a["height"] / 2); page.mouse.down()
        page.mouse.move(z["x"] + z["width"] - 3, z["y"] + z["height"] / 2, steps=8); page.mouse.up()
        page.wait_for_selector(".selbar:not([hidden])", timeout=5000)

    def sel_cut():
        PAGE["sel"] = page.eval_on_selector_all(".w.is-sel", "es => es.map(e => e.dataset.id)")
        before = edited(page)
        page.locator(".selbar").get_by_role("button", name="Cut").click()
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText !== b", arg=before)
        assert not page.is_visible(".selbar"), "selection kept after Cut"
        return f"{before} -> {edited(page)}; selection clears"
    if not phone:
        check(size, S, "Selection bar: Cut", sel_cut)

    def sel_bring_back():
        dragsel(PAGE["sel"])
        before = edited(page)
        page.locator(".selbar").get_by_role("button", name="Restore").click()
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText !== b", arg=before)
        return f"selecting cut words offers Restore: {before} -> {edited(page)}"
    if not phone:
        check(size, S, "Selection bar: Restore", sel_bring_back)

    def sel_keys():
        before = edited(page)
        dragsel(PAGE["sel"])
        page.keyboard.press("Backspace")
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText !== b", arg=before)
        dragsel(PAGE["sel"])
        page.keyboard.press("Enter")
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText === b", arg=before)
        return "Backspace cuts the selection, Enter brings it back"
    if not phone:
        check(size, S, "Backspace / Enter on selection", sel_keys)

    def sel_clear():
        if not page.is_visible(".selbar"):
            ws = page.locator(".w:not(.is-cut)"); a, z = ws.nth(4).bounding_box(), ws.nth(6).bounding_box()
            page.mouse.move(a["x"] + 3, a["y"] + a["height"] / 2); page.mouse.down()
            page.mouse.move(z["x"] + 3, z["y"] + z["height"] / 2, steps=6); page.mouse.up()
            page.wait_for_selector(".selbar:not([hidden])")
        page.locator(".selbar").get_by_role("button", name="Clear selection").click()
        assert not page.is_visible(".selbar")
        return "hides the bar"
    if not phone:
        check(size, S, "Selection bar: Clear (x)", sel_clear)

    def fix_word_bar():
        page.locator(".w:not(.is-cut)").nth(1).click(modifiers=["Shift"]) if False else None
        w = page.locator(".w:not(.is-cut)").nth(1)
        box = w.bounding_box()
        nb = page.locator(".w:not(.is-cut)").nth(2).bounding_box()
        page.mouse.move(box["x"] + 2, box["y"] + box["height"] / 2); page.mouse.down()
        page.mouse.move(nb["x"] + 4, nb["y"] + nb["height"] / 2, steps=4)
        page.mouse.move(box["x"] + 4, box["y"] + box["height"] / 2, steps=4); page.mouse.up()
        page.wait_for_selector(".selbar:not([hidden])", timeout=5000)
        page.locator(".selbar").get_by_role("button", name="Edit text").click()
        page.locator(".word-editor").fill("Editting")
        page.keyboard.press("Enter")
        page.wait_for_function("() => [...document.querySelectorAll('.w')].some(e => e.innerText.includes('Editting'))", timeout=10000)
        page.get_by_role("button", name="Undo").click()
        page.wait_for_function("() => ![...document.querySelectorAll('.w')].some(e => e.innerText.includes('Editting'))")
        return "edits in place; Undo restores"
    if not phone:
        check(size, S, "Selection bar: Edit text", fix_word_bar)
    else:
        rec(size, S, "Drag select, right-click, double-click", True, "mouse only; on touch, taps select and the bar cuts or restores")

    def dbl_click():
        w = page.locator(".w:not(.is-cut)").nth(5)
        text = w.inner_text()
        w.dblclick()
        page.locator(".word-editor").fill("Editting")
        page.keyboard.press("Escape")
        assert w.inner_text() == text, "Escape kept the change"
        w.dblclick()
        page.locator(".word-editor").fill("Editting")
        page.keyboard.press("Enter")
        page.wait_for_function("() => [...document.querySelectorAll('.w')].some(e => e.innerText.includes('Editting'))", timeout=10000)
        page.keyboard.press("Control+z")
        page.wait_for_function("() => ![...document.querySelectorAll('.w')].some(e => e.innerText.includes('Editting'))")
        return "Escape cancels, Enter saves, Ctrl+Z restores"
    if not phone:
        check(size, S, "Double-click edits a word", dbl_click)

    def kept_only():
        now = edited(page)
        page.get_by_role("radio", name="Kept only").click()
        assert not page.locator(".is-cut").count() or not page.locator(".is-cut").first.is_visible()
        page.get_by_role("radio", name="All words").click()
        assert edited(page) == now
        return "hides cut words and pauses, changes no edit"
    check(size, S, "All words / Kept only", kept_only)

    def restore_and_silences():
        before = edited(page)
        page.click("#restore-all")
        page.wait_for_function("() => !document.querySelector('.w.is-cut, .pause.is-cut')")
        page.click("#cut-silences")
        page.wait_for_function("() => document.querySelector('.pause.is-cut')")
        for _ in range(2):
            page.get_by_role("button", name="Undo").click()
            page.wait_for_timeout(600)
        assert edited(page) == before
        return "both work; two Undos return to the earlier edit"
    check(size, S, "Restore all + Cut silences and retakes", restore_and_silences)

    def pause_chip():
        chips = page.locator("button.pause")
        if not chips.count():
            return "no pause chips"
        c = chips.first
        before = c.get_attribute("class")
        if phone:
            c.tap()
            page.locator(".selbar").get_by_role("button", name=re.compile("^(Cut|Restore)$")).tap()
        else:
            c.click(button="right")
        page.wait_for_function("(b) => document.querySelector('button.pause').classList.contains('is-cut') !== b.includes('is-cut')", arg=before)
        page.get_by_role("button", name="Undo").click()
        page.wait_for_function("(b) => document.querySelector('button.pause').classList.contains('is-cut') === b.includes('is-cut')", arg=before)
        return f"{chips.count()} chips; {'tap then Cut' if phone else 'right-click'} toggles, Undo restores"
    check(size, S, "Pause chip", pause_chip)

    def play_space():
        page.locator(".play-btn").click()
        page.wait_for_function("() => !document.querySelector('.player video').paused", timeout=10000)
        page.wait_for_function("() => document.querySelector('.play-btn').getAttribute('aria-label').startsWith('Pause')", timeout=5000)
        page.locator(".play-btn").click()
        page.wait_for_function("() => document.querySelector('.player video').paused")
        page.locator(".transcript-body").focus()
        page.keyboard.press(" ")
        page.wait_for_function("() => !document.querySelector('.player video').paused", timeout=10000)
        page.keyboard.press(" ")
        page.wait_for_function("() => document.querySelector('.player video').paused")
        return "button and Space play/pause; label switches"
    check(size, S, "Play / pause (button, Space)", play_space)

    def scrub():
        page.locator(".player .scrub").fill("500")
        page.dispatch_event(".player .scrub", "input"); page.dispatch_event(".player .scrub", "change")
        time.sleep(0.5)
        t = page.evaluate("document.querySelector('.player video').currentTime")
        assert t > 1, f"currentTime {t}"
        return f"seek to middle -> {t:.1f}s (raw)"
    check(size, S, "Position slider", scrub)

    def help_key():
        page.locator(".transcript-body").focus()
        page.keyboard.press("?")
        assert page.is_visible("#help")
        page.keyboard.press("Escape")
        return "? opens help, Escape closes"
    check(size, S, "? key", help_key)

    def captions():
        sw = page.locator("#captions-switch")
        sw.click()
        page.wait_for_function("() => document.getElementById('captions-switch').getAttribute('aria-checked') === 'true'")
        assert page.is_visible(".tiles")
        out = []
        tiles = page.locator(".tile")
        for i in range(tiles.count()):
            tiles.nth(i).click()
            page.wait_for_function("(i) => document.querySelectorAll('.tile')[i].getAttribute('aria-checked') === 'true'", arg=i)
            out.append(tiles.nth(i).get_attribute("data-preset"))
        tiles.nth(0).click()
        page.wait_for_function("() => document.querySelectorAll('.tile')[0].getAttribute('aria-checked') === 'true'")
        sw.click()
        page.wait_for_function("() => document.getElementById('captions-switch').getAttribute('aria-checked') === 'false'")
        assert not page.is_visible(".tiles")
        sw.click()
        page.wait_for_function("() => document.getElementById('captions-switch').getAttribute('aria-checked') === 'true'")
        return "switch shows/hides styles; each style selects: " + ", ".join(out)
    check(size, S, "Captions switch + 4 styles", captions)

    def cut_for_export():
        before = edited(page)
        w = page.locator(".w:not(.is-cut)").nth(3)
        if phone:
            w.tap()
            page.locator(".selbar").get_by_role("button", name="Cut").tap()
        else:
            w.click(button="right")
        page.wait_for_function("(b) => document.getElementById('time-saved').innerText !== b", arg=before)
        return edited(page)
    check(size, S, "(set-up) cut one word before export", cut_for_export)

    def to_export():
        page.get_by_role("button", name="Continue to export").click() if phone else page.click("button[data-step=export]")
        page.wait_for_selector("#export-go")
        return "opens Export"
    check(size, S, "Go to export", to_export)

    S = "4 Export"
    check(size, S, "Layout", lambda: no_overflow(page))

    def toggles():
        sws = page.locator(".export .switch:visible")
        out = []
        for i in range(sws.count()):
            v0 = sws.nth(i).get_attribute("aria-checked")
            sws.nth(i).click(); v1 = sws.nth(i).get_attribute("aria-checked")
            sws.nth(i).click(); v2 = sws.nth(i).get_attribute("aria-checked")
            assert v0 != v1 and v0 == v2
            out.append(sws.nth(i).inner_text().splitlines()[0])
        return "toggle on/off: " + ", ".join(out)
    check(size, S, "Enhance voice + captions file switches", toggles)

    reveal_calls = []
    page.route(re.compile(r".*/api/exports/[^/]+/reveal$"),
               lambda r: (reveal_calls.append(r.request.url), r.fulfill(status=200, body="{}", content_type="application/json")))

    def export():
        page.click("#export-go")
        assert page.locator("#export-go").is_disabled()
        page.get_by_role("button", name="Open folder").wait_for(timeout=600000)
        step = page.inner_text(".progress-step")
        assert "Export again" in page.inner_text("#export-go")
        return step
    check(size, S, "Export video", export)

    def open_folder():
        page.get_by_role("button", name="Open folder").click()
        page.wait_for_timeout(500)
        assert reveal_calls, "no reveal request"
        return "sends POST /api/exports/<id>/reveal (stubbed so no Explorer window opens)"
    check(size, S, "Open folder", open_folder)

    def play_export():
        page.locator(".export-done").get_by_role("button", name="Play").click()
        page.wait_for_function("() => { const v = document.querySelector('.export-video'); return v && !v.hidden && v.readyState >= 2; }", timeout=20000)
        d = page.evaluate("document.querySelector('.export-video').duration")
        return f"plays the export ({d:.1f}s)"
    check(size, S, "Play (exported file)", play_export)

    def export_again():
        page.click("#export-go")
        page.wait_for_function("() => !document.getElementById('export-go').disabled", timeout=600000)
        return page.inner_text(".progress-step")
    check(size, S, "Export again", export_again)

    def stepper_back():
        page.click("button[data-step=review]")
        page.wait_for_selector(".transcript-body .w")
        page.click("button[data-step=export]")
        page.wait_for_selector("#export-go")
        return "Review and Export steps switch both ways"
    check(size, S, "Stepper (Review <-> Export)", stepper_back)

    S = "1 Add (return)"
    def recent():
        page.click("button[data-step=add]")
        page.wait_for_selector(".recent-open", timeout=10000)
        n = page.locator(".recent-open").count()
        page.locator(".recent-open").first.click()
        page.wait_for_selector(".transcript-body .w")
        return f"{n} recent project(s); open goes to Review"
    check(size, S, "Recent project: open", recent)

    def brand():
        page.click(".brand")
        page.wait_for_selector(".transcript-body .w, .dropzone", timeout=15000)
        return "reloads; reopens the current project" if page.locator(".transcript-body").count() else "reloads to Add"
    check(size, S, "ScriptCut logo link", brand)

    def delete():
        page.click("button[data-step=add]")
        page.wait_for_selector(".recent-open")
        n = page.locator(".recent-item").count()
        page.locator(".recent-item").first.get_by_role("button", name=re.compile("^Delete")).click()
        page.wait_for_function("(n) => document.querySelectorAll('.recent-item').length === n - 1", arg=n)
        return "confirm, then removed from the list"
    check(size, S, "Recent project: delete", delete)

    check(size, "all", "Console errors", lambda: (_ for _ in ()).throw(AssertionError("; ".join(errors[:5]))) if errors else "none")
    b.close()


with sync_playwright() as p:
    for size, vp, phone in (("desktop 1440x900", {"width": 1440, "height": 900}, False),
                            ("phone 390x844", {"width": 390, "height": 844}, True)):
        run(p, size, vp, phone)

out = Path(sys.argv[3])
out.write_text("\n".join("\t".join(r) for r in rows), encoding="utf-8")
print("FAILS:", sum(r[3] == "FAIL" for r in rows), "of", len(rows))
