"""The engine prices a pass after apply: SAVINGS line, Report.savings, and a failing pricer."""

import datetime
import logging
from collections.abc import Iterator, Sequence

import pytest

from crc.core import logger
from crc.core.cleaner import Candidate, Operation, Plan, Result, RunContext
from crc.core.engine import run
from crc.core.pricing import Estimate, PriceTable, estimate
from crc.core.registry import Registry
from crc.core.report import Report
from crc.core.selection import Selection

NOW = datetime.datetime(2026, 12, 7, tzinfo=datetime.UTC)
TABLE = PriceTable(as_of="2026-12-01", vm={"aws": {"us-east-1": {"m5.large": 0.1}}})


@pytest.fixture(autouse=True)
def _reset_run() -> Iterator[None]:
    logger.finish()
    yield
    logger.finish()


class Cleaner:
    """Plans two VMs; apply succeeds for the first only."""

    cloud, kind = "aws", "vm"

    def __init__(self, context: RunContext) -> None:
        self.context = context

    def supports(self, operation: Operation) -> bool:
        return True

    def plan(self, context: RunContext) -> Plan:
        return Plan(
            candidates=tuple(
                Candidate(id=i, region="us-east-1", instance_type="m5.large")
                for i in ("i-1", "i-2")
            )
        )

    def apply(self, plan: Plan, context: RunContext) -> Result:
        return Result(succeeded=("i-1",))


class Sink:
    name = "sink"
    fail_open = False

    def __init__(self) -> None:
        self.reports: list[Report] = []

    def send(self, report: Report, context: RunContext) -> None:
        self.reports.append(report)


def registry() -> Registry:
    reg = Registry()
    reg.register("aws", "vm")(Cleaner)
    return reg


def pricer(cloud: str, context: RunContext, plan: Plan, ids: Sequence[str]) -> Estimate | None:
    return estimate(cloud, context.operation, plan.candidates, ids, TABLE, context.now)


def go(dry_run: bool, sink: Sink, the_pricer: object = pricer) -> None:
    logger.begin("aws", "vm", "delete", dry_run, {})
    run(
        Selection((("aws", "vm"),)),
        RunContext(dry_run, Operation.DELETE, {}, NOW),
        registry(),
        [sink],
        the_pricer,  # type: ignore[arg-type]
    )


def test_apply_prices_only_what_succeeded_and_attaches_it_to_the_report(
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink = Sink()
    with caplog.at_level(logging.INFO, logger="crc.run"):
        go(False, sink)
    got = sink.reports[0].savings
    assert got is not None and (got.priced, got.total) == (1, 1)
    assert round(got.usd_per_day, 2) == 2.4  # noqa: PLR2004 - 0.10 per hour x 24
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("SAVINGS")]
    assert lines == [
        "SAVINGS cloud=aws resource=vm operation=delete dry_run=false est_usd_per_day=2.40 "
        "priced=1 total=1 spot=0 unpriced=[] as_of=2026-12-01"
    ]


def test_dry_run_prices_every_planned_candidate(caplog: pytest.LogCaptureFixture) -> None:
    sink = Sink()
    with caplog.at_level(logging.INFO, logger="crc.run"):
        go(True, sink)
    got = sink.reports[0].savings
    assert got is not None and got.total == 2  # noqa: PLR2004
    assert any("dry_run=true est_usd_per_day=4.80" in r.getMessage() for r in caplog.records)


def test_without_a_pricer_nothing_changes(caplog: pytest.LogCaptureFixture) -> None:
    sink = Sink()
    with caplog.at_level(logging.INFO, logger="crc.run"):
        go(False, sink, None)
    assert sink.reports[0].savings is None
    assert not [r for r in caplog.records if r.getMessage().startswith("SAVINGS")]


def test_a_failing_pricer_is_logged_and_the_pass_still_completes(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*_: object) -> Estimate:
        raise RuntimeError("price bug")

    sink = Sink()
    with caplog.at_level(logging.ERROR):
        go(False, sink, broken)
    assert len(sink.reports) == 1
    assert sink.reports[0].savings is None
    assert sink.reports[0].sections[0].ids == ("i-1",)
    assert any("Savings estimate failed" in r.getMessage() for r in caplog.records)
