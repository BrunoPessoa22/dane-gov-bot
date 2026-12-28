from collections import Counter

import pytest

from danegov.models import Unit
from danegov.scrape import ScrapeError, extract_table, parse_units, price_inconsistencies


def test_all_tables_parse(units: list[Unit]) -> None:
    assert Counter(u.kind for u in units) == {"apartment": 56, "parking": 36, "storage": 38}


def test_apartment_fields(units: list[Unit]) -> None:
    apt2 = next(u for u in units if u.key == "apartment:2")
    assert (str(apt2.area_m2), str(apt2.price_m2), str(apt2.price_total)) == (
        "45.67",
        "7500",
        "342525.00",
    )
    assert apt2.status == "wolne"


def test_site_totals_match_area_times_price(units: list[Unit]) -> None:
    assert price_inconsistencies(units) == []


def test_missing_table_is_an_error() -> None:
    with pytest.raises(ScrapeError, match="tablepress-9"):
        extract_table("<html><table id='tablepress-1'></table></html>", 9)


def test_renamed_column_is_an_error() -> None:
    rows = [["Nr", "Metry", "Cena brutto (PLN)", "Cena/m² (PLN)", "Status"]] + [
        [str(i), "40", "280 000,00", "7000", "wolne"] for i in range(50)
    ]
    with pytest.raises(ScrapeError, match="area_m2"):
        parse_units("apartment", rows)


def test_truncated_table_is_an_error() -> None:
    rows = [["Miejsce parkingowe", "Cena", "Status"], ["1", "50.000 PLN", "wolne"]]
    with pytest.raises(ScrapeError, match="truncated"):
        parse_units("parking", rows)


def test_duplicate_numbers_are_an_error() -> None:
    rows = [["Miejsce parkingowe", "Cena", "Status"]] + [["1", "50.000 PLN", "wolne"]] * 2
    with pytest.raises(ScrapeError, match="duplicate"):
        parse_units("parking", rows)


def _source(url: str = "https://site.test/mieszkania/"):
    from danegov.config import TableSource

    return TableSource(kind="apartment", page_url=url, table_id=1)


def test_fetch_retries_a_timeout_then_reads_the_page() -> None:
    import httpx

    from danegov.scrape import fetch_pages

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(200, text="<html>ok</html>")

    waits: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        pages = fetch_pages(client, [_source()], attempts=3, backoff_s=1.0, sleep=waits.append)
    assert pages == {"https://site.test/mieszkania/": "<html>ok</html>"}
    assert calls["n"] == 3 and waits == [1.0, 2.0]


def test_fetch_gives_up_after_the_attempts_with_a_fetch_error() -> None:
    import httpx

    from danegov.scrape import FetchError, fetch_pages

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(FetchError, match="cannot fetch https://site.test/mieszkania/"):
            fetch_pages(client, [_source()], attempts=2, backoff_s=0, sleep=lambda s: None)


def test_fetch_does_not_retry_a_404() -> None:
    import httpx

    from danegov.scrape import FetchError, fetch_pages

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(FetchError):
            fetch_pages(client, [_source()], attempts=3, backoff_s=0, sleep=lambda s: None)
    assert calls["n"] == 1


def test_build_tries_the_polish_route_when_the_site_cannot_be_reached(monkeypatch) -> None:
    from danegov import cli
    from danegov.egress import parse_proxy
    from danegov.scrape import FetchError

    used: list[object] = []
    calls = {"n": 0}

    def fake_scrape(client):
        calls["n"] += 1
        if calls["n"] == 1:
            raise FetchError("cannot fetch https://site.test/: timed out")
        return ["units"]

    real_http = cli._http

    def fake_http(proxy=None):
        used.append(proxy.describe() if proxy else None)
        return real_http(None)

    monkeypatch.setattr(cli, "scrape_units", fake_scrape)
    monkeypatch.setattr(cli, "_http", fake_http)
    monkeypatch.setattr(
        cli, "portal_proxy", lambda: parse_proxy("http://user:pw@pl.proxy.test:8080")
    )
    assert cli._scrape_website() == ["units"]
    assert used == [None, "http://pl.proxy.test:8080"]


def test_build_without_a_route_raises_the_fetch_error(monkeypatch) -> None:
    from danegov import cli
    from danegov.scrape import FetchError

    def fake_scrape(client):
        raise FetchError("cannot fetch https://site.test/: timed out")

    monkeypatch.setattr(cli, "scrape_units", fake_scrape)
    monkeypatch.setattr(cli, "portal_proxy", lambda: None)
    with pytest.raises(FetchError):
        cli._scrape_website()


def test_the_route_fallback_never_logs_the_proxy_credentials(monkeypatch, caplog) -> None:
    import logging

    from danegov import cli
    from danegov.egress import parse_proxy
    from danegov.scrape import FetchError

    calls = {"n": 0}

    def fake_scrape(client):
        calls["n"] += 1
        if calls["n"] == 1:
            raise FetchError("cannot fetch https://site.test/: timed out")
        return []

    monkeypatch.setattr(cli, "scrape_units", fake_scrape)
    monkeypatch.setattr(
        cli, "portal_proxy", lambda: parse_proxy("http://alice:s3cr3t@pl.proxy.test:8080")
    )
    with caplog.at_level(logging.DEBUG):
        cli._scrape_website()
    text = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert "pl.proxy.test" in text
    assert "s3cr3t" not in text and "alice" not in text


def test_fetch_refuses_zero_attempts() -> None:
    import httpx

    from danegov.scrape import fetch_pages

    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as client:
        with pytest.raises(ValueError):
            fetch_pages(client, [_source()], attempts=0)


def test_a_page_cut_short_is_read_again_and_never_published() -> None:
    """A proxy can end a page early with a 200: 45 of the 56 apartments would pass MIN_ROWS."""
    import httpx

    from danegov.scrape import FetchError, fetch_pages

    answers = ["<html><table><tr><td>1</td></tr>", "<HTML>all of it</HTML>\n"]

    def once(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=answers.pop(0))

    with httpx.Client(transport=httpx.MockTransport(once)) as client:
        pages = fetch_pages(client, [_source()], attempts=2, backoff_s=0, sleep=lambda s: None)
    assert pages == {"https://site.test/mieszkania/": "<HTML>all of it</HTML>\n"}

    def always(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><table><tr><td>1</td></tr>")

    with httpx.Client(transport=httpx.MockTransport(always)) as client:
        with pytest.raises(FetchError, match="cut short"):
            fetch_pages(client, [_source()], attempts=2, backoff_s=0, sleep=lambda s: None)
