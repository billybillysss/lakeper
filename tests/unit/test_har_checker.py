import json

import pytest
from conftest import A, L, S

from lakeper import Principal, ProtocolError
from lakeper._internal.payloads import body, create_entry, revoke_entry, update_entry
from tools.check_har import check


def capture(tmp_path, payload, *, method="POST", path="/metadata/access"):
    file = tmp_path / "capture.har"
    file.write_text(
        json.dumps({
            "log": {
                "entries": [{
                    "request": {
                        "method": method,
                        "url": f"https://example.invalid{path}",
                        "postData": {"text": json.dumps(payload)},
                    },
                }],
            },
        }),
        encoding="utf-8-sig",
    )
    return file


@pytest.mark.parametrize(
    ("method", "rows"),
    [
        (
            "POST",
            [
                create_entry(L, 1, Principal.service_principal(A), (65, 9)),
                create_entry(S, 700, Principal.service_principal(A), (1, 3)),
            ],
        ),
        ("PUT", [update_entry(L, 21, (1, 0))]),
        ("PUT", [revoke_entry(L, 21), revoke_entry(S, 21, sql_internal_id=700)]),
    ],
)
def test_rebuilds_captured_bodies_without_http(tmp_path, method, rows):
    assert check(capture(tmp_path, body(rows), method=method)) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"permissions": True},
        {"permissions": 2},
        {"artifactPermissions": 16},
        {"isServicePrincipal": "true"},
        {"id": False},
        {"groupId": 7},
        {"unexpectedField": "do not silently discard"},
    ],
)
def test_rejects_unrecognized_grant_structure(tmp_path, changes):
    row = create_entry(L, 1, Principal.service_principal(A), (1, 0))
    row.update(changes)
    with pytest.raises((ValueError, ProtocolError)):
        check(capture(tmp_path, body([row])))


def test_ignores_nonmatching_routes(tmp_path):
    assert check(capture(tmp_path, {}, path="/another/route")) == 0
