"""Normalize metadata access responses; reject missing, duplicate, or ambiguous structures."""

from ..exceptions import ProtocolError, ValidationError
from ..models import ArtifactSnapshot, Assignment, PermissionSnapshot, PrincipalKind, object_id
from .permissions import decode, ordered
from .transport import POWERBI_SCOPE


def internal_id(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ProtocolError("Expected a positive internal numeric ID")
    return value


def _integer(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ProtocolError("Expected a non-negative permission bitmask")
    return value


def _id(value) -> str:
    try:
        return object_id(value)
    except ValidationError:
        raise ProtocolError("Expected a principal/artifact UUID in the access response") from None


def parse_artifact(data: dict, artifact_id: str, *, sql: bool, override: int | None = None):
    if data.get("continuationToken") or data.get("continuationUri") or data.get("@odata.nextLink"):
        raise ProtocolError("Incomplete permission response; pagination is not silently ignored")
    if "artifactAccessEntities" in data:
        entities = data["artifactAccessEntities"]
        if not isinstance(entities, list):
            raise ProtocolError("Expected artifactAccessEntities collection")
        matches = [r for r in entities if isinstance(r, dict) and r.get("objectId") == artifact_id]
        if len(matches) != 1:
            raise ProtocolError("Expected exactly one matching artifact access entity")
        data = matches[0]
    if (not sql or "detail" in data) and "objectId" not in data:
        raise ProtocolError("Artifact access response is missing its object ID")
    if "objectId" in data and _id(data["objectId"]) != artifact_id:
        raise ProtocolError("Access response returned a different artifact")
    reported_id = internal_id(data.get("id"))
    if sql and override is not None and reported_id is not None and override != reported_id:
        raise ProtocolError("Configured internal artifact ID conflicts with the access response")
    assignments = []
    if "detail" in data:
        rows = data["detail"]
        if not isinstance(rows, list):
            raise ProtocolError("Expected permission detail collection")
        for row in rows:
            if not isinstance(row, dict):
                raise ProtocolError("Expected permission detail object")
            identifier = row.get("objectId") or row.get("userObjectId") or row.get("groupObjectId")
            core = _integer(row.get("permissions"))
            artifact = _integer(row.get("artifactPermissions", 0))
            names, known = decode(core, artifact, sql=sql)
            kind = (
                PrincipalKind.GROUP if row.get("groupId") or row.get("groupObjectId")
                else PrincipalKind.SERVICE_PRINCIPAL
                if row.get("aadAppId") or row.get("isServicePrincipal") is True
                else PrincipalKind.USER if row.get("userPrincipalName") else None
            )
            if not sql:
                known = known and core in (0, 1, 65) and not bool(row.get("groupId"))
            assignments.append(
                Assignment(
                    principal_id=_id(identifier),
                    permissions=names,
                    user_id=internal_id(row.get("userId")),
                    inherited=row.get("accessSource") is not None,
                    known=known,
                    raw_permissions=core,
                    raw_artifact_permissions=artifact,
                    principal_kind=kind,
                )
            )
    elif "accessDetails" in data:
        rows = data["accessDetails"]
        if not isinstance(rows, list):
            raise ProtocolError("Expected accessDetails collection")
        for row in rows:
            if not isinstance(row, dict):
                raise ProtocolError("Expected access detail object")
            principal = row.get("principal")
            detail = row.get("itemAccessDetails")
            if not isinstance(principal, dict) or not isinstance(detail, dict):
                raise ProtocolError("Expected principal and itemAccessDetails")
            if sql and str(detail.get("type", "")).lower() != "sqlendpoint":
                raise ProtocolError("SQL access response returned a different item type")
            names = detail.get("permissions")
            extra = detail.get("additionalPermissions") or []
            if (
                not isinstance(names, list)
                or not isinstance(extra, list)
                or any(not isinstance(p, str) for p in names + extra)
            ):
                raise ProtocolError("Expected named permission lists")
            combined = set(names + extra)
            valid_sql = combined in ({"Read"}, {"Read", "ReadAll", "ReadData"})
            allowed = {"Read", "Execute", "ReadAll", "SubscribeOneLakeEvents"}
            assignments.append(
                Assignment(
                    principal_id=_id(principal.get("id")),
                    permissions=ordered(combined),
                    user_id=internal_id(row.get("userId")),
                    inherited=(
                        row.get("accessSource") is not None
                        or detail.get("accessSource") is not None
                        or bool(row.get("workspaceAccessDetails"))
                    ),
                    known=valid_sql if sql else not bool(combined - allowed),
                    principal_kind=(
                        PrincipalKind(principal["type"])
                        if principal.get("type") in set(PrincipalKind) else None
                    ),
                    unknown_permissions=tuple(sorted(
                        combined - ({"Read", "ReadAll", "ReadData"} if sql else allowed)
                    )),
                )
            )
    else:
        raise ProtocolError(
            "No recognized permission collection; refusing to assume no assignments"
        )
    return ArtifactSnapshot(artifact_id, override or reported_id, tuple(assignments))


class Reader:
    def __init__(self, client):
        self.client = client
        self.transport = client._transport

    def read(self, artifacts, principal_ids: set[str]) -> PermissionSnapshot:
        snapshots = []
        numeric = {}
        for identifier, sql, override in (
            (artifacts.lakehouse_id, False, artifacts.lakehouse_internal_id),
            (artifacts.sql_id, True, artifacts.sql_internal_id),
        ):
            data = self.transport.get_json(
                f"{artifacts.metadata_origin}/metadata/access/artifacts/{identifier}",
                POWERBI_SCOPE,
            )
            snapshot = parse_artifact(data, identifier, sql=sql, override=override)
            # Check the complete response before filtering. A collision with an
            # unrequested principal is just as unsafe for a numeric-ID mutation.
            for row in snapshot.assignments:
                if row.user_id is not None:
                    previous = numeric.setdefault(row.user_id, row.principal_id)
                    if previous != row.principal_id:
                        raise ProtocolError("Multiple principals map to the same Fabric userId")
            snapshots.append(
                ArtifactSnapshot(
                    snapshot.object_id,
                    snapshot.internal_id,
                    tuple(a for a in snapshot.assignments if a.principal_id in principal_ids),
                )
            )
        return PermissionSnapshot(*snapshots)
