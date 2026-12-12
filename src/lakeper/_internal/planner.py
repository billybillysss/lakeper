"""Plan semantic add/replace operations before sending any mutation."""

from dataclasses import dataclass

from ..config import BatchOptions
from ..models import (
    ArtifactResult,
    ArtifactSnapshot,
    PermissionSnapshot,
    Principal,
    PrincipalResult,
    Status,
)
from .payloads import body, create_entry, revoke_entry, update_entry
from .permissions import encode, ordered
from .principal_resolver import resolve_user_id


@dataclass(frozen=True)
class Change:
    principal_id: str
    artifact: str
    method: str
    entry: dict
    desired: tuple[str, ...]
    principal_kind: str


@dataclass(frozen=True)
class RequestPlan:
    method: str
    changes: tuple[Change, ...]

    @property
    def payload(self) -> dict:
        # Match the reference's artifact-first ordering for multi-recipient grants.
        changes = sorted(self.changes, key=lambda c: c.artifact == "sql")
        return body([c.entry for c in changes])


@dataclass(frozen=True)
class Plan:
    results: dict[str, PrincipalResult]
    requests: tuple[RequestPlan, ...]


def active_assignments(artifact: ArtifactSnapshot, principal_id: str):
    return tuple(
        row
        for row in artifact.for_principal(principal_id)
        if row.permissions or row.raw_permissions or row.raw_artifact_permissions or not row.known
    )


def _artifact_plan(
    snapshot: PermissionSnapshot,
    artifact: ArtifactSnapshot,
    principal: Principal,
    requested: tuple[str, ...] | None,
    *,
    operation: str,
    mode: str | None,
    sql: bool,
    allow_sql_update: bool,
) -> tuple[ArtifactResult, Change | None]:
    rows = active_assignments(artifact, principal.object_id)
    direct = [row for row in rows if not row.inherited]
    before = ordered(p for row in direct for p in row.permissions)
    # None for SQL means "preserve if present, otherwise create SQL Read".
    preserve = operation == "grant" and sql and requested is None and bool(rows)
    if preserve:
        return ArtifactResult(Status.UNCHANGED, before, before), None
    if operation == "revoke":
        desired = ()
    elif mode == "add":
        desired = ordered((*before, *(requested or ("Read",))))
    else:
        desired = requested or ("Read",)
    result = ArtifactResult(Status.PLANNED, before, desired)
    if any(row.inherited for row in rows):
        result.state = Status.BLOCKED_INHERITED
        result.reason = "Inherited access is not changed by direct-assignment operations"
        return result, None
    if len(direct) > 1 or any(not row.known for row in direct):
        result.state = Status.BLOCKED_UNKNOWN
        result.reason = "Duplicate assignments or unknown permission mappings require review"
        return result, None
    if direct and (
        (not sql and direct[0].principal_kind != principal.kind)
        or (sql and direct[0].principal_kind not in (None, principal.kind))
    ):
        result.state = Status.BLOCKED_UNKNOWN
        result.reason = "Existing assignment does not match the requested principal kind"
        return result, None
    if operation == "revoke" and not direct:
        result.state = Status.ABSENT
        return result, None
    if direct and before == desired:
        result.state = Status.UNCHANGED
        return result, None
    if sql and direct and operation == "grant" and not allow_sql_update:
        result.state = Status.BLOCKED_UNKNOWN
        result.reason = "Changing existing SQL permissions requires allow_sql_replace=True"
        return result, None
    kind = "sql" if sql else "lakehouse"
    if direct:
        user_id = resolve_user_id(snapshot, principal.object_id)
        if user_id is None:
            result.state = Status.BLOCKED_UNKNOWN
            result.reason = "Cannot unambiguously resolve the Fabric internal userId"
            return result, None
        if sql and artifact.internal_id is None:
            result.state = Status.BLOCKED_UNKNOWN
            result.reason = "SQL internal artifact ID is missing; provide sql_internal_id"
            return result, None
        kwargs = {"sql_internal_id": artifact.internal_id} if sql else {}
        if operation == "revoke":
            entry = revoke_entry(artifact.object_id, user_id, **kwargs)
        else:
            entry = update_entry(artifact.object_id, user_id, encode(desired, sql=sql), **kwargs)
        return result, Change(principal.object_id, kind, "PUT", entry, desired, principal.kind)
    if artifact.internal_id is None:
        result.state = Status.BLOCKED_UNKNOWN
        result.reason = (
            f"{kind} internal artifact ID is missing; provide an explicit discovery override"
        )
        return result, None
    entry = create_entry(
        artifact.object_id, artifact.internal_id, principal, encode(desired, sql=sql)
    )
    return result, Change(principal.object_id, kind, "POST", entry, desired, principal.kind)


def make_plan(
    snapshot: PermissionSnapshot,
    principals: tuple[Principal, ...],
    *,
    operation: str,
    mode: str | None,
    permissions: tuple[str, ...],
    sql_permissions: tuple[str, ...] | None,
    batch: BatchOptions,
    allow_sql_update: bool = False,
) -> Plan:
    results = {}
    changes: list[Change] = []
    for principal in principals:
        lakehouse, lakehouse_change = _artifact_plan(
            snapshot, snapshot.lakehouse, principal, permissions,
            operation=operation, mode=mode, sql=False, allow_sql_update=allow_sql_update,
        )
        sql, sql_change = _artifact_plan(
            snapshot, snapshot.sql, principal, sql_permissions,
            operation=operation, mode=mode, sql=True, allow_sql_update=allow_sql_update,
        )
        results[principal.object_id] = PrincipalResult(lakehouse, sql)
        principal_changes = [c for c in (lakehouse_change, sql_change) if c is not None]
        if any(r.state.value.startswith("blocked") for r in (lakehouse, sql)):
            # Do not silently perform half of a principal's requested change when
            # the other half was known to be unsafe at planning time.
            for result in (lakehouse, sql):
                if result.state == Status.PLANNED:
                    result.state = Status.BLOCKED_EXISTING
                    result.reason = "Another artifact for this principal requires review"
        else:
            changes.extend(principal_changes)
    requests = []
    for method, size in (("POST", batch.grant_size), ("PUT", batch.put_size)):
        by_principal: dict[str, list[Change]] = {}
        for change in changes:
            if change.method == method:
                by_principal.setdefault(change.principal_id, []).append(change)
        groups = list(by_principal.values())
        for offset in range(0, len(groups), size):
            requests.append(
                RequestPlan(
                    method, tuple(c for group in groups[offset:offset + size] for c in group)
                )
            )
    return Plan(results, tuple(requests))
