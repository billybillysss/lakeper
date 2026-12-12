"""Offline regression checks against fixed metadata request fixtures."""

import json
from pathlib import Path

import pytest
from conftest import A, B, L, S

from lakeper import Principal
from lakeper._internal.payloads import body, create_entry, revoke_entry, update_entry
from lakeper._internal.permissions import encode, normalize_permissions


@pytest.fixture
def payloads():
    return json.loads(
        (Path(__file__).parent / "fixtures" / "metadata_access.json").read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("sql_mask", [0, 3])
@pytest.mark.parametrize("ids", [(A,), (A, B)])
def test_grants_match_metadata_protocol(payloads, sql_mask, ids):
    masks = (65, 9)
    entries = [
        create_entry(artifact, number, Principal.service_principal(identifier), pair)
        for artifact, number, pair in [(L, 1, masks), (S, 700, (1, sql_mask))]
        for identifier in ids
    ]
    expected = payloads["grant"]
    expected["artifacts"] = [
        entry for entry in expected["artifacts"] if entry["userObjectId"] in ids
    ]
    for entry in expected["artifacts"]:
        if entry["artifactObjectId"] == S:
            entry["artifactPermissions"] = sql_mask
    assert body(entries) == expected


def test_lakehouse_update_matches_metadata_protocol(payloads):
    assert body([update_entry(L, 21, (1, 0))]) == payloads["update"]


@pytest.mark.parametrize("ids", [(A,), (A, B)])
def test_revoke_matches_metadata_protocol(payloads, ids):
    users = {identifier: {"userId": i + 21} for i, identifier in enumerate(ids)}
    entries = [revoke_entry(L, users[i]["userId"]) for i in ids]
    entries += [revoke_entry(S, users[i]["userId"], sql_internal_id=700) for i in ids]
    expected = payloads["revoke"]
    user_ids = {row["userId"] for row in users.values()}
    expected["artifacts"] = [
        entry for entry in expected["artifacts"] if entry["userId"] in user_ids
    ]
    assert body(entries) == expected


@pytest.mark.parametrize("permissions,masks", [
    (["Read"], (1, 0)),
    (["Read", "Execute"], (65, 0)),
    (["Read", "ReadAll", "SubscribeOneLakeEvents"], (1, 9)),
    (["Read", "Execute", "ReadAll", "SubscribeOneLakeEvents"], (65, 9)),
])
def test_observed_masks(permissions, masks):
    assert encode(normalize_permissions(permissions)) == masks
