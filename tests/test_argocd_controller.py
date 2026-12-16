from copy import deepcopy
from unittest.mock import patch

import pytest

from app.skills.controller_evidence import (
    ControllerClassification as C,
)

from app.skills.resource_changes import (
    ResourceIdentity,
    ResourceChange,
)

from app.skills.argocd_controller import (
    inspect_argocd_inventory,
    inspect_argocd_controllers,
)


REPO = "pvsh1804/ocm-argocd-conflict-test"
CLUSTER = "ocm-managed"
BASE = "a" * 40
SERVER = "https://ocm-managed-control-plane:6443"

CLUSTERS = [{
    "metadata": {"name": CLUSTER},
    "spec": {
        "managedClusterClientConfigs": [
            {"url": SERVER}
        ]
    },
}]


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
        before={},
        after={},
    )


def application(name="monitoring-config-app", repo=REPO):
    source = {
        "repoURL": f"https://github.com/{repo}.git",
        "path": "workloads",
        "targetRevision": "main",
    }

    destination = {
        "server": SERVER,
        "namespace": "change-test",
    }

    return {
        "metadata": {
            "name": name,
            "namespace": "argocd",
        },
        "spec": {
            "source": source,
            "destination": destination,
        },
        "status": {
            "resources": [{
                "kind": "ConfigMap",
                "name": "monitoring-config",
                "namespace": "change-test",
            }],
            "sync": {
                "status": "Synced",
                "revision": BASE,
                "comparedTo": {
                    "source": deepcopy(source),
                    "destination": deepcopy(destination),
                },
            },
            "reconciledAt": "2026-12-14T08:10:01Z",
        },
    }


def inspect(change, apps, clusters=None):
    return inspect_argocd_inventory(
        change,
        CLUSTER,
        REPO,
        "main",
        BASE,
        apps,
        CLUSTERS if clusters is None else clusters,
    )


def test_expected_controller(change):
    result = inspect(change, [application()])

    assert result.complete
    assert len(result.findings) == 1
    assert result.findings[0].classification == (
        C.EXPECTED_CONTROLLER
    )


def test_competing_repository(change):
    result = inspect(change, [
        application(),
        application("other-app", "example/other-repo"),
    ])

    assert result.complete
    assert len(result.findings) == 2

    assert {
        item.classification for item in result.findings
    } == {
        C.EXPECTED_CONTROLLER,
        C.SHARED_TARGET,
    }


def test_same_repository_different_application(change):
    result = inspect(change, [
        application(),
        application("second-app"),
    ])

    assert len(result.findings) == 2

    # Both match the PR source. The aggregate risk engine
    # must separately flag multiple expected controllers.
    assert all(
        item.classification == C.EXPECTED_CONTROLLER
        for item in result.findings
    )


def test_wrong_group(change):
    app = application()
    app["status"]["resources"][0]["group"] = "example.io"

    assert not inspect(change, [app]).findings


def test_wrong_namespace(change):
    app = application()
    app["status"]["resources"][0]["namespace"] = "other"

    assert not inspect(change, [app]).findings


def test_other_cluster(change):
    app = application()

    server = "https://other-cluster:6443"

    app["spec"]["destination"]["server"] = server

    app["status"]["sync"]["comparedTo"][
        "destination"
    ]["server"] = server

    clusters = CLUSTERS + [{
        "metadata": {"name": "other-cluster"},
        "spec": {
            "managedClusterClientConfigs": [
                {"url": server}
            ]
        },
    }]

    result = inspect(change, [app], clusters)

    assert result.complete
    assert not result.findings


def test_unresolved_destination(change):
    result = inspect(change, [application()], [])

    assert not result.complete
    assert result.findings[0].classification == C.UNVERIFIED


def test_ambiguous_destination(change):
    clusters = CLUSTERS + [{
        "metadata": {"name": "duplicate-endpoint"},
        "spec": {
            "managedClusterClientConfigs": [
                {"url": SERVER}
            ]
        },
    }]

    result = inspect(change, [application()], clusters)

    assert not result.complete
    assert result.findings[0].classification == C.UNVERIFIED


def test_stale_source(change):
    app = application()

    app["spec"]["source"]["path"] = "different-path"

    result = inspect(change, [app])

    assert not result.complete
    assert result.findings[0].classification == C.UNVERIFIED


def test_wrong_revision(change):
    app = application()

    app["status"]["sync"]["revision"] = "b" * 40

    result = inspect(change, [app])

    assert result.findings[0].classification == C.UNVERIFIED


def test_out_of_sync(change):
    app = application()

    app["status"]["sync"]["status"] = "OutOfSync"

    result = inspect(change, [app])

    assert result.findings[0].classification == C.UNVERIFIED


def test_terminating_application(change):
    app = application()

    app["metadata"]["deletionTimestamp"] = (
        "2026-12-14T08:00:00Z"
    )

    result = inspect(change, [app])

    assert result.findings[0].classification == C.UNVERIFIED


def test_pruning_resource(change):
    app = application()

    app["status"]["resources"][0]["requiresPruning"] = True

    result = inspect(change, [app])

    assert result.findings[0].classification == C.UNVERIFIED


def test_missing_inventory(change):
    app = application()

    app["status"].pop("resources")

    assert not inspect(change, [app]).complete


def test_missing_reconciliation(change):
    app = application()

    app["status"].pop("reconciledAt")

    assert not inspect(change, [app]).complete


def test_application_conditions(change):
    app = application()

    app["status"]["conditions"] = [
        {"type": "ComparisonError"}
    ]

    assert not inspect(change, [app]).complete


def test_duplicate_application(change):
    app = application()

    result = inspect(change, [app, deepcopy(app)])

    assert not result.complete


def test_duplicate_resource(change):
    app = application()

    app["status"]["resources"].append(
        deepcopy(app["status"]["resources"][0])
    )

    assert not inspect(change, [app]).complete


def test_empty_inventory(change):
    result = inspect(change, [])

    assert result.complete
    assert not result.findings


def test_malformed_application(change):
    assert not inspect(change, [{}]).complete


def test_api_failure(change):
    with patch(
        "app.skills.argocd_controller.discover_argocd_inventory",
        side_effect=RuntimeError("sensitive-api-error"),
    ):
        result = inspect_argocd_controllers(
            change, CLUSTER, REPO, "main", BASE
        )

    assert not result.complete
    assert "sensitive-api-error" not in repr(result)


def test_input_not_modified(change):
    apps = [application()]
    original = deepcopy(apps)

    inspect(change, apps)

    assert apps == original
