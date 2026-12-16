from copy import deepcopy
from dataclasses import replace

import pytest

from app.skills.controller_evidence import (
    ControllerClassification as C,
    PolicyEvidence,
)

from app.skills.controller_compatibility import (
    classify_policy_compatibility,
)

from app.skills.resource_changes import (
    ResourceChange,
    ResourceIdentity,
)


def configmap(retention="30d", manager="argocd"):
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
                f"managed_by: {manager}\n",
        },
    }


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
        before=configmap("15d"),
        after=configmap("30d"),
    )


@pytest.fixture
def evidence():
    return PolicyEvidence(
        name="policy-monitoring-config",
        namespace="change-test",
        configuration_policy="monitoring-config-policy",
        remediation_action="enforce",
        compliance_type="musthave",
        clusters=("ocm-managed",),
        desired_object=configmap("90d", "ocm"),
    )


def classify(change, evidence):
    return classify_policy_compatibility(
        change,
        evidence,
        "ocm-managed",
    )


def test_incompatible_values(change, evidence):
    result = classify(change, evidence)

    assert result.classification == C.POTENTIAL_CONFLICT
    assert result.conflicting_paths == (
        ("data", "config.yaml"),
    )


def test_compatible_values(change, evidence):
    evidence.desired_object = deepcopy(change.after)

    result = classify(change, evidence)

    assert result.classification == C.COMPATIBLE_ENFORCEMENT
    assert not result.conflicting_paths


def test_inform_policy(change, evidence):
    evidence.remediation_action = "inform"

    assert classify(change, evidence).classification == (
        C.OBSERVATION_ONLY
    )


def test_unknown_remediation(change, evidence):
    evidence.remediation_action = "unknown"

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_other_cluster(change, evidence):
    evidence.clusters = ("other-cluster",)

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_wrong_api_group(change, evidence):
    evidence.desired_object["apiVersion"] = "example.io/v1"

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_wrong_namespace(change, evidence):
    evidence.desired_object["metadata"]["namespace"] = "other"

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_missing_required_key(change, evidence):
    evidence.desired_object["data"] = {
        "other-key": "required",
    }

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_extra_proposed_key(change, evidence):
    evidence.desired_object = deepcopy(change.after)
    change.after["data"]["extra"] = "allowed"

    assert classify(change, evidence).classification == (
        C.COMPATIBLE_ENFORCEMENT
    )


def test_dynamic_template(change, evidence):
    evidence.desired_object["data"]["config.yaml"] = (
        "{{ fromConfigMap }}"
    )

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


@pytest.mark.parametrize(
    "compliance",
    ["mustonlyhave", "mustnothave", "unknown"],
)
def test_unsupported_compliance(change, evidence, compliance):
    evidence.compliance_type = compliance

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_removed_resource(change, evidence):
    removed = replace(
        change,
        operation="REMOVED",
        after=None,
    )

    assert classify(removed, evidence).classification == (
        C.UNVERIFIED
    )


def test_unsupported_metadata(change, evidence):
    evidence.desired_object["metadata"]["labels"] = {
        "managed": "true",
    }

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_no_explicit_values(change, evidence):
    evidence.desired_object.pop("data")

    assert classify(change, evidence).classification == (
        C.SHARED_TARGET
    )


def test_invalid_data_value(change, evidence):
    evidence.desired_object["data"]["config.yaml"] = 90

    assert classify(change, evidence).classification == (
        C.UNVERIFIED
    )


def test_binary_data_conflict(change, evidence):
    evidence.desired_object = deepcopy(change.after)

    evidence.desired_object["binaryData"] = {
        "payload": "YQ==",
    }

    change.after["binaryData"] = {
        "payload": "Yg==",
    }

    result = classify(change, evidence)

    assert result.classification == C.POTENTIAL_CONFLICT
    assert result.conflicting_paths == (
        ("binaryData", "payload"),
    )


def test_values_not_exposed(change, evidence):
    result = classify(change, evidence)

    assert "retention: 90d" not in repr(result)
    assert "retention: 30d" not in repr(result)


def test_inputs_not_modified(change, evidence):
    original_change = deepcopy(change)
    original_evidence = deepcopy(evidence)

    classify(change, evidence)

    assert change == original_change
    assert evidence == original_evidence
