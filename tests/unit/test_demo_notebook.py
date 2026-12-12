"""Execute the shipped notebook against mocked HTTP and credentials, never a tenant."""

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import unquote, urlsplit

import pytest
from conftest import ROOT, A, B, C, L, S, W, discovery, lakehouse, response, sql

from lakeper import Status

NOTEBOOK = Path(__file__).resolve().parents[2] / "examples" / "lakeper_demo.ipynb"
ENV_EXAMPLE = NOTEBOOK.parents[1] / "env.example"
UPN = "person+lab@example.com"
SECOND_UPN = "second@example.com"


@pytest.fixture
def notebook():
    return json.loads(NOTEBOOK.read_text(encoding="utf-8"))


@pytest.fixture
def demo(monkeypatch, tmp_path, notebook):
    for name in (
        "FABRIC_WORKSPACE_ID", "FABRIC_LAKEHOUSE_ID", "FABRIC_USER_UPN",
        "FABRIC_METADATA_ORIGIN", "FABRIC_ADDITIONAL_USER_UPNS",
        "FABRIC_APPLICATION_CLIENT_ID", "FABRIC_DIRECTORY_OBJECT_ID",
        "FABRIC_GROUP_OBJECT_ID", "AZURE_TENANT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FABRIC_WORKSPACE_ID", W)
    monkeypatch.setenv("FABRIC_LAKEHOUSE_ID", L)
    monkeypatch.setenv("FABRIC_USER_UPN", UPN)
    monkeypatch.chdir(tmp_path)
    credential = Mock()
    credential.get_token.return_value.token = "offline-token-do-not-persist"
    credential_factory = Mock(return_value=credential)
    monkeypatch.setattr("azure.identity.DefaultAzureCredential", credential_factory)
    calls = []
    controls = {"existing_assignments": False, "stale_readback": False}

    def request(session, method, url, **kwargs):
        calls.append((method, url, kwargs))
        if method != "GET":
            assert url == ROOT + "/metadata/access"
            artifacts = kwargs["json"]["artifacts"]
            if not controls["stale_readback"]:
                controls["existing_assignments"] = any(a["permissions"] for a in artifacts)
            return response()
        parsed = urlsplit(url)
        path = unquote(parsed.path)
        if parsed.hostname == "graph.microsoft.com":
            if path.startswith("/v1.0/users/"):
                upn = path.removeprefix("/v1.0/users/")
                assert upn in (UPN, SECOND_UPN)
                return response({
                    "id": A if upn == UPN else B,
                    "userPrincipalName": upn,
                    "displayName": "Demo user",
                })
            if path == "/v1.0/servicePrincipals":
                return response({"value": [{"id": C, "appId": S, "displayName": "Demo app"}]})
            if path.startswith("/v1.0/directoryObjects/"):
                return response({
                    "@odata.type": "#microsoft.graph.user",
                    "id": path.rsplit("/", 1)[-1],
                    "userPrincipalName": UPN,
                })
        if path == f"/v1.0/myorg/groups/{W}":
            return response(headers={"home-cluster-uri": ROOT})
        if path == f"/v1/workspaces/{W}/lakehouses/{L}":
            return discovery()[0]
        if path == f"/metadata/relations/downstream/Lakehouse/{L}":
            return discovery()[1]
        if path == f"/metadata/access/artifacts/{L}":
            return response(lakehouse(
                (A,) if controls["existing_assignments"] else (), (65, 0), kind="User",
            ))
        if path == f"/metadata/access/artifacts/{S}":
            return response(sql((A,) if controls["existing_assignments"] else ()))
        raise AssertionError(f"Unexpected offline notebook URL: {url}")

    monkeypatch.setattr("requests.sessions.Session.request", request)
    namespace = {"__name__": "__main__"}
    sources = {
        cell["id"]: "".join(cell["source"])
        for cell in notebook["cells"] if cell["cell_type"] == "code"
    }

    def run(cell_id):
        exec(compile(sources[cell_id], f"{NOTEBOOK.name}:{cell_id}", "exec"), namespace)

    def run_all():
        for cell_id in sources:
            if cell_id != "cleanup":
                run(cell_id)

    yield SimpleNamespace(
        namespace=namespace, run=run, run_all=run_all, calls=calls, controls=controls,
        credential=credential, credential_factory=credential_factory,
        audit=tmp_path / "lakeper-demo-audit.jsonl",
    )
    if "client" in namespace:
        namespace["client"].close()
    credential.close()


