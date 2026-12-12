"""High-level Lakehouse permission API."""

from ._internal.executor import Executor
from ._internal.permissions import normalize_permissions
from ._internal.planner import make_plan
from ._internal.reader import Reader, internal_id
from .exceptions import ConfigurationError, ProtocolError, ValidationError
from .models import (
    OperationResult,
    PermissionSnapshot,
    PrincipalInput,
    PrincipalKind,
    normalize_principals,
    object_id,
)


class Lakehouse:
    def __init__(
        self,
        client,
        lakehouse_id: str,
        *,
        sql_internal_id: int | None,
        lakehouse_internal_id: int | None,
    ):
        self._client = client
        self.object_id = object_id(lakehouse_id)
        try:
            self._sql_internal_id = internal_id(sql_internal_id)
            self._lakehouse_internal_id = internal_id(lakehouse_internal_id)
        except ProtocolError:
            raise ValidationError("Internal artifact IDs must be positive integers") from None
        self._reader = Reader(client)

    def _artifacts(self):
        return self._client._discovery.discover(
            self.object_id,
            lakehouse_internal_id=self._lakehouse_internal_id,
            sql_internal_id=self._sql_internal_id,
        )

    def inspect(self, principals: PrincipalInput) -> PermissionSnapshot:
        """Read assignments once per artifact for all requested principals."""
        normalized = normalize_principals(principals)
        with self._client._lock:
            self._client._ensure_open()
            return self._reader.read(self._artifacts(), {p.object_id for p in normalized})

    def grant(
        self,
        principals: PrincipalInput,
        permissions=("Read",),
        *,
        mode: str = "add",
        sql_permissions=None,
    ) -> OperationResult:
        """Add to or replace direct permissions and verify the resulting state.

        SQL None preserves existing SQL access or creates SQL Read if absent.
        Explicit SQL permissions use the selected mode. SQL replace is experimental.
        Empty lists are rejected; use revoke() to remove direct assignments.
        """
        if mode not in ("add", "replace"):
            raise ValidationError("mode must be 'add' or 'replace'")
        requested = normalize_permissions(
            permissions,
            individual=self._client.experimental.allow_individual_permission_mappings,
        )
        sql_requested = (
            None if sql_permissions is None else normalize_permissions(sql_permissions, sql=True)
        )
        if (
            mode == "replace"
            and sql_requested is not None
            and not self._client.experimental.allow_sql_replace
        ):
            raise ConfigurationError("Explicit SQL replace requires allow_sql_replace=True")
        return self._operate(
            principals, operation="grant", mode=mode, permissions=requested,
            sql_permissions=sql_requested,
        )

    def revoke(self, principals: PrincipalInput) -> OperationResult:
        """Remove direct Lakehouse and SQL assignments; never remove inherited access."""
        return self._operate(
            principals, operation="revoke", mode=None, permissions=(),
            sql_permissions=None,
        )

    def _operate(self, principals, *, operation, mode, permissions, sql_permissions):
        normalized = normalize_principals(principals)
        for principal in normalized:
            if principal.kind == PrincipalKind.GROUP:
                raise ConfigurationError("Group permission writes have not been validated")
            if principal.kind == PrincipalKind.USER and not self._client.experimental.allow_users:
                raise ConfigurationError("User permission writes require allow_users=True")
        with self._client._lock:
            self._client._ensure_open()
            artifacts = self._artifacts()
            snapshot = self._reader.read(artifacts, {p.object_id for p in normalized})
            plan = make_plan(
                snapshot, normalized, operation=operation, mode=mode, permissions=permissions,
                sql_permissions=sql_permissions, batch=self._client.batch,
                allow_sql_update=self._client.experimental.allow_sql_replace,
            )
            result = OperationResult(
                operation, mode, True, len(plan.requests), plan.results, snapshot,
            )
            if not plan.requests:
                return result
            return Executor(self._client, self._reader).execute(
                artifacts, normalized, plan, result
            )
