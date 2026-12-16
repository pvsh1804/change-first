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

from app.skills.manifestwork_resolver import (
    inspect_manifestwork_inventory,
    inspect_manifestworks,
    classify_manifestwork,
)


CLUSTER = "ocm-managed"

IDENTITY = ResourceIdentity(
    group="",
    kind="ConfigMap",
    name="monitoring-config",
    namespace="change-test",
)


def configmap(retention="30d"):
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {
            "name": "monitoring-config",
            "namespace": "change-test",
        },
        "data": {
            "config.yaml":
                f"retention: {retention}\n"
                "managed_by: argocd\n",
        },
    }


def make_work(strategy=None, retention="90d"):
    work = {
        "metadata": {
            "name": "monitoring-work",
            "namespace": CLUSTER,
            "generation": 1,
        },
        "spec": {
            "workload": {
                "manifests": [configmap(retention)]
            }
        },
        "status": {
            "conditions": [
                {
                    "type": "Applied",
                    "status": "True",
                    "observedGeneration": 1,
                },
                {
                    "type": "Available",
                    "status": "True",
                    "observedGeneration": 1,
                },
            ]
        },
    }

    if strategy is not None:
        work["spec"]["manifestConfigs"] = [{
            "resourceIdentifier": {
                "group": "",
                "resource": "configmaps",
                "name": "monitoring-config",
                "namespace": "change-test",
            },
            "updateStrategy": {
                "type": strategy
            },
        }]

    return work


@pytest.fixture
def change():
    return ResourceChange(
        identity=IDENTITY,
        operation="MODIFIED",
        path="workloads/monitoring-config.yaml",
        before=configmap("15d"),
        after=configmap("30d"),
    )


def inspect(work):
    return inspect_manifestwork_inventory(
        IDENTITY,
        CLUSTER,
        {"items": [work]},
    )


def classify(change, work):
    result = inspect(work)
    assert len(result.findings) == 1

    return classify_manifestwork(
        change,
        result.findings[0],
    )


def test_empty_inventory():
    result = inspect_manifestwork_inventory(
        IDENTITY,
        CLUSTER,
        {"items": []},
    )

    assert result.complete
    assert result.findings == []


def test_default_update_strategy():
    result = inspect(make_work())

    assert result.complete
    assert result.inspected_works == 1
    assert result.inspected_manifests == 1
    assert result.findings[0].strategy == "Update"


def test_delivery_conditions():
    evidence = inspect(make_work()).findings[0]

    assert evidence.applied
    assert evidence.available


def test_stale_generation():
    work = make_work()
    work["metadata"]["generation"] = 2

    evidence = inspect(work).findings[0]

    assert not evidence.applied
    assert not evidence.available


def test_update_conflict(change):
    result = classify(change, make_work())

    assert result.classification == C.POTENTIAL_CONFLICT
    assert result.controller_type == "OCM_MANIFESTWORK"
    assert result.conflicting_paths == (
        ("data", "config.yaml"),
    )


def test_matching_values(change):
    result = classify(
        change,
        make_work(retention="30d"),
    )

    assert result.classification == C.SHARED_TARGET


@pytest.mark.parametrize(
    "strategy,expected",
    [
        ("CreateOnly", C.SHARED_TARGET),
        ("ReadOnly", C.OBSERVATION_ONLY),
        ("ServerSideApply", C.UNVERIFIED),
        ("Unknown", C.UNVERIFIED),
    ],
)
def test_update_strategies(change, strategy, expected):
    result = classify(change, make_work(strategy))

    assert result.classification == expected


def test_terminating_work(change):
    work = make_work()
    work["metadata"]["deletionTimestamp"] = (
        "2026-12-14T00:00:00Z"
    )

    assert classify(change, work).classification == (
        C.UNVERIFIED
    )


def test_wrong_group():
    work = make_work()

    work["spec"]["workload"]["manifests"][0][
        "apiVersion"
    ] = "example.io/v1"

    assert inspect(work).findings == []


def test_wrong_namespace():
    work = make_work()

    work["spec"]["workload"]["manifests"][0][
        "metadata"
    ]["namespace"] = "other"

    assert inspect(work).findings == []


def test_missing_namespace():
    work = make_work()

    work["spec"]["workload"]["manifests"][0][
        "metadata"
    ].pop("namespace")

    assert not inspect(work).complete


def test_unrelated_strategy():
    work = make_work("ReadOnly")

    work["spec"]["manifestConfigs"][0][
        "resourceIdentifier"
    ]["name"] = "other-config"

    assert inspect(work).findings[0].strategy == "Update"


def test_duplicate_strategy():
    work = make_work("Update")

    work["spec"]["manifestConfigs"].append(
        deepcopy(work["spec"]["manifestConfigs"][0])
    )

    result = inspect(work)

    assert not result.complete
    assert result.findings[0].strategy == "Unknown"


def test_incomplete_inventory():
    result = inspect_manifestwork_inventory(
        IDENTITY,
        CLUSTER,
        {
            "metadata": {"continue": "next-page"},
            "items": [],
        },
    )

    assert not result.complete


def test_malformed_inventory():
    result = inspect_manifestwork_inventory(
        IDENTITY,
        CLUSTER,
        {"items": None},
    )

    assert not result.complete


def test_api_failure():
    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:
        client.side_effect = RuntimeError(
            "sensitive-error-content"
        )

        result = inspect_manifestworks(
            IDENTITY,
            CLUSTER,
        )

    assert not result.complete
    assert "sensitive-error-content" not in repr(result)


def test_values_hidden(change):
    work = make_work()

    assert "retention: 90d" not in repr(inspect(work))
    assert "retention: 90d" not in repr(
        classify(change, work)
    )


def test_input_not_modified(change):
    work = make_work()
    original = deepcopy(work)

    classify(change, work)

    assert work == original


def test_live_api_interface():
    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:

        custom = (
            client.return_value.CustomObjectsApi.return_value
        )

        custom.list_namespaced_custom_object.return_value = {
            "items": [make_work()]
        }

        result = inspect_manifestworks(
            IDENTITY,
            CLUSTER,
        )

        custom.list_namespaced_custom_object.assert_called_once_with(
            group="work.open-cluster-management.io",
            version="v1",
            namespace=CLUSTER,
            plural="manifestworks",
            _request_timeout=15,
        )

    assert result.complete
    assert len(result.findings) == 1
