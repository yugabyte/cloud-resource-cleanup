"""The unpriced-artifact switch and the Jenkins variables, read once at the CLI boundary."""

import os
from typing import Any

from crc.notify.artifact import ArtifactTarget


def read_artifact_target(kind: Any) -> ArtifactTarget | None:
    """The artifact target of one pair, or None when `CRC_ARTIFACT_DIR` is unset or empty.

    `STAGE_NAME`, `BUILD_URL`, `BUILD_NUMBER` and `JOB_NAME` are None when unset.
    """
    directory = os.environ.get("CRC_ARTIFACT_DIR")
    if not directory:
        return None
    return ArtifactTarget(
        directory=directory,
        kind=None if kind is None else (str(kind) or None),
        stage=os.environ.get("STAGE_NAME"),
        build_url=os.environ.get("BUILD_URL"),
        build_number=os.environ.get("BUILD_NUMBER"),
        job_name=os.environ.get("JOB_NAME"),
    )
