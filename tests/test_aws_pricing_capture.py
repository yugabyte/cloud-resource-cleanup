"""The AWS VM and disk cleaners put the facts a run is priced from on their candidates."""

import datetime
from typing import Any

from crc.aws.vm.judge import InstanceJudge
from crc.aws.vm.settings import settings_from_options
from crc.core.pricing import EXTRA_LIFECYCLE, EXTRA_SIZE_GB, EXTRA_VOLUME_TYPE
from tests.test_aws_disk_engine import FakeEc2, cleaner, context, volume

NOW = datetime.datetime(2026, 3, 1, 12, 0, 0, tzinfo=datetime.UTC)
ATTACHED = NOW - datetime.timedelta(days=3)


class FakeVmClient:
    def describe_network_interfaces(self, **kwargs: Any) -> dict[str, Any]:
        return {"NetworkInterfaces": [{"Attachment": {"AttachTime": ATTACHED}}]}


def instance(**extra: Any) -> dict[str, Any]:
    item: dict[str, Any] = {
        "InstanceId": "i-1",
        "InstanceType": "m5.xlarge",
        "Tags": [{"Key": "Name", "Value": "foo"}],
        "NetworkInterfaces": [{"NetworkInterfaceId": "eni-1"}],
    }
    item.update(extra)
    return item


def judge_candidates(inst: dict[str, Any]) -> Any:
    options = {"age": {"hours": 6}, "filter_tags": {}, "exception_tags": {}}
    judge = InstanceJudge(settings_from_options(options))
    found, _ = judge.filter_instances(
        FakeVmClient(),  # type: ignore[arg-type]
        {"Reservations": [{"Instances": [inst]}]},
        "us-west-2",
        NOW,
    )
    return found


def test_vm_candidate_carries_instance_type_and_region() -> None:
    (candidate,) = judge_candidates(instance())
    assert candidate.instance_type == "m5.xlarge"
    assert candidate.region == "us-west-2"
    assert candidate.extra[EXTRA_LIFECYCLE] == ""


def test_vm_candidate_marks_a_spot_instance() -> None:
    (candidate,) = judge_candidates(instance(InstanceLifecycle="spot"))
    assert candidate.extra[EXTRA_LIFECYCLE] == "spot"


def test_disk_candidate_carries_size_and_volume_type_and_keeps_the_volume_id() -> None:
    ec2 = FakeEc2([volume("vol-9", Size=500, VolumeType="gp3")])
    plan = cleaner(ec2).plan(context())
    (candidate,) = plan.candidates
    assert candidate.extra["VolumeId"] == "vol-9"
    assert candidate.extra[EXTRA_SIZE_GB] == 500  # noqa: PLR2004 - the fixture's size
    assert candidate.extra[EXTRA_VOLUME_TYPE] == "gp3"
