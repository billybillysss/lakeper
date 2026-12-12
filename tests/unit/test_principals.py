import pytest
from conftest import A, B, lakehouse, response, sql

from lakeper import (
    ConfigurationError,
    Principal,
    PrincipalKind,
    PrincipalNotFound,
    ProtocolError,
    ValidationError,
)
from lakeper._internal.transport import GRAPH_SCOPE


def test_known_object_id_requires_no_graph_or_network(harness):
    principal = Principal.service_principal(A.upper())
    assert principal.object_id == A
    assert principal.kind == PrincipalKind.SERVICE_PRINCIPAL
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("method,kind", [
    ("service_principal", PrincipalKind.SERVICE_PRINCIPAL),
    ("user", PrincipalKind.USER),
    ("group", PrincipalKind.GROUP),
])
def test_client_constructs_known_principals_without_graph_or_authentication(harness, method, kind):
    principal = getattr(harness.client.principals, method)(object_id=A.upper())
    assert principal == Principal(A, kind)
    assert principal.to_dict()["object_id"] == A
    harness.session.request.assert_not_called()
    harness.credential.get_token.assert_not_called()


@pytest.mark.parametrize("method", ["service_principal", "user", "group"])
@pytest.mark.parametrize("identifier", ["", "not-a-uuid", "00000000-0000-0000-0000-000000000000"])
def test_client_known_principal_validates_object_id(harness, method, identifier):
    with pytest.raises(ValidationError):
        getattr(harness.client.principals, method)(object_id=identifier)
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("method,kwargs", [
    ("service_principal", {}),
    ("service_principal", {"object_id": A, "client_id": B}),
    ("user", {}),
    ("user", {"object_id": A, "upn": "person@example.com"}),
    ("user", {"object_id": A, "user_principal_name": "person@example.com"}),
    ("user", {"upn": "person@example.com", "user_principal_name": "person@example.com"}),
    ("user", {"object_id": A, "upn": "person@example.com", "user_principal_name": "other@x.com"}),
])
def test_principal_selectors_require_exactly_one_identifier(harness, method, kwargs):
    with pytest.raises(ConfigurationError, match="exactly one"):
        getattr(harness.client.principals, method)(**kwargs)
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("method,kwargs", [
    ("service_principal", {"object_id": A}),
    ("service_principal", {"client_id": B}),
    ("user", {"object_id": A}),
    ("user", {"upn": "person@example.com"}),
    ("user", {"user_principal_name": "person@example.com"}),
    ("group", {"object_id": A}),
])
def test_principal_methods_reject_closed_client(harness, method, kwargs):
    harness.client.close()
    with pytest.raises(ConfigurationError, match="closed"):
        getattr(harness.client.principals, method)(**kwargs)
    harness.session.request.assert_not_called()


def test_graph_can_be_explicitly_disabled(harness):
    harness.client.enable_graph = False
    with pytest.raises(ConfigurationError, match="enable_graph"):
        harness.client.principals.get(A)
    with pytest.raises(ConfigurationError):
        harness.client.principals.service_principal(client_id=B)
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("keyword", ["upn", "user_principal_name"])
def test_user_resolution_respects_disabled_graph(harness, keyword):
    harness.client.enable_graph = False
    with pytest.raises(ConfigurationError, match="enable_graph"):
        harness.client.principals.user(**{keyword: "person@example.com"})
    harness.session.request.assert_not_called()


def test_directory_get_returns_typed_principal_and_caches(harness):
    assert harness.client.enable_graph is True
    harness.session.request.return_value = response(
        {
            "@odata.type": "#microsoft.graph.servicePrincipal",
            "id": A, "appId": B, "displayName": "Batch application",
        }
    )
    principal = harness.client.principals.get(A)
    assert principal.object_id == A
    assert principal.client_id == B
    assert principal.display_name == "Batch application"
    assert harness.client.principals.get(A) == principal
    assert harness.session.request.call_count == 1
    harness.credential.get_token.assert_called_with(GRAPH_SCOPE)
    harness.client.clear_cache()
    harness.client.principals.get(A)
    assert harness.session.request.call_count == 2


def test_client_id_resolves_to_enterprise_application_object_id(harness):
    harness.client.enable_graph = True
    harness.session.request.return_value = response(
        {"value": [{"id": A, "appId": B, "displayName": "Application"}]}
    )
    principal = harness.client.principals.service_principal(client_id=B)
    assert principal.object_id == A
    assert principal.client_id == B
    assert principal.kind == PrincipalKind.SERVICE_PRINCIPAL
    assert "servicePrincipals?" in harness.session.request.call_args.args[1]


def test_client_id_must_be_guid_no_filter_injection(harness):
    harness.client.enable_graph = True
    with pytest.raises(ValidationError):
        harness.client.principals.service_principal(client_id="x' or true")
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("data", [
    {"value": [{"id": A, "appId": B}, {"id": B, "appId": B}]},
    {"value": [{"id": A, "appId": B}], "@odata.nextLink": "https://untrusted.invalid/"},
    {"value": [{"id": A, "appId": A}]},
    {"value": "not-a-list"},
])
def test_ambiguous_or_wrong_client_id_is_rejected(harness, data):
    harness.client.enable_graph = True
    harness.session.request.return_value = response(data)
    with pytest.raises(ProtocolError):
        harness.client.principals.service_principal(client_id=B)
    assert harness.session.request.call_count == 1


