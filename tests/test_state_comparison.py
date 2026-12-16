from copy import deepcopy

import pytest

from app.skills.resource_changes import (
    ResourceIdentity,
    ResourceChange,
)

from app.skills.live_resource import (
    LiveResourceResult,
    LiveResourceStatus,
)

from app.skills.state_comparison import (
    ComparisonStatus,
    FieldState,
    compare_resource_states,
)


IDENTITY = ResourceIdentity(
    "", "ConfigMap", "monitoring-config", "change-test"
)


def manifest(retention="15d"):
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "monitoring-config",
            "namespace": "change-test",
        },
        "data": {
            "config.yaml": f"retention: {retention}\n",
        },
    }


def change(operation="MODIFIED"):
    return ResourceChange(
        identity=IDENTITY,
        operation=operation,
        path="workloads/monitoring-config.yaml",
        before=None if operation == "ADDED" else manifest(),
        after=None if operation == "REMOVED" else manifest("30d"),
    )


def live(
    obj=None,
    status=LiveResourceStatus.FOUND,
):
    return LiveResourceResult(
        cluster="ocm-managed",
        identity=IDENTITY,
        status=status,
        object_data=obj,
    )


@pytest.mark.parametrize(
    "retention,expected",
    [
        ("15d", ComparisonStatus.EXPECTED_UPDATE),
        ("30d", ComparisonStatus.ALREADY_APPLIED),
        ("60d", ComparisonStatus.DIVERGED),
    ],
)
def test_modified_resource(retention, expected):
    result = compare_resource_states(
        change(),
        live(manifest(retention)),
    )

    assert result.status == expected
    assert len(result.fields) == 1
    assert result.fields[0].path == ("data", "config.yaml")


def test_field_state_matches_base():
    result = compare_resource_states(
        change(),
        live(manifest()),
    )

    assert result.fields[0].state == FieldState.MATCHES_BASE


def test_partially_applied():
    proposed = change()

    proposed.before["data"]["mode"] = "old"
    proposed.after["data"]["mode"] = "new"

    current = manifest("30d")
    current["data"]["mode"] = "old"

    result = compare_resource_states(
        proposed,
        live(current),
    )

    assert result.status == ComparisonStatus.PARTIALLY_APPLIED


def test_server_metadata_ignored():
    current = manifest()

    current["metadata"]["resourceVersion"] = "123"
    current["metadata"]["uid"] = "test-uid"
    current["metadata"]["managedFields"] = []
    current["status"] = {"phase": "Ready"}

    result = compare_resource_states(
        change(),
        live(current),
    )

    assert result.status == ComparisonStatus.EXPECTED_UPDATE


def test_unrelated_live_fields_ignored():
    current = manifest()
    current["data"]["unrelated"] = "other-value"

    result = compare_resource_states(
        change(),
        live(current),
    )

    assert result.status == ComparisonStatus.EXPECTED_UPDATE


def test_expected_creation():
    result = compare_resource_states(
        change("ADDED"),
        live(status=LiveResourceStatus.NOT_FOUND),
    )

    assert result.status == ComparisonStatus.EXPECTED_CREATION


def test_creation_already_applied():
    result = compare_resource_states(
        change("ADDED"),
        live(manifest("30d")),
    )

    assert result.status == ComparisonStatus.ALREADY_APPLIED


def test_creation_existing_resource():
    result = compare_resource_states(
        change("ADDED"),
        live(manifest("60d")),
    )

    assert result.status == ComparisonStatus.EXISTING_RESOURCE


def test_expected_deletion():
    result = compare_resource_states(
        change("REMOVED"),
        live(manifest()),
    )

    assert result.status == ComparisonStatus.EXPECTED_DELETION


def test_deletion_already_absent():
    result = compare_resource_states(
        change("REMOVED"),
        live(status=LiveResourceStatus.NOT_FOUND),
    )

    assert result.status == ComparisonStatus.ALREADY_ABSENT


def test_deletion_with_drift():
    result = compare_resource_states(
        change("REMOVED"),
        live(manifest("60d")),
    )

    assert result.status == ComparisonStatus.DIVERGED


