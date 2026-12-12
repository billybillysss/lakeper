import json
from uuid import UUID

import pytest
import requests
from conftest import ROOT, A, B, C, L, S, discovery, lakehouse, response, sql

from lakeper import (
    BatchOptions,
    ConfigurationError,
    ExperimentalOptions,
    Principal,
    ProtocolError,
    RetryOptions,
    Status,
    ValidationError,
)
from lakeper._internal.journal import Journal


def test_grant_executes_by_default_and_is_serializable(harness):
    harness.stub([lakehouse(), sql()], [lakehouse([A]), sql([A])], writes=1)
    result = harness.lh.grant(A)
    assert result.planned_requests == 1
    assert result.applied is True
    assert result.results[A].state == Status.VERIFIED
    assert result.summary == {"verified": 1}
    assert len(harness.sends()) == 1
    assert harness.journal.exists()
    assert "verified" in json.dumps(result.to_dict())


def test_inspect_is_read_only_and_does_not_journal(harness):
    harness.stub([lakehouse([A]), sql([A])])
    snapshot = harness.lh.inspect(A)
    assert snapshot.lakehouse.for_principal(A)
    assert not harness.sends()
    assert not harness.journal.exists()


def test_bulk_deduplication_and_observed_artifact_order(harness):
    harness.stub([lakehouse(), sql()], [lakehouse([A, B, C]), sql([A, B, C])], writes=2)
    result = harness.lh.grant([A, B, A, C])
    assert result.summary == {"verified": 3}
    assert result.sent_requests == 2
    first = harness.sends()[0]
    assert first.args[0] == "POST"
    assert [e["id"] for e in first.kwargs["json"]["artifacts"]] == [1, 1, 700, 700]
    assert [e["userObjectId"] for e in first.kwargs["json"]["artifacts"]] == [A, B, A, B]
    records = [json.loads(line) for line in harness.journal.read_text().splitlines()]
    assert [r["event"] for r in records] == ["plan", "dispatch", "dispatch", "result"]
    assert "private-token" not in harness.journal.read_text()
    assert result.after is not None


def test_add_unions_existing_direct_permissions(harness):
    harness.stub(
        [lakehouse([A], (1, 9)), sql([A])],
        [lakehouse([A], (65, 9)), sql([A])],
        writes=1,
    )
    result = harness.lh.grant(A, ["Read", "Execute"])
    assert result.results[A].state == Status.VERIFIED
    assert result.results[A].lakehouse.desired == (
        "Read", "Execute", "ReadAll", "SubscribeOneLakeEvents",
    )
    assert harness.sends()[0].args[0] == "PUT"
    assert harness.sends()[0].kwargs["json"]["artifacts"] == [
        {"artifactObjectId": L, "userId": 21, "permissions": 65, "artifactPermissions": 9}
    ]


def test_replace_lakehouse_preserves_sql_by_default(harness):
    harness.stub(
        [lakehouse([A], (65, 9)), sql([A], ("Read", "ReadAll", "ReadData"))],
        [lakehouse([A]), sql([A], ("Read", "ReadAll", "ReadData"))],
        writes=1,
    )
    result = harness.lh.grant(A, ["Read"], mode="replace")
    assert result.summary == {"verified": 1}
    assert result.results[A].sql.state == Status.UNCHANGED
    assert harness.sends()[0].kwargs["json"]["artifacts"] == [
        {"artifactObjectId": L, "userId": 21, "permissions": 1, "artifactPermissions": 0}
    ]


def test_preserved_sql_is_checked_on_readback(harness):
    harness.stub(
        [lakehouse([A]), sql([A], ("Read", "ReadAll", "ReadData"))],
        [lakehouse([A], (65, 0)), sql([A])],
        writes=1,
    )
    result = harness.lh.grant(A, ["Read", "Execute"])
    assert result.results[A].state == Status.PENDING_VERIFICATION
    assert result.results[A].lakehouse.state == Status.VERIFIED
    assert result.results[A].sql.state == Status.PENDING_VERIFICATION


