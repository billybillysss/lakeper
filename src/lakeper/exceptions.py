"""Stable public exceptions. Server response bodies and credentials are never included."""


class LakeperError(Exception):
    """Base exception for library failures."""


class ValidationError(LakeperError, ValueError):
    """Invalid identifiers, permissions, or operation options."""


class ConfigurationError(LakeperError, ValueError):
    """Missing configuration or an explicit experimental opt-in."""


class EndpointDiscoveryError(ConfigurationError):
    """Automatic metadata routing failed; an explicit base_url may be required."""


class ProtocolError(LakeperError):
    """An unexpected or ambiguous upstream response; stop rather than guess."""


class PrincipalNotFound(LakeperError):
    """No matching directory object."""


class HTTPError(LakeperError):
    """A sanitized upstream HTTP error."""

    def __init__(self, status_code: int, *, retry_after: float | None = None):
        self.status_code = status_code
        self.retry_after = retry_after
        super().__init__(f"Upstream request failed with HTTP {status_code}")


class TransportError(LakeperError):
    """Network failure. A write may have reached the server."""
