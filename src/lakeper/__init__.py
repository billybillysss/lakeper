"""High-level direct Lakehouse permission management for authorized Fabric labs."""

from .client import Lakeper
from .config import BatchOptions, Endpoints, ExperimentalOptions, RetryOptions
from .exceptions import (
    ConfigurationError,
    EndpointDiscoveryError,
    HTTPError,
    LakeperError,
    PrincipalNotFound,
    ProtocolError,
    TransportError,
    ValidationError,
)
from .lakehouse import Lakehouse
from .models import (
    ArtifactResult,
    ArtifactSnapshot,
    Assignment,
    OperationResult,
    PermissionSnapshot,
    Principal,
    PrincipalKind,
    PrincipalResult,
    ResolvedEndpoint,
    Status,
)
from .principals import PrincipalDirectory

__all__ = [
    "ArtifactResult",
    "ArtifactSnapshot",
    "Assignment",
    "BatchOptions",
    "ConfigurationError",
    "EndpointDiscoveryError",
    "Endpoints",
    "ExperimentalOptions",
    "HTTPError",
    "Lakehouse",
    "Lakeper",
    "LakeperError",
    "OperationResult",
    "PermissionSnapshot",
    "Principal",
    "PrincipalDirectory",
    "PrincipalKind",
    "PrincipalNotFound",
    "PrincipalResult",
    "ProtocolError",
    "ResolvedEndpoint",
    "RetryOptions",
    "Status",
    "TransportError",
    "ValidationError",
]

__version__ = "0.1.0"
