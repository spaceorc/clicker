"""Tests for the Playwright browser controller."""

import pytest

from browser.controller import normalize_key


@pytest.mark.unit
@pytest.mark.parametrize(("key", "expected"), [
    ("alt+ArrowLeft", "Alt+ArrowLeft"),
    ("ctrl+shift+a", "Control+Shift+a"),
    ("cmd+A", "Meta+A"),
    ("option+Tab", "Alt+Tab"),
    ("Control+a", "Control+a"),
    ("enter", "enter"),
    ("+", "+"),
    ("shift++", "shift++"),
])
def test_normalize_key(key: str, expected: str):
    """Modifier names get Playwright's spelling; the last key and combinations with '+' itself are left as is."""
    assert normalize_key(key) == expected


async def test_press_key_accepts_lowercase_modifiers(browser):
    """A combination with a lowercase modifier is pressed instead of failing as an unknown key."""
    await browser.page.set_content(
        "<script>window.keys = []; addEventListener('keydown', e => keys.push([e.key, e.altKey]))</script>"
    )

    await browser.press_key("alt+ArrowLeft")

    assert await browser.page.evaluate("keys") == [["Alt", True], ["ArrowLeft", True]]


async def test_press_key_reports_unknown_key(browser):
    """An unknown key raises ValueError with a hint on how to name keys."""
    with pytest.raises(ValueError) as exc_info:
        await browser.press_key("Foo")

    assert str(exc_info.value) == (
        'Keyboard.press: Unknown key: "Foo". Key names are case-sensitive (Enter, Escape, ArrowLeft, a); '
        "combine them with the modifiers Alt, Control, Meta, Shift like 'Control+a'"
    )


async def test_go_back_returns_to_previous_page(browser):
    """go_back navigates to the previous page in the active page's history."""
    await browser.navigate("data:text/html,one")
    await browser.navigate("data:text/html,two")

    await browser.go_back()

    assert await browser.current_url() == "data:text/html,one"


async def test_go_back_from_first_page_is_reported(browser):
    """Going back from the first page raises ValueError and keeps the page instead of leaving a blank tab."""
    await browser.navigate("data:text/html,one")

    with pytest.raises(ValueError) as exc_info:
        await browser.go_back()

    assert str(exc_info.value) == "There is no previous page in this tab's history"
    assert await browser.current_url() == "data:text/html,one"


async def test_go_back_follows_same_document_navigation(browser):
    """go_back undoes a history.pushState navigation of a single-page app."""
    await browser.navigate("data:text/html,one")
    await browser.page.evaluate("history.pushState({}, '', '#two')")

    await browser.go_back()

    assert await browser.current_url() == "data:text/html,one"


async def test_go_back_in_popup_without_history_is_reported(browser):
    """A popup starts its history at its own page: going back there is reported, not silently ignored."""
    await browser.page.context.route("http://clicker.test/**", lambda route: route.fulfill(
        content_type="text/html",
        body="<a id=open href='/popup' target=_blank>open</a>" if route.request.url.endswith("/start") else "popup",
    ))
    await browser.navigate("http://clicker.test/start")
    async with browser.page.context.expect_page() as popup_info:
        await browser.page.click("#open")
    popup = await popup_info.value
    await popup.wait_for_load_state()
    pages = await browser.list_pages()
    await browser.switch_page(next(info.id for info in pages if info.url == "http://clicker.test/popup"))

    with pytest.raises(ValueError) as exc_info:
        await browser.go_back()

    assert str(exc_info.value) == "There is no previous page in this tab's history"
    assert await browser.current_url() == "http://clicker.test/popup"
