from unittest.mock import Mock

import pytest
import requests
from conftest import ROOT, L, S, W, discovery, lakehouse, response, sql

from lakeper import (
    BatchOptions,
    ConfigurationError,
    Endpoints,
    ExperimentalOptions,
    HTTPError,
    Lakeper,
    ProtocolError,
    RetryOptions,
    TransportError,
)
from lakeper._internal.transport import FABRIC_SCOPE, Transport, retry_delay


def transport(*, retries=2):
    credential = Mock()
    credential.get_token.return_value.token = "secret"
    session = Mock()
    return Transport(
        credential, session,
        retry=RetryOptions(read_retries=retries, backoff=0),
        timeout=10, interval=0.1,
    )


@pytest.mark.parametrize("options,enabled", [({}, True), ({"enable_graph": False}, False)])
def test_graph_constructor_default_and_explicit_opt_out(options, enabled):
    credential, session = Mock(), Mock()
    with Lakeper(W, credential=credential, session=session, **options) as client:
        assert client.enable_graph is enabled
        credential.get_token.assert_not_called()
        session.request.assert_not_called()


def test_default_credential_uses_standard_chain_and_is_owned(monkeypatch):
    credential = Mock()
    factory = Mock(return_value=credential)
    monkeypatch.setattr("lakeper.client.DefaultAzureCredential", factory)
    client = Lakeper(W, session=Mock())

    factory.assert_called_once_with()
    credential.get_token.assert_not_called()
    client.close()
    credential.close.assert_called_once_with()


@pytest.mark.parametrize("authorized", [False, True])
def test_removed_authorized_lab_constructor_keyword_is_rejected(authorized):
    with pytest.raises(TypeError, match="authorized_lab"):
        Lakeper(W, authorized_lab=authorized)


def test_get_retries_429_but_post_never_retries():
    adapter = transport()
    adapter.session.request.side_effect = [
        response(status=429, headers={"Retry-After": "0"}), response({"ok": True}),
    ]
    assert adapter.get_json(
        "https://api.fabric.microsoft.com/v1/test", FABRIC_SCOPE
    ) == {"ok": True}
    assert adapter.session.request.call_count == 2
    adapter.session.request.reset_mock()
    adapter.session.request.side_effect = [response(status=429, headers={"Retry-After": "0"})]
    with pytest.raises(HTTPError) as info:
        adapter.request("POST", ROOT + "/metadata/access", FABRIC_SCOPE, json={})
    assert info.value.status_code == 429
    assert adapter.session.request.call_count == 1


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE"])
@pytest.mark.parametrize("failure", [requests.Timeout(), requests.ConnectionError()])
def test_uncertain_writes_are_never_retried(method, failure):
    adapter = transport()
    adapter.session.request.side_effect = failure
    with pytest.raises(TransportError):
        adapter.request(method, ROOT + "/metadata/access", FABRIC_SCOPE, json={})
    assert adapter.session.request.call_count == 1


@pytest.mark.parametrize("failure", [response(status=503), requests.Timeout()])
def test_reads_retry_transient_failures(failure):
    adapter = transport(retries=1)
    adapter.session.request.side_effect = [failure, response({"ok": True})]
    assert adapter.get_json(
        "https://api.fabric.microsoft.com/v1/test", FABRIC_SCOPE
    ) == {"ok": True}
    assert adapter.session.request.call_count == 2


def test_retry_after_beyond_max_wait_does_not_retry_early():
    adapter = transport()
    adapter.session.request.return_value = response(status=429, headers={"Retry-After": "3600"})
    with pytest.raises(HTTPError) as info:
        adapter.get_json("https://api.fabric.microsoft.com/v1/test", FABRIC_SCOPE)
    assert info.value.retry_after == 3600
    assert adapter.session.request.call_count == 1


def test_retry_after_parses_seconds_http_dates_and_invalid_values():
    assert retry_delay("3") == 3
    assert retry_delay("Wed, 21 Oct 2015 07:28:00 GMT") == 0
    assert retry_delay("-1") is None
    assert retry_delay("infinity") is None
    assert retry_delay("not-a-date") is None


