"""Savings in the Slack digest: the optional record key, the tolerant reader and the lines."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from crc.core.cleaner import Operation
from crc.core.pricing import Estimate
from crc.core.report import VM, Report, Section
from crc.notify.digest_blocks import build_top_message
from crc.notify.digest_load import load_records
from crc.notify.digest_record import DigestTarget, build_record
from tests.helpers_digest import record, vm_ids, write_records

NOW = datetime(2026, 12, 7, 7, 0, 0, tzinfo=UTC)
EST = Estimate(12.4, 7, 9, 1, ("m9g.large x1",), "2026-12-01", False)
SAVINGS = {
    "usd_per_day": 12.4,
    "priced": 7,
    "total": 9,
    "spot": 1,
    "unpriced": ["m9g.large x1"],
    "as_of": "2026-12-01",
    "stale": False,
}


def _texts(tmp_path: Path, items: list[dict[str, Any]]) -> list[str]:
    records = load_records(write_records(tmp_path, items))
    return [b["text"]["text"] for b in build_top_message(records).blocks if b["type"] == "section"]


def test_record_has_a_savings_key_only_when_the_report_has_an_estimate() -> None:
    target = DigestTarget("/d", kind="vm")
    plain = Report("aws", Operation.DELETE, False, (Section(VM, ("i-1",)),))
    assert "savings" not in build_record(plain, "c", target, NOW)
    priced = Report("aws", Operation.DELETE, False, (Section(VM, ("i-1",)),), savings=EST)
    assert build_record(priced, "c", target, NOW)["savings"] == SAVINGS


def test_reader_parses_savings_and_ignores_a_malformed_one(tmp_path: Path) -> None:
    good = record(sections=vm_ids(2), savings=SAVINGS)
    bad = record(sections=vm_ids(2), savings={"usd_per_day": "lots", "priced": []})
    none = record(sections=vm_ids(2))
    loaded = load_records(write_records(tmp_path, [good, bad, none]))
    assert loaded[0].savings == EST
    assert loaded[1].savings is None and loaded[2].savings is None
    assert len(loaded) == 3  # noqa: PLR2004 - a bad savings key never drops the record


def test_top_message_shows_group_figure_and_total_line(tmp_path: Path) -> None:
    text = "\n".join(_texts(tmp_path, [record(sections=vm_ids(2), savings=SAVINGS)]))
    assert "~$12.40/day" in text
    assert (
        "💰 Est. cost removed: est. $12.40/day at on-demand list price "
        "(7 of 9 priced; unpriced: m9g.large x1; 1 spot not priced)"
    ) in text


def test_dry_run_total_is_a_separate_line(tmp_path: Path) -> None:
    items = [
        record(sections=vm_ids(1), savings=SAVINGS),
        record(sections=vm_ids(1), savings=SAVINGS, dry_run=True, stage="dry"),
    ]
    text = "\n".join(_texts(tmp_path, items))
    assert "💰 Est. cost removed:" in text
    assert "💰 Est. cost a dry run would remove:" in text


def test_record_without_savings_changes_nothing(tmp_path: Path) -> None:
    text = "\n".join(_texts(tmp_path, [record(sections=vm_ids(2))]))
    assert "💰" not in text and "/day" not in text
