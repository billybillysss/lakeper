"""Public, JSON-serializable domain models."""

from collections import Counter
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Iterable, Literal
from uuid import UUID

from .exceptions import ValidationError


@dataclass(frozen=True)
class ResolvedEndpoint:
    """Validated metadata origin and the method used to obtain it."""

    base_url: str
    source: Literal["explicit", "home_cluster_header", "cluster_discovery"]

    def to_dict(self) -> dict:
        return asdict(self)


def object_id(value: str) -> str:
    try:
        identifier = UUID(value)
        if not identifier.int:
            raise ValueError("Empty UUID")
        return str(identifier)
    except (ValueError, TypeError, AttributeError) as exc:
        raise ValidationError("Expected an Entra/Fabric UUID object ID") from exc


class PrincipalKind(StrEnum):
    SERVICE_PRINCIPAL = "ServicePrincipal"
    USER = "User"
    GROUP = "Group"


@dataclass(frozen=True)
class Principal:
    object_id: str
    kind: PrincipalKind = PrincipalKind.SERVICE_PRINCIPAL
    display_name: str | None = None
    client_id: str | None = None
    user_principal_name: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "object_id", object_id(self.object_id))
        try:
            object.__setattr__(self, "kind", PrincipalKind(self.kind))
        except ValueError as exc:
            raise ValidationError("Unsupported principal kind") from exc
        if self.client_id is not None:
            object.__setattr__(self, "client_id", object_id(self.client_id))

    @classmethod
    def service_principal(cls, object_id: str) -> "Principal":
        """Construct a reference without directory/network access."""
        return cls(object_id, PrincipalKind.SERVICE_PRINCIPAL)

    @classmethod
    def user(cls, object_id: str) -> "Principal":
        return cls(object_id, PrincipalKind.USER)

    @classmethod
    def group(cls, object_id: str) -> "Principal":
        return cls(object_id, PrincipalKind.GROUP)

    def to_dict(self) -> dict:
        return asdict(self)


PrincipalInput = str | Principal | Iterable[str | Principal]


def normalize_principals(values: PrincipalInput) -> tuple[Principal, ...]:
    if isinstance(values, (str, Principal)):
        values = [values]
    try:
        items = list(values)
    except TypeError as exc:
        raise ValidationError("principals must be an object ID, Principal, or iterable") from exc
    found: dict[str, Principal] = {}
    for item in items:
        if not isinstance(item, (str, Principal)):
            raise ValidationError("Each principal must be an object ID or Principal")
        principal = Principal(item) if isinstance(item, str) else item
        previous = found.get(principal.object_id)
        if previous is not None and previous.kind != principal.kind:
            raise ValidationError("One object ID cannot have conflicting principal kinds")
        found[principal.object_id] = principal
    if not found:
        raise ValidationError("At least one principal is required")
    return tuple(found.values())


class Status(StrEnum):
    PLANNED = "planned"
    UNCHANGED = "unchanged"
    VERIFIED = "verified"
    ABSENT = "absent"
    BLOCKED_EXISTING = "blocked_existing"
    BLOCKED_INHERITED = "blocked_inherited"
    BLOCKED_UNKNOWN = "blocked_unknown"
    PENDING_VERIFICATION = "pending_verification"
    UNKNOWN_RECONCILE = "unknown_reconcile"
    UNSENT = "unsent"


@dataclass(frozen=True)
class Assignment:
    principal_id: str
    permissions: tuple[str, ...]
    user_id: int | None = None
    inherited: bool = False
    known: bool = True
    raw_permissions: int | None = None
    raw_artifact_permissions: int | None = None
    principal_kind: PrincipalKind | None = None
    unknown_permissions: tuple[str, ...] = ()


@dataclass(frozen=True)
class ArtifactSnapshot:
    object_id: str
    internal_id: int | None
    assignments: tuple[Assignment, ...] = ()

    def for_principal(self, principal_id: str) -> tuple[Assignment, ...]:
        return tuple(a for a in self.assignments if a.principal_id == principal_id)


@dataclass(frozen=True)
class PermissionSnapshot:
    lakehouse: ArtifactSnapshot
    sql: ArtifactSnapshot

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ArtifactResult:
    state: Status
    before: tuple[str, ...] = ()
    desired: tuple[str, ...] = ()
    after: tuple[str, ...] | None = None
    reason: str | None = None


@dataclass
class PrincipalResult:
    lakehouse: ArtifactResult
    sql: ArtifactResult

    @property
    def state(self) -> Status:
        states = {self.lakehouse.state, self.sql.state}
        for state in (
            Status.UNKNOWN_RECONCILE,
            Status.BLOCKED_INHERITED,
            Status.BLOCKED_UNKNOWN,
            Status.BLOCKED_EXISTING,
            Status.UNSENT,
            Status.PENDING_VERIFICATION,
            Status.PLANNED,
            Status.VERIFIED,
            Status.UNCHANGED,
            Status.ABSENT,
        ):
            if state in states:
                return state
        raise AssertionError("No principal status")

    def to_dict(self) -> dict:
        return {"state": self.state.value, **asdict(self)}


@dataclass
class OperationResult:
    operation: str
    mode: str | None
    applied: bool
    planned_requests: int
    results: dict[str, PrincipalResult]
    before: PermissionSnapshot
    after: PermissionSnapshot | None = None
    sent_requests: int = 0
    error: dict | None = None
    journal_errors: list[str] = field(default_factory=list)

    @property
    def summary(self) -> dict[str, int]:
        return dict(Counter(item.state.value for item in self.results.values()))

    def to_dict(self) -> dict:
        data = asdict(self)
        data["results"] = {key: value.to_dict() for key, value in self.results.items()}
        data["summary"] = self.summary
        return data
