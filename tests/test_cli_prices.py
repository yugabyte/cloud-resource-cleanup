"""crc.cli.prices: the packaged table, a broken file, and the pricer the engine calls."""

import datetime
import json
import logging
from importlib import resources

import pytest

from crc.cli import prices
from crc.core.cleaner import Candidate, Operation, Plan, RunContext
from crc.core.pricing import PriceTable

NOW = datetime.datetime(2026, 12, 7, tzinfo=datetime.UTC)


def test_packaged_table_loads_and_every_price_is_positive() -> None:
    table = prices.load_table()
    assert table.as_of
    assert table.vm["aws"]["us-east-1"]["m5.large"] > 0
    assert table.disk["aws"]["us-east-1"]["gp3"] > 0
    for section in (table.vm, table.disk):
        for regions in section.values():
            for kinds in regions.values():
                assert kinds and all(rate > 0 for rate in kinds.values())


def test_packaged_file_has_a_date_and_a_source_note() -> None:
    text = resources.files("crc.cli").joinpath("data", prices.PRICES_FILE).read_text("utf-8")
    data = json.loads(text)
    datetime.date.fromisoformat(data["as_of"])
    assert data["source"]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        '{"vm": []}',
        '{"vm": {"aws": {"r": {"m5.large": 0}}}}',
        '{"vm": {"aws": {"r": {"m5.large": -1}}}}',
        '{"vm": {"aws": {"r": {"m5.large": true}}}}',
        '{"vm": {"aws": {"r": {"m5.large": "1"}}}}',
        '{"vm": {"aws": 3}}',
    ],
)
def test_parse_table_rejects_a_wrong_shape_or_price(text: str) -> None:
    with pytest.raises(ValueError):
        prices.parse_table(text)


def test_broken_file_gives_an_empty_table_and_one_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(prices, "parse_table", lambda text: (_ for _ in ()).throw(ValueError("x")))
    with caplog.at_level(logging.WARNING, logger=prices.logger.name):
        table = prices.load_table()
    assert table == PriceTable()
    assert [r.levelno for r in caplog.records] == [logging.WARNING]


def test_missing_file_gives_an_empty_table(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object, **__: object) -> None:
        raise FileNotFoundError("gone")

    monkeypatch.setattr(resources, "files", boom)
    assert prices.load_table() == PriceTable()


def test_pricer_prices_the_plan_with_the_context_operation_and_clock() -> None:
    table = PriceTable(as_of="2026-12-01", vm={"aws": {"us-east-1": {"m5.large": 0.1}}})
    plan = Plan(candidates=(Candidate(id="i-1", region="us-east-1", instance_type="m5.large"),))
    context = RunContext(False, Operation.DELETE, {}, NOW)
    got = prices.make_pricer(table)("aws", context, plan, ["i-1"])
    assert got is not None and (got.priced, got.total) == (1, 1) and not got.stale
