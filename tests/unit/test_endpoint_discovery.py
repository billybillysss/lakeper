from unittest.mock import Mock

import pytest
import requests
from conftest import ROOT, A, L, W, discovery, lakehouse, response, sql

from lakeper import (
    ConfigurationError,
    EndpointDiscoveryError,
    Endpoints,
    Lakeper,
    ResolvedEndpoint,
    RetryOptions,
)
from lakeper._internal.transport import POWERBI_SCOPE


def client(**kwargs):
    credential = Mock()
    credential.get_token.return_value.token = "private-token"
    return Lakeper(
        W, credential=credential, session=Mock(), journal=None,
        retry=RetryOptions(read_retries=0), **kwargs,
    )


def test_base_url_override_is_lazy_and_never_discovers():
    with client(base_url=ROOT + "/") as api:
        api._session.request.assert_not_called()
        endpoint = api.resolve_endpoint()
        assert isinstance(endpoint, ResolvedEndpoint)
        assert endpoint.to_dict() == {"base_url": ROOT, "source": "explicit"}
        api.clear_cache()
        assert api.resolve_endpoint() == endpoint
        api._session.request.assert_not_called()
        api._credential.get_token.assert_not_called()


def test_existing_metadata_override_and_matching_alias_remain_supported():
    with client(endpoints=Endpoints(metadata=ROOT), base_url=ROOT + "/") as api:
        assert api.resolve_endpoint().base_url == ROOT
        api._session.request.assert_not_called()


def test_conflicting_overrides_fail_before_network():
    with pytest.raises(ConfigurationError, match="conflicts"):
        client(
            endpoints=Endpoints(metadata=ROOT),
            base_url="https://other.analysis.windows.net",
        )


@pytest.mark.parametrize("url", [
    "http://cluster.analysis.windows.net",
    "https://cluster.analysis.windows.net.evil.invalid",
    "https://cluster.analysis.windows.net@evil.invalid",
    "https://@cluster.analysis.windows.net",
    "https://cluster.analysis.windows.net/metadata/access",
    "https://cluster.analysis.windows.net?token=secret",
    "https://cluster.analysis.windows.net#fragment",
    "https://cluster.analysis.windows.net:444",
    "https://cluster.analysis.windows.net:invalid",
    "https://[broken",
    "\nhttps://cluster.analysis.windows.net",
    "https://cluster.analysis.windows.net/\n",
    "",
    42,
])
def test_invalid_base_url_fails_before_token_acquisition(url):
    credential, session = Mock(), Mock()
    with pytest.raises(ConfigurationError):
        Lakeper(W, base_url=url, credential=credential, session=session)
    credential.get_token.assert_not_called()
    session.request.assert_not_called()


def test_header_resolution_uses_powerbi_scope_and_is_cached():
    with client() as api:
        reply = response(headers={"home-cluster-uri": ROOT + "/"})
        api._session.request.return_value = reply
        endpoint = api.resolve_endpoint()
        assert endpoint.base_url == ROOT
        assert endpoint.source == "home_cluster_header"
        assert api.resolve_endpoint() is endpoint
        api._session.request.assert_called_once()
        call = api._session.request.call_args
        assert call.args == ("GET", f"https://api.powerbi.com/v1.0/myorg/groups/{W}")
        assert call.kwargs["allow_redirects"] is False
        api._credential.get_token.assert_called_once_with(POWERBI_SCOPE)
        reply.close.assert_called_once()


@pytest.mark.parametrize("workspace_response", [
    response(), response(status=404), response(status=405),
])
def test_missing_header_or_unavailable_workspace_uses_cluster_backend_url(workspace_response):
    with client() as api:
        backend = response({"backendUrl": ROOT + "/"})
        api._session.request.side_effect = [workspace_response, backend]
        endpoint = api.resolve_endpoint()
        assert endpoint.base_url == ROOT
        assert endpoint.source == "cluster_discovery"
        assert api.resolve_endpoint() is endpoint
        assert api._session.request.call_count == 2
        call = api._session.request.call_args
        assert call.args == ("GET", "https://api.powerbi.com/metadata/cluster")
        assert call.kwargs["allow_redirects"] is False
        assert all(c.args == (POWERBI_SCOPE,) for c in api._credential.get_token.call_args_list)
        backend.close.assert_called_once()


@pytest.mark.parametrize("data", [
    {}, {"backendUrl": None}, {"backendUrl": 1}, {"backendUrl": ""},
    {"backendUrl": "https://evil.invalid"},
    {"backendUrl": ROOT + "/metadata/access"},
    {"backendUrl": ROOT + ":bad"},
    [], None,
])
def test_invalid_cluster_payload_never_receives_credentials(data):
    with client() as api:
        api._session.request.side_effect = [response(), response(data)]
        with pytest.raises(EndpointDiscoveryError, match="base_url"):
            api.resolve_endpoint()
        assert api._session.request.call_count == 2
        assert all(
            c.args[1].startswith("https://api.powerbi.com/")
            for c in api._session.request.call_args_list
        )