def test_create_with_paired_sql_permissions(harness):
    harness.stub(
        [lakehouse(), sql()],
        [lakehouse([A]), sql([A], ("Read", "ReadAll", "ReadData"))],
        writes=1,
    )
    result = harness.lh.grant(A, sql_permissions=["Read", "ReadData", "ReadAll"])
    assert result.summary == {"verified": 1}
    assert harness.sends()[0].kwargs["json"]["artifacts"][1]["artifactPermissions"] == 3


def test_identical_permissions_are_noop(harness):
    harness.stub([lakehouse([A]), sql([A])])
    result = harness.lh.grant(A, ["Read"])
    assert result.results[A].state == Status.UNCHANGED
    assert result.planned_requests == 0
    assert not harness.sends()
    assert not harness.journal.exists()


def test_partial_existing_pairs_can_be_completed(harness):
    harness.stub(
        [lakehouse(), sql([A])], [lakehouse([A]), sql([A])], writes=1,
    )
    result = harness.lh.grant(A)
    assert result.summary == {"verified": 1}
    entries = harness.sends()[0].kwargs["json"]["artifacts"]
    assert len(entries) == 1 and entries[0]["artifactObjectId"] == L


def test_existing_lakehouse_can_create_missing_sql(harness):
    harness.stub([lakehouse([A]), sql()], [lakehouse([A]), sql([A])], writes=1)
    result = harness.lh.grant(A)
    assert result.summary == {"verified": 1}
    entries = harness.sends()[0].kwargs["json"]["artifacts"]
    assert len(entries) == 1 and entries[0]["artifactObjectId"] == S


def test_revoke_resolves_internal_id_and_uses_exact_shape(harness):
    harness.stub([lakehouse([A]), sql([A])], [lakehouse(), sql()], writes=1)
    result = harness.lh.revoke(A)
    assert result.summary == {"verified": 1}
    assert harness.sends()[0].kwargs["json"]["artifacts"] == [
        {"artifactObjectId": L, "userId": 21, "permissions": 0},
        {"artifactObjectId": S, "id": 700, "userId": 21, "permissions": 0},
    ]


def test_absent_revoke_is_noop(harness):
    harness.stub([lakehouse(), sql()])
    result = harness.lh.revoke(A)
    assert result.summary == {"absent": 1}
    assert not harness.sends()


def test_sql_only_revoke_is_blocked_without_internal_user_id(harness):
    before = sql([A])
    before["detail"][0].pop("userId")
    harness.stub([lakehouse(), before])
    result = harness.lh.revoke(A)
    assert result.results[A].state == Status.BLOCKED_UNKNOWN
    assert not harness.sends()


def test_stale_readback_remains_pending(harness):
    harness.stub([lakehouse([A]), sql([A])], [lakehouse(), sql([A])], writes=1)
    result = harness.lh.revoke(A)
    assert result.results[A].state == Status.PENDING_VERIFICATION
    assert result.results[A].lakehouse.state == Status.VERIFIED


def test_inherited_permissions_are_blocked(harness):
    harness.stub([lakehouse([A], inherited=True), sql([A])])
    result = harness.lh.revoke(A)
    assert result.results[A].state == Status.BLOCKED_INHERITED
    assert not harness.sends()


def test_unknown_bits_are_blocked_not_dropped(harness):
    harness.stub([lakehouse([A], (3, 9)), sql([A])])
    result = harness.lh.grant(A, ["Read"], mode="replace")
    assert result.results[A].state == Status.BLOCKED_UNKNOWN
    assert not harness.sends()


def test_mismatched_principal_kind_is_blocked(harness):
    harness.stub([lakehouse([A], kind="User"), sql([A])])
    result = harness.lh.revoke(A)
    assert result.results[A].state == Status.BLOCKED_UNKNOWN
    assert not harness.sends()


def test_duplicate_assignments_are_blocked(harness):
    before = lakehouse([A])
    before["detail"].append(before["detail"][0].copy())
    harness.stub([before, sql([A])])
    result = harness.lh.grant(A, ["Read", "Execute"])
    assert result.results[A].state == Status.BLOCKED_UNKNOWN
    assert not harness.sends()


def test_numeric_id_collisions_fail_closed(harness):
    before = lakehouse([A, B])
    before["detail"][1]["userId"] = 21
    harness.stub([before, sql([A, B])])
    with pytest.raises(ProtocolError, match="same Fabric userId"):
        harness.lh.revoke([A, B])
    assert not harness.sends()


