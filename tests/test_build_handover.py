"""The website is out of reach for the build step: the deliver step, which holds the Polish route, builds the file."""

import json
from collections.abc import Callable
from contextlib import nullcontext
from datetime import date
from pathlib import Path

import pytest

from danegov import cli, config
from danegov.build import csv_filename
from danegov.models import Unit
from danegov.scrape import FetchError, ScrapeError

TODAY = date(2026, 12, 28)
YESTERDAY = date(2026, 12, 27)
UNREACHABLE = FetchError("cannot fetch http://site.test/mieszkania/: timed out")
ROUTE = "http://alice:s3cr3t@pl.proxy.test:8080"


class Website:
    """Stands in for the developer's website: what a direct read and a read through the route give."""

    def __init__(self, direct: Exception | list[Unit], routed: Exception | list[Unit]) -> None:
        self.answers = {"direct": direct, "route": routed}
        self.reads: list[str] = []

    def http(self, proxy: object | None = None) -> nullcontext[str]:
        return nullcontext("route" if proxy else "direct")

    def scrape(self, client: str) -> list[Unit]:
        self.reads.append(client)
        answer = self.answers[client]
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty checkout in the daily workflow, with no secret in the environment."""
    paths = {
        "ROOT": tmp_path,
        "CSV_DIR": tmp_path / "public" / "csv",
        "XML_PATH": tmp_path / "public" / "dane-gov.xml",
        "MD5_PATH": tmp_path / "public" / "dane-gov.md5",
        "PRICES_PATH": tmp_path / "state" / "prices.json",
        "PUBLISHED_PATH": tmp_path / "state" / "published.json",
        "SUMMARY_PATH": tmp_path / "run" / "summary.json",
    }
    for name, path in paths.items():
        monkeypatch.setattr(config, name, path)
    monkeypatch.setattr(cli, "BUILDS_PATH", tmp_path / "state" / "builds.json")
    monkeypatch.setattr(cli, "_today", lambda: TODAY)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("DELIVERY_MODE", "bot")
    monkeypatch.setenv("DANE_GOV_EMAIL", "editor@site.test")
    monkeypatch.setenv("DANE_GOV_PASSWORD", "not-a-password")
    monkeypatch.delenv("DANE_GOV_PROXY", raising=False)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    config.CSV_DIR.mkdir(parents=True)
    return tmp_path


@pytest.fixture
def uploads(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bytes]]:
    """What the browser would have uploaded to dane.gov.pl."""
    sent: list[tuple[str, bytes]] = []

    def upload(page: object, csv_path: Path, title: str) -> str:
        sent.append((title, csv_path.read_bytes()))
        return "3300999"

    monkeypatch.setattr(cli, "admin_session", lambda *args, **kwargs: nullcontext(object()))
    monkeypatch.setattr(cli, "find_resource_id", lambda page, title: None)
    monkeypatch.setattr(cli, "upload_csv", upload)
    return sent


@pytest.fixture
def website(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Website]:
    def install(direct: Exception | list[Unit], routed: Exception | list[Unit]) -> Website:
        site = Website(direct, routed)
        monkeypatch.setattr(cli, "_http", site.http)
        monkeypatch.setattr(cli, "scrape_units", site.scrape)
        return site

    return install


def _summary() -> dict:
    return json.loads(config.SUMMARY_PATH.read_text(encoding="utf-8"))


def _today_file() -> Path:
    return config.CSV_DIR / csv_filename(TODAY)


def test_the_day_is_built_and_uploaded_through_the_route(
    workspace: Path,
    uploads: list,
    website: Callable[..., Website],
    units: list[Unit],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    site = website(direct=UNREACHABLE, routed=units)

    assert cli.main(["build"]) == 0
    assert _summary()["build_deferred"] == str(UNREACHABLE)
    assert not _today_file().exists()
    assert not config.PRICES_PATH.exists() and not config.XML_PATH.exists()

    monkeypatch.setenv("DANE_GOV_PROXY", ROUTE)
    assert cli.main(["deliver"]) == 0
    assert site.reads == ["direct", "direct", "route"]
    [(title, content)] = uploads
    assert title.endswith(TODAY.isoformat())
    assert content == _today_file().read_bytes()
    assert TODAY.isoformat() in config.XML_PATH.read_text(encoding="utf-8")
    summary = _summary()
    assert "build_deferred" not in summary and "error" not in summary
    assert summary["built"] is True and summary["counts"]["apartment"] > 0
    assert summary["deliver"]["action"] == "upload"


@pytest.mark.parametrize("route", [None, ROUTE])
def test_the_run_fails_when_the_deliver_step_cannot_read_the_website_either(
    workspace: Path,
    uploads: list,
    website: Callable[..., Website],
    monkeypatch: pytest.MonkeyPatch,
    route: str | None,
) -> None:
    website(direct=UNREACHABLE, routed=UNREACHABLE)
    assert cli.main(["build"]) == 0
    if route:
        monkeypatch.setenv("DANE_GOV_PROXY", route)
    assert cli.main(["deliver"]) == 1
    assert uploads == [] and not _today_file().exists()
    assert _summary()["error"] == {"step": "deliver", "message": str(UNREACHABLE)}


def test_a_page_that_is_not_understood_still_stops_the_build(
    workspace: Path, website: Callable[..., Website], units: list[Unit]
) -> None:
    website(direct=ScrapeError("apartment table has only 3 units"), routed=units)
    assert cli.main(["build"]) == 1
    summary = _summary()
    assert summary["error"]["step"] == "build" and "build_deferred" not in summary


def test_a_page_read_through_the_route_but_not_understood_stops_the_delivery(
    workspace: Path,
    uploads: list,
    website: Callable[..., Website],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    website(direct=UNREACHABLE, routed=ScrapeError("apartment table has only 3 units"))
    assert cli.main(["build"]) == 0
    monkeypatch.setenv("DANE_GOV_PROXY", ROUTE)
    assert cli.main(["deliver"]) == 1
    assert uploads == [] and not _today_file().exists()


def test_the_build_fails_at_once_where_no_deliver_step_follows(
    workspace: Path, website: Callable[..., Website], monkeypatch: pytest.MonkeyPatch
) -> None:
    website(direct=UNREACHABLE, routed=UNREACHABLE)
    monkeypatch.delenv("GITHUB_ACTIONS")
    assert cli.main(["build"]) == 1
    assert "build_deferred" not in _summary()


def test_the_build_fails_when_it_has_the_route_and_that_fails_too(
    workspace: Path, website: Callable[..., Website], monkeypatch: pytest.MonkeyPatch
) -> None:
    site = website(direct=UNREACHABLE, routed=UNREACHABLE)
    monkeypatch.setenv("DANE_GOV_PROXY", ROUTE)
    assert cli.main(["build"]) == 1
    assert site.reads == ["direct", "route"]
    assert "build_deferred" not in _summary()


def test_a_forced_rebuild_never_uploads_the_old_file(
    workspace: Path,
    uploads: list,
    website: Callable[..., Website],
    units: list[Unit],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _today_file().write_bytes(b"old prices")
    website(direct=UNREACHABLE, routed=units)
    assert cli.main(["build", "--force"]) == 0
    assert cli.main(["deliver", "--force"]) == 1  # no route: nothing goes out
    assert uploads == []
    monkeypatch.setenv("DANE_GOV_PROXY", ROUTE)
    assert cli.main(["deliver", "--force"]) == 0
    [(_, content)] = uploads
    assert content != b"old prices" and content == _today_file().read_bytes()


def test_an_earlier_day_is_delivered_without_todays_website(
    workspace: Path, uploads: list, website: Callable[..., Website]
) -> None:
    (config.CSV_DIR / csv_filename(YESTERDAY)).write_bytes(b"yesterday")
    site = website(direct=UNREACHABLE, routed=UNREACHABLE)
    assert cli.main(["build"]) == 0
    assert cli.main(["deliver", "--day", YESTERDAY.isoformat()]) == 0
    assert site.reads == ["direct"]
    assert [content for _, content in uploads] == [b"yesterday"]
    assert not _today_file().exists()


def test_the_hand_over_never_logs_the_route_credentials(
    workspace: Path,
    uploads: list,
    website: Callable[..., Website],
    units: list[Unit],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    website(direct=UNREACHABLE, routed=units)
    cli.main(["build"])
    monkeypatch.setenv("DANE_GOV_PROXY", ROUTE)
    cli.main(["deliver"])
    out = "".join(capsys.readouterr())
    assert "pl.proxy.test" in out
    assert "s3cr3t" not in out and "alice" not in out
    assert "s3cr3t" not in config.SUMMARY_PATH.read_text(encoding="utf-8")
