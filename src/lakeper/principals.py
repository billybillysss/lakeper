"""Principal references from known object IDs or optional Microsoft Graph lookups."""

from urllib.parse import quote, urlencode

from ._internal.transport import GRAPH_SCOPE
from .exceptions import ConfigurationError, HTTPError, PrincipalNotFound, ProtocolError
from .models import Principal, PrincipalKind
from .models import object_id as validate_object_id

_KINDS = {
    "#microsoft.graph.servicePrincipal": PrincipalKind.SERVICE_PRINCIPAL,
    "#microsoft.graph.user": PrincipalKind.USER,
    "#microsoft.graph.group": PrincipalKind.GROUP,
}


class PrincipalDirectory:
    def __init__(self, client):
        self._client = client
        self._cache: dict[str, Principal] = {}

    def _get(self, path: str) -> dict:
        self._client._ensure_open()
        if not self._client.enable_graph:
            raise ConfigurationError(
                "Directory lookups require enable_graph=True and appropriate Graph permissions. "
                "Use client.principals.service_principal(object_id=...) "
                "for Graph-free operations."
            )
        try:
            return self._client._transport.get_json(
                self._client.endpoints.graph + "/v1.0/" + path, GRAPH_SCOPE
            )
        except HTTPError as exc:
            if exc.status_code == 404:
                raise PrincipalNotFound("Directory object not found") from None
            raise

    def _principal(self, data: dict, kind: PrincipalKind | None = None) -> Principal:
        if not isinstance(data, dict):
            raise ProtocolError("Expected a Graph directory object")
        if kind is None:
            kind = _KINDS.get(data.get("@odata.type"))
        if kind is None or not isinstance(data.get("id"), str):
            raise ProtocolError("Unsupported or incomplete Graph directory object")
        try:
            principal = Principal(
                object_id=data["id"],
                kind=kind,
                display_name=data.get("displayName"),
                client_id=data.get("appId"),
                user_principal_name=data.get("userPrincipalName"),
            )
        except ValueError:
            raise ProtocolError("Invalid directory object identifiers") from None
        return principal

    def get(self, object_id: str) -> Principal:
        """Get an Entra directory object, not a Fabric internal userId."""
        identifier = validate_object_id(object_id)
        self._client._ensure_open()
        if identifier in self._cache:
            return self._cache[identifier]
        principal = self._principal(self._get(f"directoryObjects/{identifier}"))
        if principal.object_id != identifier:
            raise ProtocolError("Graph returned a different object ID")
        self._cache[principal.object_id] = principal
        return principal

    def service_principal(
        self, *, object_id: str | None = None, client_id: str | None = None,
    ) -> Principal:
        """Use a known object ID, or resolve an application/client ID through Graph."""
        self._client._ensure_open()
        if (object_id is None) == (client_id is None):
            raise ConfigurationError("Provide exactly one of object_id or client_id")
        if object_id is not None:
            return Principal.service_principal(object_id)
        identifier = validate_object_id(client_id)
        query = urlencode(
            {
                "$filter": f"appId eq '{identifier}'",
                "$select": "id,appId,displayName",
                "$top": "2",
            }
        )
        data = self._get("servicePrincipals?" + query)
        rows = data.get("value")
        if not isinstance(rows, list):
            raise ProtocolError("Expected a Graph service principal collection")
        if not rows:
            raise PrincipalNotFound("No service principal has that client ID in this tenant")
        if len(rows) != 1 or data.get("@odata.nextLink"):
            raise ProtocolError("Client ID lookup is ambiguous")
        principal = self._principal(rows[0], PrincipalKind.SERVICE_PRINCIPAL)
        if principal.client_id != identifier:
            raise ProtocolError("Graph returned a different application/client ID")
        self._cache[principal.object_id] = principal
        return principal

    def user(
        self, *, object_id: str | None = None, upn: str | None = None,
        user_principal_name: str | None = None,
    ) -> Principal:
        """Use a known object ID, or resolve an exact UPN through Graph.

        user_principal_name is a backwards-compatible alias for upn.
        Display-name searching is intentionally not supported.
        """
        self._client._ensure_open()
        if sum(value is not None for value in (object_id, upn, user_principal_name)) != 1:
            raise ConfigurationError(
                "Provide exactly one of object_id, upn, or user_principal_name"
            )
        if object_id is not None:
            return Principal.user(object_id)
        name = upn if upn is not None else user_principal_name
        if not isinstance(name, str) or "@" not in name:
            raise ConfigurationError("Provide a user principal name, e.g. person@example.com")
        data = self._get("users/" + quote(name, safe=""))
        principal = self._principal(data, PrincipalKind.USER)
        if (
            not isinstance(principal.user_principal_name, str)
            or principal.user_principal_name.casefold() != name.casefold()
        ):
            raise ProtocolError("Graph returned a different user principal name")
        self._cache[principal.object_id] = principal
        return principal

    def group(self, *, object_id: str) -> Principal:
        """Use a known group object ID without directory/network access."""
        self._client._ensure_open()
        return Principal.group(object_id)

    def clear_cache(self) -> None:
        self._cache.clear()