@pytest.mark.parametrize("field", ["continuationToken", "continuationUri"])
def test_incomplete_permission_responses_fail_closed(harness, field):
    before = lakehouse()
    before[field] = "more"
    harness.stub([before, sql()])
    with pytest.raises(ProtocolError, match="Incomplete"):
        harness.lh.grant(A)
    assert not harness.sends()


def test_empty_response_is_not_treated_as_empty_permissions(harness):
    harness.stub([{}, sql()])
    with pytest.raises(ProtocolError):
        harness.lh.grant(A)
    assert not harness.sends()


def test_sql_wrong_item_id_fails_closed(harness):
    before = sql([A])
    before["objectId"] = L
    harness.stub([lakehouse([A]), before])
    with pytest.raises(ProtocolError, match="different artifact"):
        harness.lh.revoke(A)


@pytest.mark.parametrize(
    "call",
    [
        lambda h: h.lh.grant(A, []),
        lambda h: h.lh.grant(A, ["Read", "Write"]),
        lambda h: h.lh.grant(A, ["Read", "Reshare"]),
        lambda h: h.lh.grant(A, ["Read", "ReadAll"]),
        lambda h: h.lh.grant(A, mode="patch"),
        lambda h: h.lh.grant(A, sql_permissions=[]),
        lambda h: h.lh.grant(A, sql_permissions=["Read", "ReadData"]),
        lambda h: h.lh.grant([]),
        lambda h: h.lh.grant("not-a-guid"),
        lambda h: h.lh.grant(str(UUID(int=0))),
        lambda h: h.lh.grant(Principal.user(A)),
        lambda h: h.lh.grant(Principal.group(A)),
        lambda h: h.lh.grant(A, mode="replace", sql_permissions=["Read"]),
    ],
)
def test_validation_guards_run_before_network(harness, call):
    with pytest.raises((ValidationError, ConfigurationError)):
        call(harness)
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("method", ["grant", "revoke"])
@pytest.mark.parametrize("apply", [False, True])
def test_removed_apply_keyword_is_rejected_before_network(harness, method, apply):
    with pytest.raises(TypeError, match="apply"):
        getattr(harness.lh, method)(A, apply=apply)
    harness.session.request.assert_not_called()


def test_experimental_users_use_false_boolean(harness):
    harness.client.experimental = ExperimentalOptions(allow_users=True)
    harness.stub(
        [lakehouse(), sql()],
        [lakehouse([A], kind="User"), sql([A])],
        writes=1,
    )
    result = harness.lh.grant(Principal.user(A))
    assert result.summary == {"verified": 1}
    assert not harness.sends()[0].kwargs["json"]["artifacts"][0]["isServicePrincipal"]


def test_sql_add_preserves_higher_existing_permissions(harness):
    harness.stub([lakehouse([A]), sql([A], ("Read", "ReadData", "ReadAll"))])
    result = harness.lh.grant(A, sql_permissions=["Read"])
    assert result.results[A].state == Status.UNCHANGED
    assert not harness.sends()


def test_sql_upgrade_is_experimental(harness):
    harness.stub([lakehouse([A]), sql([A])])
    result = harness.lh.grant(A, sql_permissions=["Read", "ReadData", "ReadAll"])
    assert result.results[A].state == Status.BLOCKED_UNKNOWN
    assert not harness.sends()


def test_experimental_sql_replace_has_own_artifact_outcome(harness):
    harness.client.experimental = ExperimentalOptions(allow_sql_replace=True)
    harness.stub(
        [lakehouse([A]), sql([A], ("Read", "ReadData", "ReadAll"))],
        [lakehouse([A]), sql([A])],
        writes=1,
    )
    result = harness.lh.grant(A, mode="replace", sql_permissions=["Read"])
    assert result.results[A].state == Status.VERIFIED
    assert harness.sends()[0].kwargs["json"]["artifacts"] == [
        {
            "artifactObjectId": S, "id": 700, "userId": 21,
            "permissions": 1, "artifactPermissions": 0,
        },
    ]


