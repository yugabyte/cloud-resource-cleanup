"""Loading of the on-demand price table and the pricer the engine calls after each pass.

The table is the JSON file `data/prices.json` next to this module. A missing or broken file
is logged and gives an empty table, so every resource is reported as unpriced and the cleanup
itself is never affected.
"""

import json
import logging
from collections.abc import Sequence
from importlib import resources
from typing import Any

from crc.core.cleaner import Plan, RunContext
from crc.core.engine import Pricer
from crc.core.pricing import Estimate, PriceMap, PriceTable, estimate

logger = logging.getLogger(__name__)

PRICES_FILE = "prices.json"


def _price_map(value: Any) -> PriceMap:
    """The cloud, region, type, price mapping of `value`; a bad entry raises ValueError."""
    if not isinstance(value, dict):
        raise ValueError("price section is not an object")
    out: dict[str, dict[str, dict[str, float]]] = {}
    for cloud, regions in value.items():
        for region, kinds in regions.items():
            for kind, rate in kinds.items():
                if isinstance(rate, bool) or not isinstance(rate, int | float) or rate <= 0:
                    raise ValueError(f"{cloud}/{region}/{kind}: price must be a positive number")
                out.setdefault(cloud, {}).setdefault(region, {})[kind] = float(rate)
    return out


def parse_table(text: str) -> PriceTable:
    """The `PriceTable` of the JSON `text`; raises ValueError when the shape is wrong."""
    try:
        data = json.loads(text)
        if not isinstance(data, dict):
            raise ValueError("top level is not an object")
        return PriceTable(
            as_of=str(data.get("as_of") or ""),
            vm=_price_map(data.get("vm", {})),
            disk=_price_map(data.get("disk", {})),
        )
    except (AttributeError, TypeError) as e:
        raise ValueError(f"bad shape: {e}") from e


def load_table() -> PriceTable:
    """The packaged price table; an empty one (with a WARNING) when it cannot be read."""
    try:
        text = resources.files("crc.cli").joinpath("data", PRICES_FILE).read_text(encoding="utf-8")
        return parse_table(text)
    except (OSError, ValueError) as e:  # JSONDecodeError is a ValueError
        logger.warning(
            "Price table not loaded, savings will be unpriced (%s: %s)", type(e).__name__, e
        )
        return PriceTable()


def make_pricer(table: PriceTable) -> Pricer:
    """The pricer `crc.core.engine.run` calls with the plan and the ids a pass acted on."""

    def pricer(cloud: str, context: RunContext, plan: Plan, ids: Sequence[str]) -> Estimate | None:
        return estimate(cloud, context.operation, plan.candidates, ids, table, context.now)

    return pricer