def test_modified_resource_missing():
    result = compare_resource_states(
        change(),
        live(status=LiveResourceStatus.NOT_FOUND),
    )

    assert result.status == ComparisonStatus.RESOURCE_ABSENT


@pytest.mark.parametrize(
    "status",
    [
        LiveResourceStatus.FORBIDDEN,
        LiveResourceStatus.UNAUTHORIZED,
        LiveResourceStatus.TIMEOUT,
        LiveResourceStatus.PROXY_ERROR,
        LiveResourceStatus.TOKEN_ERROR,
        LiveResourceStatus.INVALID_RESPONSE,
        LiveResourceStatus.UNSUPPORTED_RESOURCE,
    ],
)
def test_inspection_failure(status):
    result = compare_resource_states(
        change(),
        live(status=status),
    )

    assert result.status == ComparisonStatus.UNVERIFIED


def test_added_field():
    proposed = change()

    proposed.after = deepcopy(proposed.before)
    proposed.after["data"]["new-field"] = "new-value"

    result = compare_resource_states(
        proposed,
        live(manifest()),
    )

    assert result.status == ComparisonStatus.EXPECTED_UPDATE


def test_removed_field():
    proposed = change()

    proposed.before["data"]["old-field"] = "old-value"
    proposed.after = deepcopy(proposed.before)
    del proposed.after["data"]["old-field"]

    result = compare_resource_states(
        proposed,
        live(deepcopy(proposed.before)),
    )

    assert result.status == ComparisonStatus.EXPECTED_UPDATE


def test_missing_is_not_null():
    proposed = change()

    proposed.after = deepcopy(proposed.before)
    proposed.after["data"]["optional"] = None

    result = compare_resource_states(
        proposed,
        live(manifest()),
    )

    assert result.status == ComparisonStatus.EXPECTED_UPDATE

    current = manifest()
    current["data"]["optional"] = None

    result = compare_resource_states(
        proposed,
        live(current),
    )

    assert result.status == ComparisonStatus.ALREADY_APPLIED


def test_boolean_not_integer():
    proposed = change()

    proposed.before["data"]["value"] = True
    proposed.after = deepcopy(proposed.before)
    proposed.after["data"]["value"] = 1

    result = compare_resource_states(
        proposed,
        live(deepcopy(proposed.before)),
    )

    assert result.status == ComparisonStatus.EXPECTED_UPDATE


def test_no_content_change():
    proposed = change()

    proposed.after = deepcopy(proposed.before)

    result = compare_resource_states(
        proposed,
        live(manifest()),
    )

    assert result.status == ComparisonStatus.NO_CONTENT_CHANGE


def test_identity_mismatch():
    current = live(manifest())

    current.identity = ResourceIdentity(
        "", "ConfigMap", "other", "change-test"
    )

    result = compare_resource_states(
        change(),
        current,
    )

    assert result.status == ComparisonStatus.UNVERIFIED


def test_missing_live_content():
    result = compare_resource_states(
        change(),
        live(),
    )

    assert result.status == ComparisonStatus.UNVERIFIED


def test_invalid_change_structure():
    proposed = change()
    proposed.before = None

    result = compare_resource_states(
        proposed,
        live(manifest()),
    )

    assert result.status == ComparisonStatus.UNVERIFIED


def test_sensitive_values_hidden():
    proposed = change()

    proposed.after["data"]["config.yaml"] = "sensitive-value"

    result = compare_resource_states(
        proposed,
        live(manifest()),
    )

    assert "sensitive-value" not in repr(result)


def test_inputs_not_modified():
    proposed = change()
    current = live(manifest())

    original_change = deepcopy(proposed)
    original_live = deepcopy(current)

    compare_resource_states(proposed, current)

    assert proposed == original_change
    assert current == original_live


def test_secret_comparison_blocked():
    proposed = change()
    current = live(manifest())

    identity = ResourceIdentity(
        "", "Secret", "credentials", "change-test"
    )

    proposed.identity = identity
    current.identity = identity

    result = compare_resource_states(proposed, current)

    assert result.status == ComparisonStatus.UNVERIFIED