def test_user_id_collision_with_unrequested_principal_blocks_writes(harness):
    data = lakehouse([A, B])
    data["detail"][1]["userId"] = data["detail"][0]["userId"]
    harness.stub([data, sql([A])])
    with pytest.raises(ProtocolError, match="same Fabric userId"):
        harness.lh.revoke(A)
    assert not harness.sends()


def test_thousand_principals_use_snapshot_reads_not_per_principal_reads(harness):
    harness.client.batch = BatchOptions(grant_size=20)
    harness.client.experimental = ExperimentalOptions(allow_unverified_batches=True)
    identifiers = [str(UUID(int=n)) for n in range(11, 1011)]
    harness.stub(
        [lakehouse(), sql()], [lakehouse(identifiers), sql(identifiers)], writes=50,
    )
    result = harness.lh.grant(identifiers)
    assert result.summary == {"verified": 1000}
    assert len(harness.sends()) == 50
    assert harness.session.request.call_count == 56


def test_429_stops_writes_and_marks_remaining_unsent(harness):
    harness.session.request.side_effect = discovery() + [
        response(lakehouse()), response(sql()),
        response(status=429, headers={"Retry-After": "1"}),
        response(lakehouse()), response(sql()),
    ]
    result = harness.lh.grant([A, B, C])
    assert result.error["http"] == 429
    assert len(harness.sends()) == 1
    assert result.results[A].state == Status.UNKNOWN_RECONCILE
    assert result.results[C].state == Status.UNSENT
    assert result.results[C].lakehouse.after is None


def test_write_timeout_is_not_replayed(harness):
    harness.session.request.side_effect = discovery() + [
        response(lakehouse()), response(sql()), requests.Timeout("private-token"),
        response(lakehouse()), response(sql()),
    ]
    result = harness.lh.grant(A)
    assert result.results[A].state == Status.UNKNOWN_RECONCILE
    assert len(harness.sends()) == 1
    assert "private-token" not in harness.journal.read_text()
    assert "private-token" not in json.dumps(result.to_dict())


def test_timeout_can_reconcile_as_verified_without_replay(harness):
    harness.session.request.side_effect = discovery() + [
        response(lakehouse()), response(sql()), requests.Timeout(),
        response(lakehouse([A])), response(sql([A])),
    ]
    result = harness.lh.grant(A)
    assert result.results[A].state == Status.VERIFIED
    assert result.error["type"] == "transport_error"
    assert len(harness.sends()) == 1


def test_prior_success_is_verified_even_when_later_batch_fails(harness):
    harness.session.request.side_effect = discovery() + [
        response(lakehouse()), response(sql()),
        response(), requests.ConnectionError(),
        response(lakehouse([A, B])), response(sql([A, B])),
    ]
    result = harness.lh.grant([A, B, C])
    assert result.results[A].state == Status.VERIFIED
    assert result.results[B].state == Status.VERIFIED
    assert result.results[C].state == Status.UNKNOWN_RECONCILE


def test_verification_failure_preserves_accepted_outcome(harness):
    harness.session.request.side_effect = discovery() + [
        response(lakehouse()), response(sql()), response(), requests.Timeout(),
    ]
    result = harness.lh.grant(A)
    assert result.results[A].state == Status.PENDING_VERIFICATION
    assert result.error["type"] == "verification_error"
    assert len(harness.sends()) == 1


def test_verification_polling_is_read_only(harness):
    harness.client.retry = RetryOptions(read_retries=0, verification_attempts=2)
    harness.session.request.side_effect = discovery() + [
        response(lakehouse()), response(sql()), response(),
        response(lakehouse()), response(sql()),
        response(lakehouse([A])), response(sql([A])),
    ]
    result = harness.lh.grant(A)
    assert result.results[A].state == Status.VERIFIED
    assert len(harness.sends()) == 1


def test_unwritable_initial_journal_prevents_writes(harness, tmp_path):
    harness.client.journal = tmp_path / "missing-parent" / "audit.jsonl"
    harness.stub([lakehouse(), sql()])
    with pytest.raises(OSError):
        harness.lh.grant(A)
    assert not harness.sends()


