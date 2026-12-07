"""Estimate of the cost a run removes, at on-demand list price. Pure: no I/O, no clock.

`estimate` prices the VMs and disks a run acted on (or, in a dry run, would act on) from a
`PriceTable` loaded by `crc/cli`. It never decides what is deleted: it reads a finished plan
and result. A resource without a price is counted as unpriced, never as zero and never
guessed; a spot VM is counted and left unpriced because its real price is below list.
"""

import datetime
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from crc.core.cleaner import Candidate, Operation

# `Candidate.extra` keys the cleaners fill so a run can be priced.
EXTRA_LIFECYCLE = "InstanceLifecycle"
EXTRA_SIZE_GB = "SizeGB"
EXTRA_VOLUME_TYPE = "VolumeType"

REASON_NO_TYPE = "no_price_for_type"
REASON_NO_REGION = "no_price_for_region"
REASON_SPOT = "spot_not_priced"
REASON_BAD_SIZE = "bad_size"

HOURS_PER_DAY = 24
DAYS_PER_MONTH = 30
STALE_AFTER_DAYS = 90

# cloud -> region -> type -> price
PriceMap = Mapping[str, Mapping[str, Mapping[str, float]]]


def _empty_prices() -> PriceMap:
    return {}


@dataclass(frozen=True, slots=True)
class PriceTable:
    """On-demand list prices in USD. `vm`: dollars per hour; `disk`: dollars per GB-month."""

    as_of: str = ""
    vm: PriceMap = field(default_factory=_empty_prices)
    disk: PriceMap = field(default_factory=_empty_prices)


@dataclass(frozen=True, slots=True)
class UnpricedItem:
    """One VM or disk the run acted on that could not be priced, and why."""

    id: str
    name: str
    region: str
    kind: str
    type: str
    reason: str
    size_gb: float | None = None


@dataclass(frozen=True, slots=True)
class Estimate:
    """What a run removes per day. `total` counts every VM and disk the run acted on."""

    usd_per_day: float = 0.0
    priced: int = 0
    total: int = 0
    spot: int = 0
    unpriced: tuple[str, ...] = ()
    as_of: str = ""
    stale: bool = False
    unpriced_items: tuple[UnpricedItem, ...] = ()


def _lookup(prices: PriceMap, cloud: str, region: str, kind: str) -> float | None:
    rate = prices.get(cloud, {}).get(region, {}).get(kind)
    if isinstance(rate, bool) or not isinstance(rate, int | float) or rate <= 0:
        return None
    return float(rate)


def _positive_size(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
        return None
    return float(value)


def _is_stale(as_of: str, now: datetime.datetime) -> bool:
    try:
        priced_on = datetime.date.fromisoformat(as_of)
    except ValueError:
        return True
    return (now.date() - priced_on).days > STALE_AFTER_DAYS


class _Tally:
    """Running totals of one `estimate` call."""

    def __init__(self) -> None:
        self.usd_per_day = 0.0
        self.priced = 0
        self.total = 0
        self.spot = 0
        self.unpriced: Counter[str] = Counter()
        self.items: list[UnpricedItem] = []

    def add(self, usd_per_day: float | None, name: str) -> None:
        self.total += 1
        if usd_per_day is None:
            self.unpriced[name] += 1
        else:
            self.usd_per_day += usd_per_day
            self.priced += 1


def _missing_reason(prices: PriceMap, cloud: str, region: str) -> str:
    return REASON_NO_TYPE if region in prices.get(cloud, {}) else REASON_NO_REGION


def _add_vm(tally: _Tally, cloud: str, candidate: Candidate, table: PriceTable) -> None:
    itype = candidate.instance_type
    if candidate.extra.get(EXTRA_LIFECYCLE) == "spot":
        tally.total += 1
        tally.spot += 1
        reason = REASON_SPOT
    else:
        rate = _lookup(table.vm, cloud, candidate.region, itype)
        tally.add(None if rate is None else rate * HOURS_PER_DAY, itype)
        if rate is not None:
            return
        reason = _missing_reason(table.vm, cloud, candidate.region)
    tally.items.append(
        UnpricedItem(candidate.id, candidate.name, candidate.region, "vm", itype, reason)
    )


def _add_disk(tally: _Tally, cloud: str, candidate: Candidate, table: PriceTable) -> None:
    volume_type = str(candidate.extra.get(EXTRA_VOLUME_TYPE) or "")
    size = _positive_size(candidate.extra.get(EXTRA_SIZE_GB))
    rate = _lookup(table.disk, cloud, candidate.region, volume_type)
    daily = None if rate is None or size is None else rate * size / DAYS_PER_MONTH
    tally.add(daily, f"disk {volume_type or '?'}")
    if daily is not None:
        return
    reason = (
        _missing_reason(table.disk, cloud, candidate.region) if rate is None else REASON_BAD_SIZE
    )
    tally.items.append(
        UnpricedItem(
            candidate.id, candidate.name, candidate.region, "disk", volume_type, reason, size
        )
    )


def estimate(
    cloud: str,
    operation: Operation,
    candidates: Iterable[Candidate],
    ids: Iterable[str],
    table: PriceTable,
    now: datetime.datetime,
) -> Estimate | None:
    """Price the candidates whose id is in `ids`; None when no VM or disk was acted on.

    A stop saves compute only, so disks are priced for a delete and VMs for both.
    """
    wanted = set(ids)
    tally = _Tally()
    for candidate in candidates:
        if candidate.id not in wanted:
            continue
        if candidate.instance_type:
            _add_vm(tally, cloud, candidate, table)
        elif operation is Operation.DELETE and EXTRA_SIZE_GB in candidate.extra:
            _add_disk(tally, cloud, candidate, table)
    if tally.total == 0:
        return None
    return Estimate(
        usd_per_day=tally.usd_per_day,
        priced=tally.priced,
        total=tally.total,
        spot=tally.spot,
        unpriced=tuple(f"{name} x{count}" for name, count in sorted(tally.unpriced.items())),
        as_of=table.as_of,
        stale=_is_stale(table.as_of, now),
        unpriced_items=tuple(tally.items),
    )


def combine(estimates: Sequence[Estimate]) -> Estimate:
    """Sum of several estimates (the unpriced lists are merged by name)."""
    unpriced: Counter[str] = Counter()
    for item in estimates:
        for entry in item.unpriced:
            name, _, count = entry.rpartition(" x")
            unpriced[name] += int(count) if count.isdigit() else 1
    return Estimate(
        usd_per_day=sum(e.usd_per_day for e in estimates),
        priced=sum(e.priced for e in estimates),
        total=sum(e.total for e in estimates),
        spot=sum(e.spot for e in estimates),
        unpriced=tuple(f"{name} x{count}" for name, count in sorted(unpriced.items())),
        as_of=min((e.as_of for e in estimates if e.as_of), default=""),
        stale=any(e.stale for e in estimates),
        unpriced_items=tuple(i for e in estimates for i in e.unpriced_items),
    )


def describe(item: Estimate) -> str:
    """One line for the console and Slack, always naming what was not priced."""
    head = (
        f"est. ${item.usd_per_day:,.2f}/day at on-demand list price"
        if item.priced
        else "est. cost not available"
    )
    notes = [f"{item.priced} of {item.total} priced"]
    if item.unpriced:
        notes.append("unpriced: " + ", ".join(item.unpriced))
    if item.spot:
        notes.append(f"{item.spot} spot not priced")
    if item.stale:
        notes.append(f"prices as of {item.as_of or 'unknown'}")
    return f"{head} ({'; '.join(notes)})"
