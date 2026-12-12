"""Opt-in, read-only integration smoke test. Never grants or revokes access."""

import os

import pytest

from lakeper import Lakeper

pytestmark = pytest.mark.skipif(
    os.getenv("LAKEPER_RUN_LIVE") != "1",
    reason="Set LAKEPER_RUN_LIVE=1 and FABRIC_* identifiers to run read-only integration",
)


def test_live_inspect():
    with Lakeper(
        os.environ["FABRIC_WORKSPACE_ID"],
        base_url=os.getenv("FABRIC_METADATA_ORIGIN"),
    ) as client:
        snapshot = client.lakehouse(os.environ["FABRIC_LAKEHOUSE_ID"]).inspect(
            os.environ["FABRIC_PRINCIPAL_OBJECT_ID"]
        )
    assert snapshot.lakehouse.object_id == os.environ["FABRIC_LAKEHOUSE_ID"].lower()
