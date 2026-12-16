from copy import deepcopy
from unittest.mock import Mock, patch

import pytest

from app.skills.argocd_resolver import (
    discover_argocd_inventory,
    resolve_argocd_destinations,
)

from app.skills.resource_changes import (
    ResourceIdentity,
    ResourceChange,
)


REPO = "pvsh1804/ocm-argocd-conflict-test"
SERVER = "https://ocm-managed-control-plane:6443"


@pytest.fixture
def change():
    return ResourceChange(
        identity=ResourceIdentity(
            group="",
            kind="ConfigMap",
            name="monitoring-config",
            namespace="change-test",
        ),
        operation="MODIFIED",
        path="workloads/monitoring-config.yaml",
        before={"data": {"retention": "15d"}},
        after={"data": {"retention": "30d"}},
    )


@pytest.fixture
def application():
    return {
        "metadata": {
            "name": "monitoring-config-app",
            "namespace": "argocd",
        },
        "spec": {
            "source": {
                "repoURL": f"https://github.com/{REPO}.git",
                "targetRevision": "main",
                "path": "workloads",
            },
            "destination": {
                "server": SERVER,
                "namespace": "change-test",
            },
        },
        "status": {
            "resources": [{
                "kind": "ConfigMap",
                "name": "monitoring-config",
                "namespace": "change-test",
            }]
        },
    }


@pytest.fixture
def cluster():
    return {
        "metadata": {"name": "ocm-managed"},
        "spec": {
            "managedClusterClientConfigs": [
                {"url": SERVER}
            ]
        },
    }


def resolve(change, application, cluster):
    return resolve_argocd_destinations(
        change,
        REPO,
        "main",
        [application],
        [cluster],
    )


def test_exact_destination(change, application, cluster):
    result = resolve(change, application, cluster)

    assert len(result) == 1
    assert result[0].status == "RESOLVED"
    assert result[0].cluster == "ocm-managed"


def test_repository_without_git_suffix(
    change, application, cluster
):
    application["spec"]["source"]["repoURL"] = (
        f"https://github.com/{REPO}"
    )

    assert resolve(change, application, cluster)[0].cluster


def test_different_repository(change, application, cluster):
    application["spec"]["source"]["repoURL"] = (
        "https://github.com/example/other"
    )

    assert resolve(change, application, cluster) == []


def test_different_branch(change, application, cluster):
    application["spec"]["source"]["targetRevision"] = "dev"

    assert resolve(change, application, cluster) == []


def test_default_branch_unresolved(
    change, application, cluster
):
    application["spec"]["source"]["targetRevision"] = "HEAD"

    result = resolve(change, application, cluster)

    assert result[0].status == "UNRESOLVED"


def test_different_source_path(change, application, cluster):
    application["spec"]["source"]["path"] = "policies"

    assert resolve(change, application, cluster) == []


def test_directory_boundary(change, application, cluster):
    change.path = "workloads-backup/monitoring-config.yaml"

    assert resolve(change, application, cluster) == []


def test_different_namespace(change, application, cluster):
    application["status"]["resources"][0]["namespace"] = "other"

    assert resolve(change, application, cluster) == []


def test_different_api_group(change, application, cluster):
    application["status"]["resources"][0]["group"] = "example.io"

    assert resolve(change, application, cluster) == []


def test_resource_not_in_inventory(
    change, application, cluster
):
    application["status"]["resources"] = []

    assert resolve(change, application, cluster) == []


def test_unknown_server(change, application, cluster):
    application["spec"]["destination"]["server"] = (
        "https://unknown:6443"
    )

    result = resolve(change, application, cluster)

    assert result[0].status == "UNRESOLVED"
    assert result[0].cluster is None


def test_no_substring_matching(change, application, cluster):
    application["spec"]["destination"]["server"] = (
        "https://ocm-managed-control-plane-backup:6443"
    )

    assert resolve(change, application, cluster)[0].cluster is None


def test_ambiguous_cluster_mapping(
    change, application, cluster
):
    duplicate = deepcopy(cluster)
    duplicate["metadata"]["name"] = "another-cluster"

    result = resolve_argocd_destinations(
        change,
        REPO,
        "main",
        [application],
        [cluster, duplicate],
    )

    assert result[0].status == "UNRESOLVED"
    assert "Ambiguous" in result[0].reason


def test_name_only_destination(
    change, application, cluster
):
    application["spec"]["destination"] = {
        "name": "ocm-managed"
    }

    assert resolve(change, application, cluster)[0].cluster is None


def test_multiple_sources(change, application, cluster):
    application["spec"]["sources"] = [
        application["spec"]["source"]
    ]

    assert resolve(change, application, cluster)[0].status == (
        "UNRESOLVED"
    )


def test_multiple_applications(change, application, cluster):
    another = deepcopy(application)
    another["metadata"]["name"] = "second-app"

    result = resolve_argocd_destinations(
        change,
        REPO,
        "main",
        [application, another],
        [cluster],
    )

    assert len(result) == 2


def test_rendered_source(change, application, cluster):
    application["spec"]["source"]["helm"] = {}

    assert resolve(change, application, cluster)[0].status == (
        "UNRESOLVED"
    )


def test_live_inventory_discovery(application, cluster):
    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:

        custom = Mock()

        client.return_value.CustomObjectsApi.return_value = custom

        custom.list_cluster_custom_object.side_effect = [
            {"items": [application]},
            {"items": [cluster]},
        ]

        apps, clusters = discover_argocd_inventory()

        assert apps == [application]
        assert clusters == [cluster]

        assert custom.list_cluster_custom_object.call_count == 2


def test_inventory_api_failure():
    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:

        custom = client.return_value.CustomObjectsApi.return_value

        custom.list_cluster_custom_object.side_effect = (
            RuntimeError("API unavailable")
        )

        with pytest.raises(RuntimeError):
            discover_argocd_inventory()


def test_incomplete_inventory():
    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:

        custom = client.return_value.CustomObjectsApi.return_value

        custom.list_cluster_custom_object.side_effect = [
            {
                "items": [],
                "metadata": {"continue": "next-page"},
            },
            {"items": []},
        ]

        with pytest.raises(
            ValueError,
            match="Incomplete",
        ):
            discover_argocd_inventory()
