"""crc.core.pricing: what a pass removes per day, and how unknown prices are reported."""

import datetime

from crc.core.cleaner import Candidate, Operation
from crc.core.pricing import (
    EXTRA_LIFECYCLE,
    EXTRA_SIZE_GB,
    EXTRA_VOLUME_TYPE,
    REASON_BAD_SIZE,
    REASON_NO_REGION,
    REASON_NO_TYPE,
    REASON_SPOT,
    Estimate,
    PriceTable,
    UnpricedItem,
    combine,
    describe,
    estimate,
)

NOW = datetime.datetime(2026, 12, 7, tzinfo=datetime.UTC)
TABLE = PriceTable(
    as_of="2026-12-01",
    vm={"aws": {"us-east-1": {"m5.large": 0.10}}},
    disk={"aws": {"us-east-1": {"gp3": 0.09}}},
)


def vm(id_: str, itype: str = "m5.large", region: str = "us-east-1", **extra: str) -> Candidate:
    return Candidate(id=id_, region=region, instance_type=itype, extra=extra)


def disk(id_: str, size: object = 300, vtype: str = "gp3", region: str = "us-east-1") -> Candidate:
    return Candidate(id=id_, region=region, extra={EXTRA_SIZE_GB: size, EXTRA_VOLUME_TYPE: vtype})


def price(cands: list[Candidate], ids: list[str], op: Operation = Operation.DELETE) -> Estimate:
    result = estimate("aws", op, cands, ids, TABLE, NOW)
    assert result is not None
    return result


def test_vm_is_priced_per_day_from_the_hourly_rate() -> None:
    got = price([vm("i-1")], ["i-1"])
    assert round(got.usd_per_day, 4) == 2.4  # noqa: PLR2004 - 0.10 per hour x 24
    assert (got.priced, got.total, got.unpriced, got.spot) == (1, 1, (), 0)
    assert got.as_of == "2026-12-01" and not got.stale


def test_disk_is_priced_per_day_from_the_gb_month_rate() -> None:
    got = price([disk("vol-a")], ["vol-a"])
    assert round(got.usd_per_day, 4) == 0.9  # noqa: PLR2004 - 0.09 per GB-month x 300 GB / 30


def test_only_ids_the_pass_acted_on_are_priced() -> None:
    got = price([vm("i-1"), vm("i-2")], ["i-2"])
    assert (got.priced, got.total) == (1, 1)


def test_unknown_type_is_unpriced_not_zero_and_not_guessed() -> None:
    got = price([vm("i-1"), vm("i-2", "m9g.large"), vm("i-3", "m9g.large")], ["i-1", "i-2", "i-3"])
    assert (got.priced, got.total) == (1, 3)
    assert got.unpriced == ("m9g.large x2",)
    assert round(got.usd_per_day, 4) == 2.4  # noqa: PLR2004 - one VM priced


def test_unknown_region_is_unpriced_and_borrows_no_other_region() -> None:
    got = price([vm("i-1", region="eu-west-1")], ["i-1"])
    assert (got.priced, got.usd_per_day, got.unpriced) == (0, 0.0, ("m5.large x1",))


def test_spot_vm_is_counted_but_not_priced() -> None:
    got = price([vm("i-1", **{EXTRA_LIFECYCLE: "spot"}), vm("i-2")], ["i-1", "i-2"])
    assert (got.spot, got.priced, got.total, got.unpriced) == (1, 1, 2, ())


def test_bad_disk_size_or_price_is_unpriced() -> None:
    cands = [disk("a", size=0), disk("b", size=True), disk("c", size="big"), disk("d", vtype="x")]
    got = price(cands, ["a", "b", "c", "d"])
    assert (got.priced, got.total) == (0, 4)
    assert got.unpriced == ("disk gp3 x3", "disk x x1")


def test_non_positive_table_price_is_unpriced() -> None:
    table = PriceTable(as_of="2026-12-01", vm={"aws": {"us-east-1": {"m5.large": 0.0}}})
    got = estimate("aws", Operation.DELETE, [vm("i-1")], ["i-1"], table, NOW)
    assert got is not None and got.priced == 0


def test_stop_prices_vms_only() -> None:
    got = price([vm("i-1"), disk("vol-a")], ["i-1", "vol-a"], Operation.STOP)
    assert (got.priced, got.total) == (1, 1)