@pytest.mark.parametrize("status,data", [(404, {}), (200, {"value": []})])
def test_missing_service_principal_is_typed(harness, status, data):
    harness.client.enable_graph = True
    harness.session.request.return_value = response(data, status=status)
    with pytest.raises(PrincipalNotFound):
        harness.client.principals.service_principal(client_id=B)


@pytest.mark.parametrize("keyword", ["upn", "user_principal_name"])
def test_user_lookup_url_encodes_upn_and_returns_fields(harness, keyword):
    harness.client.enable_graph = True
    upn = "person+lab@example.com"
    harness.session.request.return_value = response(
        {"id": A, "displayName": "Person", "userPrincipalName": upn}
    )
    principal = harness.client.principals.user(**{keyword: upn})
    assert principal.kind == PrincipalKind.USER
    assert principal.user_principal_name == upn
    assert "person%2Blab%40example.com" in harness.session.request.call_args.args[1]
    harness.credential.get_token.assert_called_with(GRAPH_SCOPE)


@pytest.mark.parametrize("keyword", ["upn", "user_principal_name"])
@pytest.mark.parametrize("upn", ["", "Display Name", 123, False])
def test_invalid_upn_is_rejected_before_network(harness, keyword, upn):
    with pytest.raises(ConfigurationError, match="user principal name"):
        harness.client.principals.user(**{keyword: upn})
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("returned", [None, "another@example.com"])
def test_user_lookup_rejects_missing_or_wrong_upn(harness, returned):
    harness.client.enable_graph = True
    harness.session.request.return_value = response({"id": A, "userPrincipalName": returned})
    with pytest.raises(ProtocolError, match="different user principal name"):
        harness.client.principals.user(upn="person@example.com")


def test_user_lookup_accepts_case_insensitive_upn(harness):
    harness.client.enable_graph = True
    harness.session.request.return_value = response(
        {"id": A, "userPrincipalName": "Person@Example.com"}
    )
    assert harness.client.principals.user(upn="person@example.com").object_id == A


def test_local_construction_does_not_populate_directory_cache(harness):
    harness.client.principals.group(object_id=A)
    harness.client.enable_graph = True
    harness.session.request.return_value = response(
        {"@odata.type": "#microsoft.graph.servicePrincipal", "id": A, "displayName": "App"}
    )
    principal = harness.client.principals.get(A)
    assert principal.kind == PrincipalKind.SERVICE_PRINCIPAL
    assert principal.display_name == "App"
    assert harness.session.request.call_count == 1


@pytest.mark.parametrize("source", ["object_id", "client_id"])
@pytest.mark.parametrize("operation", ["inspect", "grant", "revoke"])
def test_client_principal_can_be_passed_to_lakehouse(harness, source, operation):
    if source == "client_id":
        harness.client.enable_graph = True
        harness.session.request.return_value = response({"value": [{"id": A, "appId": B}]})
        principal = harness.client.principals.service_principal(client_id=B)
    else:
        principal = harness.client.principals.service_principal(object_id=A)
    harness.stub(
        [lakehouse([A]), sql([A])],
        [lakehouse(), sql()] if operation == "revoke" else (),
        writes=1 if operation == "revoke" else 0,
    )
    result = getattr(harness.lh, operation)(principal)
    snapshot = result if operation == "inspect" else result.before
    assert snapshot.lakehouse.for_principal(principal.object_id)
    assert snapshot.sql.for_principal(principal.object_id)
    assert len(harness.sends()) == (1 if operation == "revoke" else 0)


@pytest.mark.parametrize("operation", ["grant", "revoke"])
def test_local_group_reference_does_not_enable_group_writes(harness, operation):
    principal = harness.client.principals.group(object_id=A)
    with pytest.raises(ConfigurationError, match="Group"):
        getattr(harness.lh, operation)(principal)
    harness.session.request.assert_not_called()


def test_group_directory_lookup_does_not_enable_group_writes(harness):
    harness.client.enable_graph = True
    harness.session.request.return_value = response(
        {"@odata.type": "#microsoft.graph.group", "id": A, "displayName": "Group"}
    )
    principal = harness.client.principals.get(A)
    assert principal.kind == PrincipalKind.GROUP
    harness.session.request.reset_mock()
    with pytest.raises(ConfigurationError, match="Group"):
        harness.lh.grant(principal)
    harness.session.request.assert_not_called()


@pytest.mark.parametrize("data", [
    {"@odata.type": "#microsoft.graph.application", "id": A},
    {"@odata.type": "#microsoft.graph.servicePrincipal", "id": B},
    {"id": A},
])
def test_unknown_types_and_wrong_ids_fail_closed(harness, data):
    harness.client.enable_graph = True
    harness.session.request.return_value = response(data)
    with pytest.raises(ProtocolError):
        harness.client.principals.get(A)
