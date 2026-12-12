"""Only permission mappings supported by the supplied reference tests."""

from collections.abc import Iterable

from ..exceptions import ValidationError

ORDER = ("Read", "Execute", "ReadAll", "SubscribeOneLakeEvents")
CORE = {"Read": 1, "Execute": 64}
ARTIFACT = {"ReadAll": 1, "SubscribeOneLakeEvents": 8}


def ordered(values: Iterable[str]) -> tuple[str, ...]:
    names = set(values)
    return tuple(name for name in (*ORDER, "ReadData") if name in names)


def normalize_permissions(
    values: str | Iterable[str],
    *,
    sql: bool = False,
    individual: bool = False,
) -> tuple[str, ...]:
    if isinstance(values, str):
        values = [values]
    try:
        items = list(values)
    except TypeError as exc:
        raise ValidationError("permissions must be a name or iterable of names") from exc
    if not items or any(not isinstance(p, str) for p in items):
        raise ValidationError("Non-empty permission names required; use revoke() to remove access")
    allowed = {"Read", "ReadAll", "ReadData"} if sql else set(ORDER)
    if set(items) - allowed:
        raise ValidationError(
            "Unsupported permissions. Write/Reshare mappings are unverified."
        )
    permissions = set(items)
    if "Read" not in permissions:
        raise ValidationError("Read is required in the requested permission set")
    if sql and permissions not in ({"Read"}, {"Read", "ReadAll", "ReadData"}):
        raise ValidationError("SQL supports Read or Read + ReadAll + ReadData together only")
    extras = permissions & set(ARTIFACT)
    if not sql and not individual and extras and extras != set(ARTIFACT):
        raise ValidationError(
            "ReadAll and SubscribeOneLakeEvents require paired or experimental use"
        )
    return ordered(permissions)


def encode(values: tuple[str, ...], *, sql: bool = False) -> tuple[int, int]:
    if sql:
        if set(values) == {"Read"}:
            return 1, 0
        if set(values) == {"Read", "ReadAll", "ReadData"}:
            return 1, 3
        raise ValidationError("Unsupported SQL permission combination")
    return sum(CORE.get(p, 0) for p in values), sum(ARTIFACT.get(p, 0) for p in values)


def decode(core: int, artifact: int, *, sql: bool = False) -> tuple[tuple[str, ...], bool]:
    if sql:
        names = ("Read", "ReadAll", "ReadData") if artifact == 3 else ("Read",)
        return (names if core & 1 else ()), core in (0, 1) and artifact in (0, 3)
    names = [p for p, mask in CORE.items() if core & mask]
    names += [p for p, mask in ARTIFACT.items() if artifact & mask]
    return ordered(names), core >= 0 and artifact >= 0 and not (core & ~65 or artifact & ~9)