def test_no_redirects_or_secret_exception_text():
    adapter = transport()
    adapter.session.request.return_value = response(status=307)
    with pytest.raises(HTTPError) as info:
        adapter.request("PUT", ROOT + "/metadata/access", FABRIC_SCOPE)
    assert "secret" not in str(info.value)
    assert adapter.session.request.call_args.kwargs["allow_redirects"] is False


def test_credential_failures_are_redacted():
    adapter = transport()
    adapter.credential.get_token.side_effect = RuntimeError("secret")
    with pytest.raises(TransportError) as info:
        adapter.request("GET", ROOT, FABRIC_SCOPE)
    assert "secret" not in str(info.value)
    adapter.session.request.assert_not_called()


@pytest.mark.parametrize("url", [
    "http://cluster.analysis.windows.net",
    "https://cluster.analysis.windows.net.evil.invalid",
    "https://cluster.analysis.windows.net@evil.invalid",
    "https://cluster.analysis.windows.net/path",
    "https://cluster.analysis.windows.net?token=x",
    "https://cluster.analysis.windows.net:444",
])
def test_token_destinations_are_restricted(url):
    with pytest.raises(ConfigurationError):
        Endpoints(metadata=url)


@pytest.mark.parametrize("options", [
    lambda: BatchOptions(grant_size=0),
    lambda: BatchOptions(put_size=True),
    lambda: BatchOptions(grant_size=101),
    lambda: BatchOptions(interval=0),
    lambda: BatchOptions(interval=float("nan")),
    lambda: RetryOptions(read_retries=-1),
    lambda: RetryOptions(verification_attempts=0),
    lambda: ExperimentalOptions(allow_users="yes"),
    lambda: Lakeper(W, enable_graph="yes"),
    lambda: Lakeper(W, batch=BatchOptions(grant_size=20)),
])
def test_invalid_config_is_rejected_without_network(options):
    with pytest.raises(ConfigurationError):
        options()


def test_discovery_matches_sql_uuid_workspace_and_type(harness):
    docs = discovery()
    docs[1].json.return_value["artifacts"][0]["workspace"]["objectId"] = L
    harness.session.request.side_effect = docs
    with pytest.raises(ProtocolError, match="uniquely"):
        harness.lh.inspect(str(__import__("uuid").UUID(int=10)))


def test_supplied_sql_internal_id_skips_relation_lookup(harness):
    from conftest import A

    harness.session.request.side_effect = [
        discovery()[0], response(lakehouse()), response(sql()),
    ]
    snapshot = harness.client.lakehouse(L, sql_internal_id=700).inspect(A)
    assert snapshot.sql.object_id == S
    assert snapshot.sql.internal_id == 700
    assert harness.session.request.call_count == 3


def test_cluster_discovery_accepts_only_microsoft_origin(harness):
    from conftest import A

    harness.client._discovery._metadata_origin = None
    docs = discovery()
    harness.session.request.side_effect = [
        docs[0], response(headers={"home-cluster-uri": ROOT}),
        docs[1], response(lakehouse()), response(sql()),
    ]
    assert harness.lh.inspect(A).sql.internal_id == 700
    urls = [call.args[1] for call in harness.session.request.call_args_list]
    assert urls[1].startswith("https://api.powerbi.com/v1.0/myorg/groups/")


def test_malicious_cluster_header_never_receives_token(harness):
    from conftest import A

    harness.client._discovery._metadata_origin = None
    harness.session.request.side_effect = [
        discovery()[0], response(headers={"home-cluster-uri": "https://evil.invalid"}),
    ]
    with pytest.raises(ConfigurationError):
        harness.lh.inspect(A)
    assert harness.session.request.call_count == 2


def test_owned_requests_session_disables_netrc_and_adapter_retries():
    with Lakeper(W, credential=Mock()) as client:
        session = client._session
        assert session.trust_env is False
        assert session.get_adapter(ROOT).max_retries.total == 0
