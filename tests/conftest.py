from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from lakeper import BatchOptions, Endpoints, Lakeper, RetryOptions

W, L, S = [str(UUID(int=i)) for i in range(1, 4)]
A, B, C = [str(UUID(int=i)) for i in range(10, 13)]
ROOT = "https://wabi-east-asia-b-primary-redirect.analysis.windows.net"


def response(data=None, status=200, headers=None):
    r = Mock(status_code=status, headers=headers or {})
    r.json.return_value = data
    return r


def lakehouse(ids=(), masks=(1, 0), *, inherited=False, kind="ServicePrincipal"):
    return {
        "objectId": L,
        "detail": [
            {
                "objectId": identifier,
                "userId": index + 21,
                "permissions": masks[0],
                "artifactPermissions": masks[1],
                "aadAppId": "application-id" if kind == "ServicePrincipal" else None,
                "userPrincipalName": "user@example.com" if kind == "User" else None,
                "accessSource": {"role": "Admin"} if inherited else None,
            }
            for index, identifier in enumerate(ids)
        ],
    }


def sql(ids=(), permissions=("Read",)):
    return {
        "objectId": S,
        "id": 700,
        "detail": [
            {
                "objectId": identifier,
                "userId": index + 21,
                "permissions": 1,
                "artifactPermissions": 3 if "ReadData" in permissions else 0,
            }
            for index, identifier in enumerate(ids)
        ],
    }


def discovery():
    return [
        response(
            {
                "id": L,
                "workspaceId": W,
                "properties": {"sqlEndpointProperties": {"id": S, "provisioningStatus": "Success"}},
            }
        ),
        response(
            {
                "artifacts": [
                    {
                        "workspace": {"objectId": W},
                        "typeName": "SqlAnalyticsEndpoint",
                        "id": 700,
                        "objectId": S,
                    }
                ]
            }
        ),
    ]


@pytest.fixture(autouse=True)
def no_wait(monkeypatch, request):
    if "integration" not in request.path.parts:
        monkeypatch.setattr("time.sleep", lambda _: None)


@pytest.fixture
def harness(tmp_path):
    credential = Mock()
    credential.get_token.return_value.token = "private-token-never-log"
    session = Mock()
    client = Lakeper(
        W,
        credential=credential,
        session=session,
        batch=BatchOptions(interval=0.1),
        retry=RetryOptions(read_retries=0, verification_attempts=1),
        endpoints=Endpoints(metadata=ROOT),
        journal=tmp_path / "audit.jsonl",
    )

    def stub(before, after=(), writes=0):
        session.request.side_effect = (
            discovery()
            + [response(x) for x in before]
            + [response() for _ in range(writes)]
            + [response(x) for x in after]
        )

    def sends():
        return [call for call in session.request.call_args_list if call.args[0] != "GET"]

    yield SimpleNamespace(
        client=client,
        lh=client.lakehouse(L),
        session=session,
        credential=credential,
        journal=client.journal,
        stub=stub,
        sends=sends,
    )
    client.close()
