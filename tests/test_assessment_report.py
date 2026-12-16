import json
from copy import deepcopy

import pytest

from app.skills.assessment_pipeline import PRAssessment

from app.skills.resource_changes import ResourceIdentity

from app.skills.risk_assessment import (
    ResourceRiskAssessment,
    RiskLevel,
)

from app.skills.state_comparison import ComparisonStatus

from app.skills.controller_evidence import (
    ControllerFinding,
    ControllerClassification,
)

from app.skills.assessment_report import (
    assessment_to_dict,
    assessment_to_json,
    render_assessment_markdown,
)


@pytest.fixture
def assessment():

    return PRAssessment(
        repo="example/gitops",
        pr_number=2,
        base_sha="a" * 40,
        head_sha="b" * 40,
        resources=[
            ResourceRiskAssessment(
                identity=ResourceIdentity(
                    group="",
                    kind="ConfigMap",
                    name="monitoring-config",
                    namespace="change-test",
                ),
                cluster="ocm-managed",
                risk_level=RiskLevel.LOW,
                complete=True,
                comparison_status=(
                    ComparisonStatus.EXPECTED_UPDATE
                ),
                controller_findings=[
                    ControllerFinding(
                        controller_type="ARGOCD",
                        name="monitoring-config-app",
                        namespace="argocd",
                        cluster="ocm-managed",
                        classification=(
                            ControllerClassification
                            .EXPECTED_CONTROLLER
                        ),
                        reason="Expected controller",
                    )
                ],
                reasons=["Expected GitOps update"],
            )
        ],
    )


def test_serialized_risk(assessment):

    data = assessment_to_dict(assessment)

    assert data["risk_level"] == "LOW"
    assert data["complete"] is True
    assert data["schema_version"] == 1


def test_serialized_identity(assessment):

    data = assessment_to_dict(assessment)

    identity = data["resources"][0]["identity"]

    assert identity["kind"] == "ConfigMap"
    assert identity["name"] == "monitoring-config"


def test_json_roundtrip(assessment):

    assert json.loads(
        assessment_to_json(assessment)
    ) == assessment_to_dict(assessment)


def test_markdown_report(assessment):

    report = render_assessment_markdown(assessment)

    assert "LOW" in report
    assert "EXPECTED_UPDATE" in report
    assert "EXPECTED_CONTROLLER" in report
    assert "monitoring-config-app" in report


def test_unverified_report(assessment):

    assessment.uncertainties.append(
        "Inventory unavailable"
    )

    report = render_assessment_markdown(assessment)

    assert "UNVERIFIED" in report
    assert "Inventory unavailable" in report


def test_high_with_incomplete_evidence(assessment):

    assessment.resources[0].risk_level = (
        RiskLevel.HIGH
    )

    assessment.resources[0].complete = False

    data = assessment_to_dict(assessment)

    assert data["risk_level"] == "HIGH"
    assert data["complete"] is False


def test_conflicting_paths(assessment):

    assessment.resources[0].conflicting_paths = (
        ("data", "config.yaml"),
    )

    data = assessment_to_dict(assessment)

    assert data["resources"][0]["conflicting_paths"] == [
        ["data", "config.yaml"]
    ]


def test_empty_assessment(assessment):

    assessment.resources = []

    data = assessment_to_dict(assessment)

    assert data["risk_level"] == "UNVERIFIED"
    assert data["complete"] is False


def test_no_raw_manifest_serialization(assessment):

    resource = assessment.resources[0]

    resource.desired_object = {
        "data": {"password": "sensitive-test-value"}
    }

    resource.live_object = {
        "data": {"token": "another-sensitive-value"}
    }

    for output in [
        assessment_to_json(assessment),
        render_assessment_markdown(assessment),
    ]:

        assert "sensitive-test-value" not in output
        assert "another-sensitive-value" not in output


def test_markdown_escaping(assessment):

    assessment.uncertainties.append(
        "<script>alert(1)</script> @everyone"
    )

    report = render_assessment_markdown(assessment)

    assert "<script>" not in report
    assert "@everyone" not in report


def test_input_not_modified(assessment):

    original = deepcopy(assessment)

    assessment_to_json(assessment)

    render_assessment_markdown(assessment)

    assert assessment == original


def test_scope_disclaimer(assessment):

    report = render_assessment_markdown(assessment)

    assert "operational impact" in report
    assert "deployment safety" in report
