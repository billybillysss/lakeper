"""Check direct access only; inherited access cannot satisfy a requested direct grant."""

from ..models import ArtifactResult, PermissionSnapshot, Status
from .permissions import ordered
from .planner import Change, active_assignments


def verify(change: Change, snapshot: PermissionSnapshot, result: ArtifactResult) -> bool:
    artifact = getattr(snapshot, change.artifact)
    rows = active_assignments(artifact, change.principal_id)
    direct = [r for r in rows if not r.inherited]
    result.after = ordered(p for row in direct for p in row.permissions)
    if not change.desired:
        matched = not direct
    else:
        matched = (
            len(direct) == 1
            and direct[0].known
            and set(direct[0].permissions) == set(change.desired)
            and (
                direct[0].principal_kind == change.principal_kind
                or (change.artifact == "sql" and direct[0].principal_kind is None)
            )
        )
    if matched:
        result.state = Status.VERIFIED
        result.reason = None
    return matched
