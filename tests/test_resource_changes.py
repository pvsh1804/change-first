import pytest

from app.github.models import ManifestChange
from app.skills.resource_changes import (
    extract_resource_changes,
)


BASE = """apiVersion: v1
kind: ConfigMap
metadata:
  name: monitoring-config
  namespace: change-test
data:
  retention: 15d
"""

HEAD = BASE.replace("15d", "30d")

OTHER = BASE.replace(
    "monitoring-config",
    "unchanged-config",
)


def extract(
    before,
    after,
    status="modified",
    previous_path=None,
):
    return extract_resource_changes([
        ManifestChange(
            path="workloads/config.yaml",
            status=status,
            base_content=before,
            head_content=after,
            previous_path=previous_path,
        )
    ])


def test_modified_resource():
    changes = extract(BASE, HEAD)

    assert len(changes) == 1
    change = changes[0]

    assert change.operation == "MODIFIED"
    assert change.identity.kind == "ConfigMap"
    assert change.identity.name == "monitoring-config"
    assert change.identity.namespace == "change-test"

    assert change.before["data"]["retention"] == "15d"
    assert change.after["data"]["retention"] == "30d"


def test_added_resource():
    changes = extract(None, HEAD, "added")

    assert len(changes) == 1
    assert changes[0].operation == "ADDED"
    assert changes[0].before is None


def test_removed_resource():
    changes = extract(BASE, None, "removed")

    assert len(changes) == 1
    assert changes[0].operation == "REMOVED"
    assert changes[0].after is None


def test_unchanged_resource():
    assert extract(BASE, BASE) == []


def test_multiple_documents():
    changes = extract(
        BASE + "\n---\n" + OTHER,
        HEAD + "\n---\n" + OTHER,
    )

    assert len(changes) == 1
    assert changes[0].identity.name == "monitoring-config"


def test_document_order_does_not_matter():
    assert extract(
        BASE + "\n---\n" + OTHER,
        OTHER + "\n---\n" + BASE,
    ) == []


def test_resource_name_changed():
    changes = extract(
        BASE,
        BASE.replace(
            "monitoring-config",
            "new-config",
        ),
    )

    assert len(changes) == 2

    assert {c.operation for c in changes} == {
        "ADDED",
        "REMOVED",
    }


def test_namespace_changed():
    changes = extract(
        BASE,
        BASE.replace(
            "change-test",
            "another-namespace",
        ),
    )

    assert len(changes) == 2

    assert {c.operation for c in changes} == {
        "ADDED",
        "REMOVED",
    }


def test_non_kubernetes_yaml_ignored():
    assert extract(
        "retention: 15d",
        "retention: 30d",
    ) == []


def test_invalid_yaml_rejected():
    with pytest.raises(
        ValueError,
        match="Invalid YAML",
    ):
        extract(BASE, "metadata: [")


def test_missing_name_rejected():
    invalid = HEAD.replace(
        "  name: monitoring-config\n",
        "",
    )

    with pytest.raises(
        ValueError,
        match="resource name",
    ):
        extract(BASE, invalid)


def test_duplicate_resource_rejected():
    with pytest.raises(
        ValueError,
        match="Duplicate Kubernetes resource",
    ):
        extract(
            BASE,
            HEAD + "\n---\n" + HEAD,
        )


def test_renamed_file_with_unchanged_resource():
    assert extract(
        BASE,
        BASE,
        "renamed",
        "old/config.yaml",
    ) == []


def test_api_version_migration():
    before = BASE.replace(
        "apiVersion: v1",
        "apiVersion: example.io/v1beta1",
    )

    after = before.replace(
        "v1beta1",
        "v1",
    )

    changes = extract(before, after)

    assert len(changes) == 1
    assert changes[0].operation == "MODIFIED"
    assert changes[0].identity.group == "example.io"


def test_resource_repr_hides_content():
    changes = extract(BASE, HEAD)

    assert "retention" not in repr(changes[0])
