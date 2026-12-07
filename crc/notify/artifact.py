"""The unpriced-resources artifact: one JSON file per report that Jenkins archives.

`build_artifact` is pure (a `Report` and an `ArtifactTarget` in, a dict out); `write_artifact`
writes it atomically. The target is built in `crc/cli` from the environment; nothing here reads it.
`ArtifactNotifier` is fail-open: a lost artifact never stops a cleanup.
"""

import json
import logging
import os
import tempfile
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from crc.core.cleaner import RunContext
from crc.core.report import Report

ARTIFACT_VERSION = 1

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ArtifactTarget:
    """Where the artifact goes and the run facts the report does not have.

    `directory` is `CRC_ARTIFACT_DIR`; `stage`, `build_url`, `build_number` and `job_name`
    are the Jenkins variables (None when unset); `kind` is the `--resource` value.
    """

    directory: str
    kind: str | None = None
    stage: str | None = None
    build_url: str | None = None
    build_number: str | None = None
    job_name: str | None = None


def _utc(moment: datetime) -> datetime:
    """`moment` in UTC; a naive value is taken as UTC."""
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC)


def build_artifact(report: Report, target: ArtifactTarget, now: datetime) -> dict[str, Any]:
    """The version 1 artifact of `report`; `report.savings` must not be None."""
    estimate = report.savings
    if estimate is None:
        raise ValueError("report has no savings estimate")
    return {
        "version": ARTIFACT_VERSION,
        "written_at": _utc(now).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "cloud": report.cloud,
        "kind": target.kind,
        "operation": str(report.operation.value).lower(),
        "dry_run": bool(report.dry_run),
        "stage": target.stage,
        "build_url": target.build_url,
        "build_number": target.build_number,
        "job_name": target.job_name,
        "totals": {
            "usd_per_day": round(estimate.usd_per_day, 2),
            "priced": estimate.priced,
            "total": estimate.total,
            "spot": estimate.spot,
            "as_of": estimate.as_of,
            "stale": estimate.stale,
        },
        "unpriced": [
            {
                "id": item.id,
                "name": item.name,
                "region": item.region,
                "kind": item.kind,
                "type": item.type,
                "size_gb": item.size_gb,
                "reason": item.reason,
            }
            for item in estimate.unpriced_items
        ],
    }


def artifact_name(now: datetime) -> str:
    """`unpriced-<UTC yyyymmddTHHMMSS>-<pid>-<uuid4 hex>.json`."""
    stamp = _utc(now).strftime("%Y%m%dT%H%M%S")
    return f"unpriced-{stamp}-{os.getpid()}-{uuid.uuid4().hex}.json"


def write_artifact(directory: str, record: dict[str, Any], now: datetime) -> Path:
    """Write `record` into `directory` (created when missing): temp file, then `os.replace`."""
    target_dir = Path(directory)
    target_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(record, sort_keys=True)
    handle, temp_name = tempfile.mkstemp(prefix=".crc-unpriced-", suffix=".tmp", dir=target_dir)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as temp_file:
            temp_file.write(payload)
        final = target_dir / artifact_name(now)
        os.replace(temp_name, final)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise
    return final


class ArtifactNotifier:
    """Writes the unpriced resources of a report to `target.directory`; never raises."""

    name = "artifact"
    fail_open = True

    def __init__(self, target: ArtifactTarget) -> None:
        self.target = target

    def send(self, report: Report, context: RunContext) -> None:
        """Write one artifact when the report has unpriced items; dry runs are included."""
        if report.savings is None or not report.savings.unpriced_items:
            return
        try:
            record = build_artifact(report, self.target, context.now)
            write_artifact(self.target.directory, record, context.now)
        except (OSError, ValueError, TypeError) as e:
            logger.warning("Unpriced artifact not written (%s: %s)", type(e).__name__, e)
