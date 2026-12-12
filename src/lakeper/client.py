"""Entry point for high-level lakeper operations."""

from dataclasses import replace
from pathlib import Path
from threading import RLock

import requests
from azure.identity import DefaultAzureCredential

from ._internal.discovery import Discovery
from ._internal.transport import Transport
from .config import (
    BatchOptions,
    Endpoints,
    ExperimentalOptions,
    RetryOptions,
    _duration,
    validate_base_url,
)
from .exceptions import ConfigurationError
from .models import ResolvedEndpoint, object_id
from .principals import PrincipalDirectory


class Lakeper:
    def __init__(
        self,
        workspace_id: str,
        *,
        credential=None,
        enable_graph: bool = True,
        batch: BatchOptions | None = None,
        experimental: ExperimentalOptions | None = None,
        retry: RetryOptions | None = None,
        endpoints: Endpoints | None = None,
        base_url: str | None = None,
        timeout: float = 30.0,
        journal: str | Path | None = "lakeper-audit.jsonl",
        session: requests.Session | None = None,
    ):
        self.workspace_id = object_id(workspace_id)
        if not isinstance(enable_graph, bool):
            raise ConfigurationError("enable_graph must be a boolean")
        self.enable_graph = enable_graph
        self.batch = batch or BatchOptions()
        self.experimental = experimental or ExperimentalOptions()
        self.retry = retry or RetryOptions()
        self.endpoints = endpoints or Endpoints()
        if base_url is not None:
            origin = validate_base_url(base_url, ("analysis.windows.net",))
            if self.endpoints.metadata is not None and self.endpoints.metadata != origin:
                raise ConfigurationError("base_url conflicts with Endpoints(metadata=...)")
            self.endpoints = replace(self.endpoints, metadata=origin)
        _duration("timeout", timeout, zero=False)
        if (
            self.batch.grant_size > 2 or self.batch.put_size > 1
        ) and not self.experimental.allow_unverified_batches:
            raise ConfigurationError("Larger batches require allow_unverified_batches=True")
        self.journal = Path(journal) if journal is not None else None
        self._owns_credential = credential is None
        self._owns_session = session is None
        self._credential = (
            DefaultAzureCredential() if credential is None else credential
        )
        self._session = requests.Session() if session is None else session
        if isinstance(self._session, requests.Session):
            self._session.trust_env = False
            self._session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
        self._transport = Transport(
            self._credential, self._session, retry=self.retry, timeout=timeout,
            interval=self.batch.interval,
        )
        self._discovery = Discovery(self)
        self._lock = RLock()
        self._closed = False
        self.principals = PrincipalDirectory(self)

    def _ensure_open(self) -> None:
        if self._closed:
            raise ConfigurationError("Lakeper client is closed")

    def lakehouse(
        self,
        lakehouse_id: str,
        *,
        sql_internal_id: int | None = None,
        lakehouse_internal_id: int | None = None,
    ):
        from .lakehouse import Lakehouse

        self._ensure_open()
        return Lakehouse(
            self,
            lakehouse_id,
            sql_internal_id=sql_internal_id,
            lakehouse_internal_id=lakehouse_internal_id,
        )

    def resolve_endpoint(self) -> ResolvedEndpoint:
        """Resolve and cache the metadata origin, without inspecting or changing permissions."""
        with self._lock:
            self._ensure_open()
            return self._discovery.resolve_endpoint()

    def clear_cache(self) -> None:
        """Clear artifact, principal, and automatic endpoint caches; retain explicit URLs."""
        with self._lock:
            self._ensure_open()
            self._discovery.clear_cache()
            self.principals.clear_cache()

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._owns_session:
                    self._session.close()
            finally:
                if self._owns_credential:
                    self._credential.close()

    def __enter__(self):
        self._ensure_open()
        return self

    def __exit__(self, *_):
        self.close()
