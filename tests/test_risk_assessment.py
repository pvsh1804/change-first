from copy import deepcopy

import pytest

from app.skills.resource_changes import ResourceIdentity

from app.skills.controller_evidence import (
    ControllerClassification as C,
    ControllerFinding,
)

from app.skills.state_comparison import (
    ComparisonResult,
    ComparisonStatus as S,
)

from app.skills.risk_assessment import (
    RiskLevel as R,
    assess_resource_risk,
)


CLUSTER = "ocm-managed"

IDENTITY = ResourceIdentity(
    group="",
    kind="ConfigMap",
    name="monitoring-config",
    namespace="change-test",
)


def controller(
    classification=C.EXPECTED_CONTROLLER,
    controller_type="ARGOCD",
    name="monitoring-config-app",
    cluster=CLUSTER,
    paths=(),
):
    return ControllerFinding(
        controller_type=controller_type,
        name=name,
        namespace="change-test",
        cluster=cluster,
        classification=classification,
        reason="Test controller evidence",
        conflicting_paths=paths,
    )


def assess(
    status=S.EXPECTED_UPDATE,
    findings=None,
    policy_complete=True,
    manifestwork_complete=True,
    argocd_complete=True,
    identity=IDENTITY,
    cluster=CLUSTER,
):
    if findings is None:
        findings = [controller()]

    return assess_resource_risk(
        identity,
        cluster,
        ComparisonResult(
            status=status,
            reason="Test comparison",
        ),
        findings,
        policy_complete=policy_complete,
        manifestwork_complete=manifestwork_complete,
        argocd_complete=argocd_complete,
    )


def test_expected_update():
    result = assess()

    assert result.risk_level == R.LOW
    assert result.complete


def test_already_applied():
    assert assess(
        status=S.ALREADY_APPLIED
    ).risk_level == R.LOW


def test_no_content_change():
    assert assess(
        status=S.NO_CONTENT_CHANGE
    ).risk_level == R.LOW


@pytest.mark.parametrize(
    "status",
    [
        S.DIVERGED,
        S.PARTIALLY_APPLIED,
        S.EXISTING_RESOURCE,
        S.RESOURCE_ABSENT,
    ],
)
def test_unexpected_live_state(status):
    result = assess(status=status)

    assert result.risk_level == R.MEDIUM
    assert result.complete


@pytest.mark.parametrize(
    "status",
    [
        S.EXPECTED_CREATION,
        S.EXPECTED_DELETION,
        S.ALREADY_ABSENT,
        S.UNVERIFIED,
    ],
)
def test_unsupported_comparison(status):
    result = assess(status=status)

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete


def test_policy_conflict():
    result = assess(findings=[
        controller(),
        controller(
            C.POTENTIAL_CONFLICT,
            "OCM_POLICY",
            paths=(("data", "config.yaml"),),
        ),
    ])

    assert result.risk_level == R.HIGH
    assert result.complete
    assert result.conflicting_paths == (
        ("data", "config.yaml"),
    )


def test_manifestwork_conflict():
    result = assess(findings=[
        controller(),
        controller(
            C.POTENTIAL_CONFLICT,
            "OCM_MANIFESTWORK",
        ),
    ])

    assert result.risk_level == R.HIGH


def test_conflict_with_incomplete_evidence():
    result = assess(
        findings=[
            controller(),
            controller(
                C.POTENTIAL_CONFLICT,
                "OCM_POLICY",
            ),
        ],
        manifestwork_complete=False,
    )

    assert result.risk_level == R.HIGH
    assert not result.complete


def test_compatible_policy():
    result = assess(findings=[
        controller(),
        controller(
            C.COMPATIBLE_ENFORCEMENT,
            "OCM_POLICY",
        ),
    ])

    assert result.risk_level == R.LOW


def test_observation_only():
    result = assess(findings=[
        controller(),
        controller(
            C.OBSERVATION_ONLY,
            "OCM_POLICY",
        ),
    ])

    assert result.risk_level == R.LOW


def test_inactive_controller():
    result = assess(findings=[
        controller(),
        controller(
            C.INACTIVE,
            "OCM_POLICY",
        ),
    ])

    assert result.risk_level == R.LOW


def test_shared_argocd_target():
    result = assess(findings=[
        controller(),
        controller(
            C.SHARED_TARGET,
            name="second-app",
        ),
    ])

    assert result.risk_level == R.MEDIUM


def test_shared_manifestwork():
    result = assess(findings=[
        controller(),
        controller(
            C.SHARED_TARGET,
            "OCM_MANIFESTWORK",
        ),
    ])

    assert result.risk_level == R.MEDIUM


def test_multiple_expected_controllers():
    result = assess(findings=[
        controller(),
        controller(name="second-app"),
    ])

    assert result.risk_level == R.MEDIUM


def test_no_expected_controller():
    result = assess(findings=[])

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete


def test_unverified_controller():
    result = assess(findings=[
        controller(),
        controller(C.UNVERIFIED, "OCM_POLICY"),
    ])

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete


@pytest.mark.parametrize(
    "inspection",
    [
        "policy_complete",
        "manifestwork_complete",
        "argocd_complete",
    ],
)
def test_incomplete_inspection(inspection):
    result = assess(**{inspection: False})

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete


def test_medium_with_incomplete_evidence():
    result = assess(
        status=S.DIVERGED,
        policy_complete=False,
    )

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete
    assert any(
        "DIVERGED" in reason
        for reason in result.reasons
    )


def test_wrong_cluster_evidence():
    result = assess(findings=[
        controller(),
        controller(
            C.POTENTIAL_CONFLICT,
            "OCM_POLICY",
            cluster="other-cluster",
        ),
    ])

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete


def test_unsupported_resource():
    identity = ResourceIdentity(
        group="apps",
        kind="Deployment",
        name="example",
        namespace="default",
    )

    result = assess(identity=identity)

    assert result.risk_level == R.UNVERIFIED


def test_duplicate_conflicting_paths():
    path = ("data", "config.yaml")

    result = assess(findings=[
        controller(),
        controller(
            C.POTENTIAL_CONFLICT,
            "OCM_POLICY",
            paths=(path,),
        ),
        controller(
            C.POTENTIAL_CONFLICT,
            "OCM_MANIFESTWORK",
            paths=(path,),
        ),
    ])

    assert result.conflicting_paths == (path,)


def test_inputs_not_modified():
    findings = [controller()]
    original = deepcopy(findings)

    assess(findings=findings)

    assert findings == original
