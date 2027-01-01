"""Trimming a word's start and end by frames, with a mouse and on a touch screen."""
from tests.server.test_free_features import media  # noqa: F401  (fixture)
from tests.ui.test_free_features_ui import server  # noqa: F401  (fixture)
from tests.ui.test_ui import DESKTOP, PHONE, SHOTS, browser, no_horizontal_scroll, open_page, small_buttons  # noqa: F401


def open_clip(browser, server, viewport):  # noqa: F811
    page, errors = open_page(browser, server, viewport)
    page.wait_for_selector(".dropzone, .review")
    if page.query_selector(".dropzone") is None:  # the last project reopens; start from a fresh copy
        page.click('[data-step="add"]')
        page.wait_for_selector(".dropzone")
    page.set_input_files("#file-input", str(server["media"] / "wide.mp4"))
    page.wait_for_selector(".review", timeout=60_000)
    return page, errors


def wait_time(page, edge, text):
    page.wait_for_function("([e, t]) => document.querySelector(`.trim-${e} output`).textContent === t", arg=[edge, text])


def step(page, name):
    return page.locator(".trim").get_by_role("button", name=name, exact=True)


def test_mouse(browser, server):  # noqa: F811
    page, errors = open_clip(browser, server, DESKTOP)
    assert step(page, "End 1 frame later").is_disabled()
    page.locator(".w").nth(1).click()                                 # plays from the word and picks it
    page.wait_for_function("() => !document.querySelector('video.media').paused")
    page.click(".play-btn")
    assert page.locator(".w.is-picked").inner_text() == page.inner_text(".trim-word") == "we"
    wait_time(page, "start", "1.100s")

    assert page.locator(".trim").bounding_box()["height"] < 50          # one line at 1440
    step(page, "Start 5 frames later").click()
    wait_time(page, "start", "1.267s")
    for _ in range(3):                                                # quick clicks all count
        step(page, "End 1 frame earlier").click()
    wait_time(page, "end", "1.501s")
    assert page.evaluate("document.activeElement.getAttribute('aria-label')") == "End 1 frame earlier"
    assert page.locator(".w.is-cut, .pause.is-cut").count() == 0
    page.screenshot(path=str(SHOTS / "desktop-3d-trim.png"))
    page.keyboard.press("Control+z")
    wait_time(page, "end", "1.534s")

    # plays only this word, then stops
    page.get_by_role("button", name="Play this word").click()
    page.wait_for_function("() => !document.querySelector('video.media').paused")
    page.wait_for_function("() => document.querySelector('video.media').paused", timeout=3000)
    assert 1.4 < page.evaluate("document.querySelector('video.media').currentTime") < 1.75

    # the pause before the first word follows the trim: its length changes, and a very short one goes away
    page.locator(".w").nth(0).click()
    page.click(".play-btn")
    chip = page.locator(".pause").first
    assert chip.inner_text() == "0.5s"
    step(page, "Start 5 frames later").click()
    page.wait_for_function("() => document.querySelector('.pause')?.innerText === '0.7s'")
    for _ in range(2):
        step(page, "Start 5 frames earlier").click()
    page.wait_for_function("() => !document.querySelector('.pause')")
    assert page.locator(".w.is-picked").inner_text() == "First"

    # several selected words: nothing to trim
    a, b = page.locator(".w").nth(1), page.locator(".w").nth(3)
    a.hover()
    page.mouse.down()
    b.hover()
    page.mouse.up()
    assert step(page, "End 1 frame later").is_disabled() and page.locator(".w.is-picked").count() == 0
    assert no_horizontal_scroll(page)
    assert not errors, errors
    page.context.close()


def test_touch(browser, server):  # noqa: F811
    page, errors = open_clip(browser, server, PHONE)
    assert not page.is_visible(".trim")
    page.locator(".w").nth(1).tap()
    page.wait_for_selector(".selbar .trim")
    page.wait_for_function("""() => document.querySelector('.w.is-sel').getBoundingClientRect().bottom
        < document.querySelector('.selbar').getBoundingClientRect().top""", timeout=3000)
    step(page, "End 1 frame earlier").tap()
    wait_time(page, "end", "1.567s")
    assert page.locator(".w.is-sel").inner_text() == "we"
    step(page, "Start 5 frames later").tap()
    wait_time(page, "start", "1.267s")
    assert small_buttons(page) == [] and no_horizontal_scroll(page)
    page.screenshot(path=str(SHOTS / "phone-3b-trim.png"))
    page.wait_for_timeout(500)
    page.locator(".w").nth(2).tap()                                   # two words: only Cut, Restore and Play
    assert not page.is_visible(".trim")
    assert not errors, errors
    page.context.close()
