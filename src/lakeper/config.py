"""Configuration shared by the high-level API and private adapters."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from .exceptions import ConfigurationError


def _positive_int(name: str, value: int, *, zero: bool = False) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < (0 if zero else 1):
        raise ConfigurationError(f"{name} must be {'non-negative' if zero else 'positive'} integer")


def _duration(name: str, value: float, *, zero: bool = True) -> None:
    import math

    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
        or (not zero and value == 0)
    ):
        raise ConfigurationError(
            f"{name} must be a finite {'non-negative' if zero else 'positive'} number"
        )


@dataclass(frozen=True)
class BatchOptions:
    grant_size: int = 2
    put_size: int = 1
    interval: float = 1.0

    def __post_init__(self) -> None:
        _positive_int("grant_size", self.grant_size)
        _positive_int("put_size", self.put_size)
        if self.grant_size > 100 or self.put_size > 100:
            raise ConfigurationError(
                "Local batch cap is 100 recipients; the service limit is unknown"
            )
        _duration("interval", self.interval)
        if not 0.1 <= self.interval <= 120:
            raise ConfigurationError("interval must be between 0.1 and 120 seconds")


@dataclass(frozen=True)
class ExperimentalOptions:
    allow_users: bool = False
    allow_unverified_batches: bool = False
    allow_individual_permission_mappings: bool = False
    allow_sql_replace: bool = False

    def __post_init__(self) -> None:
        if any(not isinstance(value, bool) for value in vars(self).values()):
            raise ConfigurationError("Experimental options must be booleans")


@dataclass(frozen=True)
class RetryOptions:
    read_retries: int = 2
    backoff: float = 1.0
    max_wait: float = 60.0
    verification_attempts: int = 3
    verification_interval: float = 1.0

    def __post_init__(self) -> None:
        _positive_int("read_retries", self.read_retries, zero=True)
        _positive_int("verification_attempts", self.verification_attempts)
        _duration("backoff", self.backoff)
        _duration("max_wait", self.max_wait)
        _duration("verification_interval", self.verification_interval)


def validate_base_url(url: str, suffixes: tuple[str, ...]) -> str:
    """Do not send bearer tokens to arbitrary hosts or through redirects."""
    if not isinstance(url, str):
        raise ConfigurationError("Endpoint must be an HTTPS URL")
    if url != url.strip() or any(ord(char) < 32 or ord(char) == 127 for char in url):
        raise ConfigurationError("Endpoint must be an HTTPS origin without whitespace or controls")
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ConfigurationError("Endpoint must be a valid HTTPS origin") from None
    host = parts.hostname or ""
    if (
        parts.scheme != "https"
        or parts.username is not None
        or parts.password is not None
        or parts.query
        or parts.fragment
        or port not in (None, 443)
        or parts.path not in ("", "/")
        or not any(host == s or host.endswith("." + s) for s in suffixes)
    ):
        raise ConfigurationError(f"Endpoint must be an HTTPS origin under {', '.join(suffixes)}")
    return url.rstrip("/")


@dataclass(frozen=True)
class Endpoints:
    """Public-cloud endpoints. Supply the metadata origin observed in your HAR if needed."""

    fabric: str = "https://api.fabric.microsoft.com"
    powerbi: str = "https://api.powerbi.com"
    graph: str = "https://graph.microsoft.com"
    metadata: str | None = None

    def __post_init__(self) -> None:
        for field, suffixes in (
            ("fabric", ("api.fabric.microsoft.com",)),
            ("powerbi", ("api.powerbi.com",)),
            ("graph", ("graph.microsoft.com",)),
            ("metadata", ("analysis.windows.net",)),
        ):
            value = getattr(self, field)
            if value is not None:
                object.__setattr__(self, field, validate_base_url(value, suffixes))