def test_notebook_is_clean_and_all_code_compiles(notebook):
    assert notebook["nbformat"] == 4
    assert notebook["nbformat_minor"] == 5
    identifiers = [cell["id"] for cell in notebook["cells"]]
    assert len(identifiers) == len(set(identifiers))
    for cell in notebook["cells"]:
        if cell["cell_type"] == "code":
            assert cell["execution_count"] is None
            assert cell["outputs"] == []
            compile("".join(cell["source"]), cell["id"], "exec")


def test_env_example_documents_all_notebook_environment_settings(notebook):
    settings = dict(
        line.split("=", 1)
        for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#")
    )
    referenced = set()
    for cell in notebook["cells"]:
        if cell["cell_type"] != "code":
            continue
        for node in ast.walk(ast.parse("".join(cell["source"]))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "os"
                and node.func.attr == "getenv"
            ):
                referenced.add(ast.literal_eval(node.args[0]))
    assert set(settings) == referenced
    required = {"FABRIC_WORKSPACE_ID", "FABRIC_LAKEHOUSE_ID", "FABRIC_USER_UPN"}
    assert all(settings[name] for name in required)
    assert all(value == "" for name, value in settings.items() if name not in required)


@pytest.mark.parametrize("optional_examples", [False, True])
def test_run_all_grants_inspects_and_revokes_without_extra_gates(
    demo, monkeypatch, optional_examples
):
    if optional_examples:
        monkeypatch.setenv("FABRIC_ADDITIONAL_USER_UPNS", SECOND_UPN)
        monkeypatch.setenv("FABRIC_APPLICATION_CLIENT_ID", S)
        monkeypatch.setenv("FABRIC_DIRECTORY_OBJECT_ID", B)
        monkeypatch.setenv("FABRIC_GROUP_OBJECT_ID", W)
        monkeypatch.setenv("FABRIC_METADATA_ORIGIN", ROOT)
    demo.run_all()
    ns = demo.namespace
    demo.credential_factory.assert_called_once_with(
        exclude_interactive_browser_credential=False,
    )
    assert ns["principal"].object_id == A
    assert ns["principal"].user_principal_name == UPN
    assert ns["recipients"] == [ns["principal"]]
    assert ns["client"].enable_graph is True
    assert ns["client"].resolve_endpoint().source == (
        "explicit" if optional_examples else "home_cluster_header"
    )
    assert ns["snapshot"].lakehouse.object_id == L
    assert ns["snapshot"].sql.object_id == S
    assert ns["snapshot"].lakehouse.for_principal(A)[0].permissions == ("Read", "Execute")
    assert ns["grant_result"].summary == {"verified": 1}
    assert ns["revoke_result"].summary == {"verified": 1}
    assert ns["grant_result"].applied is True
    assert ns["revoke_result"].applied is True
    writes = [(m, kwargs) for m, _, kwargs in demo.calls if m != "GET"]
    assert [m for m, _ in writes] == ["POST", "PUT"]
    assert {a["artifactObjectId"] for a in writes[1][1]["json"]["artifacts"]} == {L, S}
    assert all(a["permissions"] == 0 for a in writes[1][1]["json"]["artifacts"])
    assert demo.audit.exists()
    assert "offline-token" not in demo.audit.read_text()
    assert any("person%2Blab%40example.com" in url for _, url, _ in demo.calls)
    assert {p.object_id for p in ns["extra_recipients"]} == ({B, C} if optional_examples else set())
    demo.run("cleanup")
    demo.credential.close.assert_called()


def test_configuration_requires_real_lab_values_before_network(demo, monkeypatch):
    monkeypatch.delenv("FABRIC_WORKSPACE_ID")
    demo.run("imports")
    with pytest.raises(ValueError, match="Set WORKSPACE_ID"):
        demo.run("configuration")
    assert demo.calls == []


@pytest.mark.parametrize("kind", ["user", "service_principal"])
def test_known_object_id_principal_alternatives_do_not_query_graph(demo, kind):
    for cell_id in ("imports", "configuration", "create-client"):
        demo.run(cell_id)
    previous_calls = len(demo.calls)
    principal = getattr(demo.namespace["client"].principals, kind)(object_id=A)
    assert principal.object_id == A
    assert principal.kind.value == ("User" if kind == "user" else "ServicePrincipal")
    assert len(demo.calls) == previous_calls


def test_uncertain_grant_stops_run_all_before_revoke(demo):
    demo.controls["stale_readback"] = True
    with pytest.raises(RuntimeError, match="Inspect and reconcile"):
        demo.run_all()
    assert demo.namespace["grant_result"].results[A].state == Status.PENDING_VERIFICATION
    assert "revoke_result" not in demo.namespace
    assert [m for m, _, _ in demo.calls if m != "GET"] == ["POST"]