def test_nothing_priceable_gives_none() -> None:
    assert estimate("aws", Operation.DELETE, [Candidate(id="k-1")], ["k-1"], TABLE, NOW) is None
    assert estimate("aws", Operation.DELETE, [], [], TABLE, NOW) is None


def test_empty_table_prices_nothing() -> None:
    got = estimate("aws", Operation.DELETE, [vm("i-1")], ["i-1"], PriceTable(), NOW)
    assert got is not None
    assert (got.priced, got.total, got.stale) == (0, 1, True)


def test_old_or_unparsable_table_date_is_stale() -> None:
    old = PriceTable(as_of="2026-01-01", vm=TABLE.vm)
    got = estimate("aws", Operation.DELETE, [vm("i-1")], ["i-1"], old, NOW)
    assert got is not None and got.stale
    odd = PriceTable(as_of="soon", vm=TABLE.vm)
    got = estimate("aws", Operation.DELETE, [vm("i-1")], ["i-1"], odd, NOW)
    assert got is not None and got.stale


def test_combine_sums_and_merges_unpriced_by_name() -> None:
    a = Estimate(1.0, 1, 2, 1, ("m9g.large x1",), "2026-12-01", False)
    b = Estimate(2.5, 2, 3, 0, ("m9g.large x2", "disk io2 x1"), "2026-11-01", True)
    got = combine([a, b])
    assert (got.usd_per_day, got.priced, got.total, got.spot) == (3.5, 3, 5, 1)
    assert got.unpriced == ("disk io2 x1", "m9g.large x3")
    assert (got.as_of, got.stale) == ("2026-11-01", True)


def test_describe_names_what_is_not_priced() -> None:
    text = describe(Estimate(12.4, 7, 9, 1, ("m9g.large x1",), "2026-12-01", False))
    assert text == (
        "est. $12.40/day at on-demand list price "
        "(7 of 9 priced; unpriced: m9g.large x1; 1 spot not priced)"
    )


def test_describe_without_a_single_price_gives_no_dollar_figure() -> None:
    text = describe(Estimate(0.0, 0, 2, 0, ("m9g.large x2",), "", True))
    assert "$" not in text
    assert text.startswith("est. cost not available (0 of 2 priced")
    assert "prices as of unknown" in text


def test_unknown_type_lists_an_item_with_no_price_for_type() -> None:
    cand = Candidate(id="i-9", name="n9", region="us-east-1", instance_type="m9g.large")
    got = price([cand], ["i-9"])
    assert got.unpriced_items == (
        UnpricedItem("i-9", "n9", "us-east-1", "vm", "m9g.large", REASON_NO_TYPE),
    )


def test_unknown_region_lists_an_item_with_no_price_for_region() -> None:
    got = price(
        [vm("i-1", region="eu-west-1"), disk("vol-a", region="eu-west-1")], ["i-1", "vol-a"]
    )
    assert [(i.id, i.kind, i.reason) for i in got.unpriced_items] == [
        ("i-1", "vm", REASON_NO_REGION),
        ("vol-a", "disk", REASON_NO_REGION),
    ]


def test_spot_vm_lists_an_item_as_spot_not_priced() -> None:
    got = price([vm("i-1", **{EXTRA_LIFECYCLE: "spot"})], ["i-1"])
    assert [(i.id, i.type, i.reason) for i in got.unpriced_items] == [
        ("i-1", "m5.large", REASON_SPOT)
    ]


def test_disk_with_bad_size_lists_bad_size_without_a_size() -> None:
    got = price([disk("a", size=0), disk("b", size="big"), disk("c", vtype="x")], ["a", "b", "c"])
    assert [(i.id, i.reason, i.size_gb) for i in got.unpriced_items] == [
        ("a", REASON_BAD_SIZE, None),
        ("b", REASON_BAD_SIZE, None),
        ("c", REASON_NO_TYPE, 300.0),
    ]


def test_priced_resources_list_no_items() -> None:
    got = price([vm("i-1"), disk("vol-a")], ["i-1", "vol-a"])
    assert got.unpriced_items == ()


def test_combine_concatenates_unpriced_items() -> None:
    one = UnpricedItem("i-1", "", "r", "vm", "t", REASON_SPOT)
    two = UnpricedItem("v-1", "", "r", "disk", "gp3", REASON_BAD_SIZE)
    a = Estimate(unpriced_items=(one,))
    b = Estimate(unpriced_items=(two,))
    assert combine([a, b]).unpriced_items == (one, two)