def test_invalid_header_fails_closed_without_fallback():
    with client() as api:
        api._session.request.return_value = response(
            headers={"home-cluster-uri": "https://evil.invalid?secret"},
        )
        with pytest.raises(EndpointDiscoveryError) as error:
            api.resolve_endpoint()
        assert "secret" not in str(error.value)
        api._session.request.assert_called_once()


@pytest.mark.parametrize("status", [301, 307, 401, 403, 429, 503])
def test_workspace_errors_never_follow_redirects_or_silently_fallback(status):
    with client() as api:
        api._session.request.return_value = response(
            status=status, headers={"Location": "https://evil.invalid"},
        )
        with pytest.raises(EndpointDiscoveryError, match="base_url"):
            api.resolve_endpoint()
        api._session.request.assert_called_once()
        assert api._session.request.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("failure", ["network", "credential", "json", "redirect"])
def test_discovery_failures_are_sanitized_and_not_cached(failure):
    with client() as api:
        bad = response()
        if failure == "network":
            api._session.request.side_effect = requests.Timeout("secret")
        elif failure == "credential":
            api._credential.get_token.side_effect = RuntimeError("secret")
        elif failure == "json":
            bad.json.side_effect = ValueError("secret")
            api._session.request.side_effect = [response(), bad]
        else:
            api._session.request.side_effect = [response(), response(status=307)]
        with pytest.raises(EndpointDiscoveryError) as error:
            api.resolve_endpoint()
        assert "secret" not in str(error.value)
        api._credential.get_token.side_effect = None
        api._session.request.side_effect = None
        api._session.request.return_value = response(headers={"home-cluster-uri": ROOT})
        assert api.resolve_endpoint().base_url == ROOT


def test_clear_cache_rediscovers_and_clients_do_not_share_cache():
    with client() as first, client() as second:
        first._session.request.return_value = response(headers={"home-cluster-uri": ROOT})
        other = "https://other.analysis.windows.net"
        second._session.request.return_value = response(headers={"home-cluster-uri": other})
        assert first.resolve_endpoint().base_url == ROOT
        assert second.resolve_endpoint().base_url == other
        first.clear_cache()
        first._session.request.return_value = response(headers={"home-cluster-uri": other})
        assert first.resolve_endpoint().base_url == other
        assert first._session.request.call_count == 2
        assert second._session.request.call_count == 1


def test_normal_inspection_uses_resolved_backend_and_reuses_cache():
    with client() as api:
        docs = discovery()
        api._session.request.side_effect = [
            docs[0], response(), response({"backendUrl": ROOT}), docs[1],
            response(lakehouse()), response(sql()),
        ]
        assert api.lakehouse(L).inspect(A).sql.internal_id == 700
        assert api.resolve_endpoint().base_url == ROOT
        urls = [c.args[1] for c in api._session.request.call_args_list]
        assert urls[3].startswith(ROOT + "/metadata/relations/")
        assert all(c.args[0] == "GET" for c in api._session.request.call_args_list)
        assert api._session.request.call_count == 6


def test_closed_client_does_not_resolve_even_with_override():
    api = client(base_url=ROOT)
    api.close()
    with pytest.raises(ConfigurationError, match="closed"):
        api.resolve_endpoint()
    api._session.request.assert_not_called()


@pytest.mark.parametrize("retry", [False, True])
def test_sql_internal_id_is_discovered_with_relations_header_and_cached(retry):
    with client() as api:
        api.retry = RetryOptions(read_retries=1 if retry else 0)
        api._transport.retry = api.retry
        docs = discovery()
        api._session.request.side_effect = [
            docs[0], response(headers={"home-cluster-uri": ROOT}),
            *([response(status=503)] if retry else []),
            docs[1], response(lakehouse()), response(sql()),
            response(lakehouse()), response(sql()),
        ]
        item = api.lakehouse(L)
        assert item.inspect(A).sql.internal_id == 700
        assert item.inspect(A).sql.internal_id == 700

        relations_calls = []
        for call in api._session.request.call_args_list:
            assert call.args[0] == "GET"
            headers = call.kwargs["headers"]
            assert headers["Authorization"] == "Bearer private-token"
            if "/metadata/relations/downstream/" in call.args[1]:
                relations_calls.append(call)
                assert headers["x-consuming-feature"] == "RelationsPlatformFE"
                assert headers["x-powerbi-hostenv"] == "Power BI Web App"
            else:
                assert "x-consuming-feature" not in headers
        assert len(relations_calls) == (2 if retry else 1)