def test_final_journal_failure_does_not_lose_write_result(harness, monkeypatch):
    harness.stub([lakehouse(), sql()], [lakehouse([A]), sql([A])], writes=1)
    original = Journal.append

    def append(self, event, *args):
        if event == "result":
            raise OSError("disk failure")
        return original(self, event, *args)

    monkeypatch.setattr(Journal, "append", append)
    result = harness.lh.grant(A)
    assert result.results[A].state == Status.VERIFIED
    assert result.journal_errors


def test_external_session_and_credential_remain_caller_owned(harness):
    harness.client.close()
    harness.session.close.assert_not_called()
    harness.credential.close.assert_not_called()
    with pytest.raises(ConfigurationError, match="closed"):
        harness.lh.inspect(A)


def test_inspect_can_read_group_without_enabling_group_writes(harness):
    harness.stub([lakehouse(), sql()])
    snapshot = harness.lh.inspect(Principal.group(A))
    assert snapshot.lakehouse.assignments == ()
    assert not harness.sends()


def test_inspect_and_grant_reuse_discovery_but_refresh_access(harness):
    harness.session.request.side_effect = discovery() + [
        response(lakehouse([A])), response(sql([A])),
        response(lakehouse([A])), response(sql([A])),
    ]
    harness.lh.inspect(A)
    assert harness.lh.grant(A).results[A].state == Status.UNCHANGED
    assert harness.session.request.call_count == 6


def test_sql_reads_use_metadata_route_and_powerbi_audience(harness):
    harness.stub([lakehouse(), sql()], [lakehouse([A]), sql([A])], writes=1)
    assert harness.lh.grant(A).summary == {"verified": 1}
    urls = [call.args[1] for call in harness.session.request.call_args_list]
    assert urls.count(f"{ROOT}/metadata/access/artifacts/{S}") == 2
    assert not any("/admin/" in url for url in urls)
    # Only public Lakehouse discovery uses the Fabric audience.
    scopes = [call.args[0] for call in harness.credential.get_token.call_args_list]
    assert scopes.count("https://api.fabric.microsoft.com/.default") == 1
    assert scopes.count("https://analysis.windows.net/powerbi/api/.default") == len(urls) - 1


def test_sql_metadata_inspection_preserves_raw_masks_and_user_id(harness):
    before = sql([A])
    before["detail"][0].pop("artifactPermissions")
    harness.stub([lakehouse(), before])
    assignment, = harness.lh.inspect(A).sql.assignments
    assert assignment.permissions == ("Read",)
    assert assignment.user_id == 21
    assert assignment.raw_permissions == 1
    assert assignment.raw_artifact_permissions == 0
    assert assignment.known


@pytest.mark.parametrize("core,artifact", [(65, 0), (327, 15), (1, 8)])
def test_unknown_sql_metadata_masks_block_writes(harness, core, artifact):
    before = sql([A])
    before["detail"][0].update(permissions=core, artifactPermissions=artifact)
    harness.stub([lakehouse([A]), before])
    assert harness.lh.revoke(A).results[A].state == Status.BLOCKED_UNKNOWN
    assert not harness.sends()


def test_inherited_sql_metadata_assignment_blocks_revoke(harness):
    before = sql([A])
    before["detail"][0]["accessSource"] = {"folderRoleId": 1}
    harness.stub([lakehouse([A]), before])
    assert harness.lh.revoke(A).results[A].state == Status.BLOCKED_INHERITED
    assert not harness.sends()


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d.pop("objectId"), "missing its object ID"),
        (lambda d: d.update(id=701), "conflicts"),
        (lambda d: d.update(continuationToken="more"), "Incomplete"),
        (lambda d: d["detail"][0].update(userId=21, objectId=B), "same Fabric userId"),
    ],
)
def test_sql_metadata_validation_fails_before_writes(harness, change, message):
    before = sql([A])
    change(before)
    harness.stub([lakehouse([A]), before])
    with pytest.raises(ProtocolError, match=message):
        harness.lh.revoke(A)
    assert not harness.sends()


def test_sql_only_metadata_assignment_can_be_revoked_with_verified_ids(harness):
    harness.stub([lakehouse(), sql([A])], [lakehouse(), sql()], writes=1)
    assert harness.lh.revoke(A).summary == {"verified": 1}
    assert harness.sends()[0].kwargs["json"]["artifacts"] == [
        {"artifactObjectId": S, "id": 700, "userId": 21, "permissions": 0},
    ]
