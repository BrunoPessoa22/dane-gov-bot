"""A failed browser step must never repeat what was typed: the run log is public and the error is e-mailed."""

import json
from contextlib import nullcontext

import pytest
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

from danegov import upload

EMAIL = "editor@site.test"
PASSWORD = 'not"a\\password'


def _timeout_while_typing(selector: str, text: str) -> PlaywrightTimeoutError:
    """What Playwright 1.x raises when a field is there but never becomes usable."""
    return PlaywrightTimeoutError(
        "Page.fill: Timeout 60000ms exceeded.\n"
        "Call log:\n"
        f'  - waiting for locator("{selector}")\n'
        f"    - locator resolved to <input disabled {selector}/>\n"
        f"    - fill({json.dumps(text)})\n"
        "  - attempting fill action\n"
        "    - element is not enabled\n"
    )


class Page:
    url = "https://dane.gov.pl/pl/user/login"

    def set_default_timeout(self, timeout: int) -> None:
        pass


class Browser:
    def new_page(self, viewport: dict[str, int]) -> Page:
        return Page()

    def close(self) -> None:
        pass


@pytest.fixture
def session(monkeypatch: pytest.MonkeyPatch):
    """Run admin_session() with a login step that fails with the given error; returns the error raised."""

    class Chromium:
        def launch(self, **settings: object) -> Browser:
            return Browser()

    playwright = type("Playwright", (), {"chromium": Chromium()})()
    monkeypatch.setattr(upload, "sync_playwright", lambda: nullcontext(playwright))

    def run(error: PlaywrightError) -> pytest.ExceptionInfo[upload.UploadError]:
        def login(page: object, email: str, password: str) -> None:
            raise error

        monkeypatch.setattr(upload, "_login", login)
        with pytest.raises(upload.UploadError) as raised:
            with upload.admin_session(EMAIL, PASSWORD):
                pass
        return raised

    return run


@pytest.mark.parametrize("text", [EMAIL, PASSWORD])
def test_the_error_never_repeats_what_was_typed(session, text: str) -> None:
    raised = session(_timeout_while_typing('input[name="field"]', text))
    shown = str(raised.value) + str(raised.getrepr(chain=True, style="short"))
    assert text not in shown and json.dumps(text)[1:-1] not in shown


def test_the_error_still_says_where_the_browser_stopped(session) -> None:
    message = str(session(_timeout_while_typing('input[name="field"]', PASSWORD)).value)
    assert Page.url in message and "Timeout 60000ms exceeded" in message
    assert 'waiting for locator("input[name="field"]")' in message
    assert "element is not enabled" in message


def test_typed_text_outside_a_fill_line_is_masked(session) -> None:
    message = str(session(PlaywrightError(f"Page.click: no account {EMAIL} here")).value)
    assert EMAIL not in message and "no account *** here" in message
