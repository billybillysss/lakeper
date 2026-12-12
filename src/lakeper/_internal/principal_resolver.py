"""Resolve internal Fabric recipient IDs, never confuse them with Entra object IDs."""

from ..models import PermissionSnapshot


def resolve_user_id(snapshot: PermissionSnapshot, principal_id: str) -> int | None:
    ids = {
        assignment.user_id
        for artifact in (snapshot.lakehouse, snapshot.sql)
        for assignment in artifact.for_principal(principal_id)
        if assignment.user_id is not None and not assignment.inherited
    }
    # The reference used a shared tenant-internal userId for the associated artifacts.
    # Ambiguous IDs are blocked instead of choosing one arbitrarily.
    return next(iter(ids)) if len(ids) == 1 else None
