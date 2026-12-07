"""The unpriced-resources artifact: content, atomic write, fail-open notifier, env reader."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from crc.cli.artifact_target import read_artifact_target
from crc.core.cleaner import Operation, RunContext
from crc.core.pricing import REASON_NO_TYPE, REASON_SPOT, Estimate, UnpricedItem
from crc.core.report import VM, Report, Section
from crc.notify.artifact import (
    ArtifactNotifier,
    ArtifactTarget,
    artifact_name,
    build_artifact,
    write_artifact,
)

NOW = datetime(2026, 12, 7, 7, 0, 0, tzinfo=UTC)
ITEMS = (
    UnpricedItem("i-1", "web", "us-east-1", "vm", "m9g.large", REASON_NO_TYPE),
    UnpricedItem("i-2", "db", "us-east-1", "vm", "m5.large", REASON_SPOT),
)
EST = Estimate(5.0, 1, 3, 1, ("m9g.large x1",), "2026-12-01", False, ITEMS)
TARGET = ArtifactTarget("/unused", "vm", "Stage A", "http://j/1", "7", "crc-job")


def _report(savings: Estimate | None) -> Report:
    return Report("aws", Operation.DELETE, True, (Section(VM, ("i-1",)),), savings=savings)


def _context() -> RunContext:
    return RunContext(dry_run=True, operation=Operation.DELETE, options={}, now=NOW)


def test_build_artifact_has_run_facts_totals_and_every_unpriced_item() -> None:
    data = build_artifact(_report(EST), TARGET, NOW)
    assert data["version"] == 1
    assert data["written_at"] == "2026-12-07T07:00:00Z"
    assert (data["cloud"], data["kind"], data["operation"], data["dry_run"]) == (
        "aws",
        "vm",
        "delete",
        True,
    )
    assert (data["stage"], data["build_number"], data["job_name"]) == ("Stage A", "7", "crc-job")
    assert data["totals"]["priced"] == 1 and data["totals"]["total"] == 3  # noqa: PLR2004 - fixture counts
    assert [(i["id"], i["reason"]) for i in data["unpriced"]] == [
        ("i-1", REASON_NO_TYPE),
        ("i-2", REASON_SPOT),
    ]


def test_build_artifact_without_savings_is_refused() -> None:
    with pytest.raises(ValueError, match="no savings"):
        build_artifact(_report(None), TARGET, NOW)


def test_write_artifact_creates_the_directory_and_leaves_no_temp_file(tmp_path: Path) -> None:
    target_dir = tmp_path / "out" / "nested"
    path = write_artifact(str(target_dir), {"a": 1}, NOW)
    assert path.parent == target_dir
    assert path.name.startswith("unpriced-20261207T070000-")
    assert json.loads(path.read_text()) == {"a": 1}
    assert [p.name for p in target_dir.iterdir()] == [path.name]
    assert artifact_name(NOW) != artifact_name(NOW)


def test_notifier_writes_one_file_for_unpriced_items_in_a_dry_run(tmp_path: Path) -> None:
    ArtifactNotifier(ArtifactTarget(str(tmp_path))).send(_report(EST), _context())
    files = list(tmp_path.glob("unpriced-*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text())["dry_run"] is True


def test_notifier_writes_nothing_without_unpriced_items(tmp_path: Path) -> None:
    notifier = ArtifactNotifier(ArtifactTarget(str(tmp_path)))
    notifier.send(_report(None), _context())
    notifier.send(_report(Estimate(1.0, 1, 1)), _context())
    assert list(tmp_path.iterdir()) == []


def test_notifier_is_fail_open_when_the_directory_is_a_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    notifier = ArtifactNotifier(ArtifactTarget(str(blocker)))
    assert notifier.fail_open is True
    notifier.send(_report(EST), _context())
    assert "Unpriced artifact not written" in caplog.text


def test_env_reader_is_off_unless_the_directory_is_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CRC_ARTIFACT_DIR", raising=False)
    assert read_artifact_target("vm") is None
    monkeypatch.setenv("CRC_ARTIFACT_DIR", "")
    assert read_artifact_target("vm") is None
    monkeypatch.setenv("CRC_ARTIFACT_DIR", "/w/art")
    monkeypatch.setenv("BUILD_NUMBER", "42")
    monkeypatch.delenv("STAGE_NAME", raising=False)
    monkeypatch.delenv("BUILD_URL", raising=False)
    monkeypatch.setenv("JOB_NAME", "crc-job")
    assert read_artifact_target("vm") == ArtifactTarget("/w/art", "vm", None, None, "42", "crc-job")
