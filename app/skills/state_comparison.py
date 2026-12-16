"""Deterministic comparison of Git and live Kubernetes states."""

from dataclasses import dataclass, field
from enum import Enum

from app.skills.resource_changes import ResourceChange

from app.skills.live_resource import (
    LiveResourceResult,
    LiveResourceStatus,
)


class ComparisonStatus(str, Enum):
    EXPECTED_UPDATE = "EXPECTED_UPDATE"
    ALREADY_APPLIED = "ALREADY_APPLIED"
    DIVERGED = "DIVERGED"
    PARTIALLY_APPLIED = "PARTIALLY_APPLIED"
    EXPECTED_CREATION = "EXPECTED_CREATION"
    EXISTING_RESOURCE = "EXISTING_RESOURCE"
    EXPECTED_DELETION = "EXPECTED_DELETION"
    ALREADY_ABSENT = "ALREADY_ABSENT"
    RESOURCE_ABSENT = "RESOURCE_ABSENT"
    UNVERIFIED = "UNVERIFIED"
    NO_CONTENT_CHANGE = "NO_CONTENT_CHANGE"


class FieldState(str, Enum):
    MATCHES_BASE = "MATCHES_BASE"
    MATCHES_HEAD = "MATCHES_HEAD"
    DIVERGED = "DIVERGED"


MISSING = object()

IGNORED_METADATA = {
    "uid",
    "resourceVersion",
    "generation",
    "creationTimestamp",
    "deletionTimestamp",
    "deletionGracePeriodSeconds",
    "managedFields",
    "selfLink",
}


@dataclass
class FieldComparison:
    path: tuple[str, ...]
    state: FieldState

    base: object = field(repr=False)
    head: object = field(repr=False)
    live: object = field(repr=False)


@dataclass
class ComparisonResult:
    status: ComparisonStatus
    reason: str

    fields: list[FieldComparison] = field(
        default_factory=list
    )


def _normalize(obj: dict) -> dict:
    """Remove server-generated fields from comparison."""

    normalized = dict(obj)

    normalized.pop("status", None)

    metadata = normalized.get("metadata")

    if isinstance(metadata, dict):
        normalized["metadata"] = {
            key: value
            for key, value in metadata.items()
            if key not in IGNORED_METADATA
        }

    return normalized


def _equal(left, right) -> bool:
    """Avoid treating booleans and integers as equal."""

    if left is MISSING or right is MISSING:
        return left is right

    if type(left) is not type(right):
        return False

    if isinstance(left, dict):
        return (
            left.keys() == right.keys()
            and all(
                _equal(left[key], right[key])
                for key in left
            )
        )

    if isinstance(left, list):
        return (
            len(left) == len(right)
            and all(
                _equal(a, b)
                for a, b in zip(left, right)
            )
        )

    return left == right


def _desired_matches(desired, live) -> bool:
    """Check desired fields without rejecting extra live fields."""

    if isinstance(desired, dict):
        if not isinstance(live, dict):
            return False

        return all(
            key in live
            and _desired_matches(value, live[key])
            for key, value in desired.items()
        )

    return _equal(desired, live)


def _changed_fields(
    base,
    head,
    path=(),
):
    """Find changed paths while preserving missing values."""

    if _equal(base, head):
        return

    if isinstance(base, dict) and isinstance(head, dict):
        for key in sorted(set(base) | set(head)):
            yield from _changed_fields(
                base.get(key, MISSING),
                head.get(key, MISSING),
                path + (key,),
            )
        return

    yield path, base, head


def _lookup(obj, path):
    value = obj

    for key in path:
        if not isinstance(value, dict):
            return MISSING

        value = value.get(key, MISSING)

        if value is MISSING:
            return MISSING

    return value


def compare_resource_states(
    change: ResourceChange,
    live: LiveResourceResult,
) -> ComparisonResult:

    def result(status, reason, fields=None):
        return ComparisonResult(
            status=status,
            reason=reason,
            fields=fields or [],
        )

    if change.identity != live.identity:
        return result(
            ComparisonStatus.UNVERIFIED,
            "Resource identities do not match.",
        )

    if change.identity.kind == "Secret":
        return result(
            ComparisonStatus.UNVERIFIED,
            "Sensitive resource comparison is disabled.",
        )

    valid_shape = (
        (
            change.operation == "ADDED"
            and change.before is None
            and isinstance(change.after, dict)
        )
        or (
            change.operation == "REMOVED"
            and isinstance(change.before, dict)
            and change.after is None
        )
        or (
            change.operation == "MODIFIED"
            and isinstance(change.before, dict)
            and isinstance(change.after, dict)
        )
    )

    if not valid_shape:
        return result(
            ComparisonStatus.UNVERIFIED,
            "Invalid resource change structure.",
        )

    if live.status not in (
        LiveResourceStatus.FOUND,
        LiveResourceStatus.NOT_FOUND,
    ):
        return result(
            ComparisonStatus.UNVERIFIED,
            f"Live inspection unavailable: {live.status.value}.",
        )

    if live.status == LiveResourceStatus.NOT_FOUND:

        statuses = {
            "ADDED": ComparisonStatus.EXPECTED_CREATION,
            "REMOVED": ComparisonStatus.ALREADY_ABSENT,
            "MODIFIED": ComparisonStatus.RESOURCE_ABSENT,
        }

        return result(
            statuses[change.operation],
            "Kubernetes confirms resource absence.",
        )

    if not isinstance(live.object_data, dict):
        return result(
            ComparisonStatus.UNVERIFIED,
            "Live object content is unavailable.",
        )

    current = _normalize(live.object_data)

    if change.operation == "ADDED":

        desired = _normalize(change.after)

        if _desired_matches(desired, current):
            return result(
                ComparisonStatus.ALREADY_APPLIED,
                "Live object matches proposed desired fields.",
            )

        return result(
            ComparisonStatus.EXISTING_RESOURCE,
            "A resource with different desired content exists.",
        )

    if change.operation == "REMOVED":

        previous = _normalize(change.before)

        if _desired_matches(previous, current):
            return result(
                ComparisonStatus.EXPECTED_DELETION,
                "Live object matches previous desired fields.",
            )

        return result(
            ComparisonStatus.DIVERGED,
            "Live object differs from the proposed deletion base.",
        )

    base = _normalize(change.before)
    head = _normalize(change.after)

    fields = []

    for path, old, new in _changed_fields(base, head):

        actual = _lookup(current, path)

        if _equal(actual, old):
            state = FieldState.MATCHES_BASE

        elif _equal(actual, new):
            state = FieldState.MATCHES_HEAD

        else:
            state = FieldState.DIVERGED

        fields.append(
            FieldComparison(
                path=path,
                state=state,
                base=old,
                head=new,
                live=actual,
            )
        )

    if not fields:
        return result(
            ComparisonStatus.NO_CONTENT_CHANGE,
            "No relevant desired-state changes found.",
        )

    states = {item.state for item in fields}

    if FieldState.DIVERGED in states:
        status = ComparisonStatus.DIVERGED
        reason = "Changed fields differ from both Git states."

    elif states == {FieldState.MATCHES_BASE}:
        status = ComparisonStatus.EXPECTED_UPDATE
        reason = "All changed fields match the previous Git state."

    elif states == {FieldState.MATCHES_HEAD}:
        status = ComparisonStatus.ALREADY_APPLIED
        reason = "All changed fields match the proposed Git state."

    else:
        status = ComparisonStatus.PARTIALLY_APPLIED
        reason = "Changed fields match a mixture of Git states."

    return result(status, reason, fields)
