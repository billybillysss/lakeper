"""Validate matching local HAR bodies with lakeper builders. Never sends requests."""

import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit

from lakeper import Principal, PrincipalKind
from lakeper._internal.payloads import body, create_entry, revoke_entry, update_entry
from lakeper._internal.reader import internal_id
from lakeper.models import object_id


def check(file: str | Path) -> int:
    entries = json.loads(Path(file).read_text(encoding="utf-8-sig"))["log"]["entries"]
    count = 0
    for entry in entries:
        request = entry["request"]
        method = request["method"]
        if method not in ("POST", "PUT") or urlsplit(request["url"]).path != "/metadata/access":
            continue
        raw = json.loads(request["postData"]["text"])
        if not isinstance(raw.get("artifacts"), list) or not raw["artifacts"]:
            raise ValueError(f"Missing artifacts at match {count + 1}")
        rebuilt = []
        for row in raw["artifacts"]:
            artifact_id = object_id(row["artifactObjectId"])
            core, extra = row["permissions"], row.get("artifactPermissions", 0)
            if (
                type(core) is not int or core not in (0, 1, 65)
                or type(extra) is not int or extra not in (0, 1, 3, 8, 9)
            ):
                raise ValueError(f"Unrecognized permission masks at match {count + 1}")
            if method == "POST":
                if type(row.get("isServicePrincipal")) is not bool or core == 0:
                    raise ValueError(f"Unexpected grant at match {count + 1}")
                kind = (
                    PrincipalKind.SERVICE_PRINCIPAL
                    if row["isServicePrincipal"] else PrincipalKind.USER
                )
                number = internal_id(row.get("id"))
                if number is None:
                    raise ValueError(f"Missing grant artifact ID at match {count + 1}")
                rebuilt.append(
                    create_entry(
                        artifact_id, number, Principal(row["userObjectId"], kind), (core, extra)
                    )
                )
            else:
                user_id = internal_id(row.get("userId"))
                if user_id is None:
                    raise ValueError(f"Missing recipient ID at match {count + 1}")
                kwargs = {"sql_internal_id": internal_id(row["id"])} if "id" in row else {}
                rebuilt.append(
                    revoke_entry(artifact_id, user_id, **kwargs) if core == 0
                    else update_entry(artifact_id, user_id, (core, extra), **kwargs)
                )
        if body(rebuilt) != raw:
            raise ValueError(f"Unexpected request structure at match {count + 1}")
        count += 1
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    args = parser.parse_args()
    total = sum(check(file) for file in args.files)
    if not total:
        raise SystemExit("No matching requests")
    print(f"{total} matching request bodies. Structure check only; nothing was sent.")


if __name__ == "__main__":
    main()
