"""Pure undocumented /metadata/access request builders."""

from ..models import Principal


def create_entry(
    artifact_id: str,
    artifact_internal_id: int,
    principal: Principal,
    masks: tuple[int, int],
) -> dict:
    return {
        "id": artifact_internal_id,
        "artifactObjectId": artifact_id,
        "userObjectId": principal.object_id,
        "userId": None,
        "groupId": None,
        "groupObjectId": None,
        "isServicePrincipal": principal.kind == "ServicePrincipal",
        "permissions": masks[0],
        "artifactPermissions": masks[1],
    }


def update_entry(
    artifact_id: str, user_id: int, masks: tuple[int, int], *, sql_internal_id: int | None = None
) -> dict:
    entry = {
        "artifactObjectId": artifact_id,
        "userId": user_id,
        "permissions": masks[0],
        "artifactPermissions": masks[1],
    }
    if sql_internal_id is not None:
        entry["id"] = sql_internal_id
    return entry


def revoke_entry(artifact_id: str, user_id: int, *, sql_internal_id: int | None = None) -> dict:
    entry = {"artifactObjectId": artifact_id, "userId": user_id, "permissions": 0}
    if sql_internal_id is not None:
        entry["id"] = sql_internal_id
    return entry


def body(entries: list[dict]) -> dict:
    return {
        "dashboards": [],
        "reports": [],
        "workbooks": [],
        "models": [],
        "datamarts": [],
        "artifacts": entries,
    }
