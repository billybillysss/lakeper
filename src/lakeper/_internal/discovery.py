"""Public Lakehouse discovery and isolated, undocumented metadata routing."""

from dataclasses import dataclass

from ..config import validate_base_url
from ..exceptions import (
    ConfigurationError,
    EndpointDiscoveryError,
    HTTPError,
    ProtocolError,
    TransportError,
    ValidationError,
)
from ..models import ResolvedEndpoint, object_id
from .transport import FABRIC_SCOPE, POWERBI_SCOPE


@dataclass(frozen=True)
class Artifacts:
    lakehouse_id: str
    sql_id: str
    metadata_origin: str
    lakehouse_internal_id: int | None = None
    sql_internal_id: int | None = None


class Discovery:
    def __init__(self, client):
        self.client = client
        self._cache: dict[str, tuple[str, int]] = {}
        self._metadata_origin: str | None = client.endpoints.metadata
        self._endpoint: ResolvedEndpoint | None = None

    def _origin(self) -> str:
        return self.resolve_endpoint().base_url

    def resolve_endpoint(self) -> ResolvedEndpoint:
        if self._endpoint is not None:
            return self._endpoint
        if self._metadata_origin is not None:
            self._endpoint = ResolvedEndpoint(self._metadata_origin, "explicit")
            return self._endpoint
        try:
            origin = self._home_cluster()
            source = "home_cluster_header"
            if not origin:
                data = self.client._transport.get_json(
                    f"{self.client.endpoints.powerbi}/metadata/cluster", POWERBI_SCOPE,
                )
                origin = data.get("backendUrl")
                source = "cluster_discovery"
            origin = validate_base_url(origin, ("analysis.windows.net",))
        except (ConfigurationError, HTTPError, ProtocolError, TransportError):
            raise EndpointDiscoveryError(
                "Automatic metadata endpoint discovery failed. Supply "
                "Lakeper(workspace_id, base_url='https://<backend-host>.analysis.windows.net') "
                "using the HTTPS origin observed in your authorized Fabric browser session, "
                "not a full /metadata/access URL. Discovery requires a Power BI API token."
            ) from None
        self._metadata_origin = origin
        self._endpoint = ResolvedEndpoint(origin, source)
        return self._endpoint

    def _home_cluster(self) -> str | None:
        try:
            response = self.client._transport.request(
                "GET",
                f"{self.client.endpoints.powerbi}/v1.0/myorg/groups/{self.client.workspace_id}",
                POWERBI_SCOPE,
            )
        except HTTPError as exc:
            # Some tenants do not expose this workspace route. Do not hide auth errors,
            # follow redirects, or turn throttling/transient failures into extra requests.
            if exc.status_code in (404, 405):
                return None
            raise
        try:
            return response.headers.get("home-cluster-uri")
        finally:
            response.close()

    def discover(
        self,
        lakehouse_id: str,
        *,
        lakehouse_internal_id: int | None,
        sql_internal_id: int | None,
    ) -> Artifacts:
        if lakehouse_id not in self._cache:
            workspace = self.client.workspace_id
            data = self.client._transport.get_json(
                f"{self.client.endpoints.fabric}/v1/workspaces/{workspace}/lakehouses/{lakehouse_id}",
                FABRIC_SCOPE,
            )
            try:
                if object_id(data["id"]) != lakehouse_id:
                    raise ProtocolError("Lakehouse discovery returned a different item")
                if object_id(data["workspaceId"]) != workspace:
                    raise ProtocolError("Lakehouse discovery returned a different workspace")
                properties = data["properties"]["sqlEndpointProperties"]
                sql_id = object_id(properties["id"])
                if properties.get("provisioningStatus") != "Success":
                    raise ProtocolError("Associated SQL endpoint is not ready")
                if sql_id == lakehouse_id:
                    raise ProtocolError("Lakehouse and SQL endpoint IDs must differ")
            except (KeyError, TypeError, ValidationError):
                raise ProtocolError(
                    "Incomplete Lakehouse/SQL endpoint discovery response"
                ) from None
            origin = self._origin()
            if sql_internal_id is None:
                relations = self.client._transport.get_json(
                    f"{origin}/metadata/relations/downstream/Lakehouse/"
                    f"{lakehouse_id}?apiVersion=4",
                    POWERBI_SCOPE,
                    # Required by the relations API, as sent by the Fabric browser.
                    headers={"x-consuming-feature": "RelationsPlatformFE"},
                )
                if relations.get("continuationToken") or relations.get("continuationUri"):
                    raise ProtocolError("Incomplete downstream artifact discovery")
                rows = relations.get("artifacts")
                if not isinstance(rows, list):
                    raise ProtocolError("Expected downstream artifact collection")
                matches = [
                    row for row in rows
                    if isinstance(row, dict)
                    and row.get("typeName") == "SqlAnalyticsEndpoint"
                    and str(row.get("objectId")).lower() == sql_id
                    and isinstance(row.get("workspace"), dict)
                    and str(row["workspace"].get("objectId")).lower() == workspace
                ]
                if len(matches) != 1:
                    raise ProtocolError("Cannot uniquely resolve the associated SQL internal ID")
                from .reader import internal_id

                sql_internal_id = internal_id(matches[0].get("id"))
                if sql_internal_id is None:
                    raise ProtocolError("SQL internal artifact ID is missing")
            self._cache[lakehouse_id] = (sql_id, sql_internal_id)
        sql_id, discovered_id = self._cache[lakehouse_id]
        if sql_internal_id is not None and sql_internal_id != discovered_id:
            raise ProtocolError("SQL internal ID differs from cached discovery; clear cache first")
        return Artifacts(
            # The captured Lakehouse grant uses id=1, not its service-internal item number.
            lakehouse_id, sql_id, self._origin(), lakehouse_internal_id or 1, discovered_id
        )

    def clear_cache(self) -> None:
        self._cache.clear()
        self._metadata_origin = self.client.endpoints.metadata
        self._endpoint = None
