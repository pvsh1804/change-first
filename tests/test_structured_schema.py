from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.github.models import (
    PRContext,
    ManifestChange,
)

from app.skills.assessment_pipeline import PRAssessment

from app.skills.resource_changes import ResourceIdentity

from app.skills.schema_validator import SchemaFinding

from app.skills.structured_schema import (
    assess_pr_schema,
    aggregate_risk,
    SchemaStatus as S,
)

from app.skills.risk_assessment import RiskLevel as R


MODULE = "app.skills.structured_schema"

BASE = """
apiVersion: v1
kind: ConfigMap
metadata:
  name: monitoring-config
  namespace: change-test
data:
  retention: 15d
"""

HEAD = BASE.replace("15d", "30d")


@pytest.fixture
def ctx():

    return PRContext(
        repo_full_name="example/gitops",
        pr_number=2,
        pr_url="",
        comments_url="",
        title="Update retention",
        body=None,
        author="test",
        base_branch="main",
        head_branch="feature",
        additions=1,
        deletions=1,
        changed_files=1,
        draft=False,
        diff="",
        base_sha="a" * 40,
        head_sha="b" * 40,
        manifest_changes=[
            ManifestChange(
                path="workloads/config.yaml",
                status="modified",
                base_content=BASE,
                head_content=HEAD,
            )
        ],
        manifests_loaded=True,
    )


@pytest.fixture
def assessment(ctx):

    return PRAssessment(
        repo=ctx.repo_full_name,
        pr_number=ctx.pr_number,
        base_sha=ctx.base_sha,
        head_sha=ctx.head_sha,
        resources=[
            SimpleNamespace(
                identity=ResourceIdentity(
                    group="",
                    kind="ConfigMap",
                    name="monitoring-config",
                    namespace="change-test",
                ),
                cluster="ocm-managed",
            )
        ],
    )


def finding(valid=True, errors=None, note=""):

    return SchemaFinding(
        kind="ConfigMap",
        name="monitoring-config",
        api_version="v1",
        source="GitOps proposed manifest",
        valid=valid,
        errors=errors or [],
        note=note,
    )


@pytest.fixture
def validator():

    with patch(
        MODULE + "._validate_managed_resource",
        return_value=finding(),
    ) as mock:
        yield mock


def test_valid(ctx, assessment, validator):

    result = assess_pr_schema(ctx, assessment)

    assert result.complete
    assert result.risk_level == R.LOW
    assert result.findings[0].status == S.VALID


def test_complete_manifest_used(
    ctx, assessment, validator
):

    assess_pr_schema(ctx, assessment)

    doc, source, cluster, cache = (
        validator.call_args.args
    )

    assert doc["apiVersion"] == "v1"
    assert doc["kind"] == "ConfigMap"
    assert doc["data"]["retention"] == "30d"
    assert cluster == "ocm-managed"


def test_invalid(ctx, assessment, validator):

    validator.return_value = finding(
        valid=False,
        errors=["Invalid field type"],
    )

    result = assess_pr_schema(ctx, assessment)

    assert result.complete
    assert result.risk_level == R.HIGH
    assert result.findings[0].error_count == 1


def test_unavailable(ctx, assessment, validator):

    validator.return_value = finding(
        valid=False,
        note="Schema unavailable",
    )

    result = assess_pr_schema(ctx, assessment)

    assert not result.complete
    assert result.risk_level == R.UNVERIFIED


def test_valid_with_skip_note(
    ctx, assessment, validator
):

    validator.return_value = finding(
        valid=True,
        note="Validation skipped",
    )

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.UNVERIFIED


def test_exception(ctx, assessment, validator):

    validator.side_effect = RuntimeError(
        "sensitive-test-value"
    )

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.UNVERIFIED
    assert "sensitive-test-value" not in repr(result)


def test_raw_error_not_exposed(
    ctx, assessment, validator
):

    validator.return_value = finding(
        valid=False,
        errors=["secret-value-123 is invalid"],
    )

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.HIGH
    assert "secret-value-123" not in repr(result)


def test_missing_manifests(
    ctx, assessment, validator
):

    ctx.manifests_loaded = False

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.UNVERIFIED
    validator.assert_not_called()


def test_wrong_revision(
    ctx, assessment, validator
):

    assessment.head_sha = "c" * 40

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.UNVERIFIED
    validator.assert_not_called()


def test_no_resources(
    ctx, assessment, validator
):

    assessment.resources = []

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.UNVERIFIED
    validator.assert_not_called()


def test_incomplete_coverage(
    ctx, assessment, validator
):

    assessment.uncertainties.append(
        "Unresolved destination"
    )

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete


def test_high_preserved_with_incomplete_coverage(
    ctx, assessment, validator
):

    assessment.uncertainties.append(
        "Unresolved destination"
    )

    validator.return_value = finding(
        valid=False,
        errors=["Invalid configuration"],
    )

    result = assess_pr_schema(ctx, assessment)

    assert result.risk_level == R.HIGH
    assert not result.complete


def test_duplicate_destination(
    ctx, assessment, validator
):

    assessment.resources *= 2

    result = assess_pr_schema(ctx, assessment)

    assert len(result.findings) == 1
    validator.assert_called_once()


def test_multiple_clusters(
    ctx, assessment, validator
):

    assessment.resources.append(
        SimpleNamespace(
            identity=assessment.resources[0].identity,
            cluster="second-cluster",
        )
    )

    result = assess_pr_schema(ctx, assessment)

    assert len(result.findings) == 2
    assert result.risk_level == R.LOW
    assert validator.call_count == 2


@pytest.mark.parametrize(
    "controller,schema,expected",
    [
        (R.LOW, R.LOW, R.LOW),
        (R.MEDIUM, R.LOW, R.MEDIUM),
        (R.LOW, R.HIGH, R.HIGH),
        (R.HIGH, R.LOW, R.HIGH),
        (R.LOW, R.UNVERIFIED, R.UNVERIFIED),
        (R.MEDIUM, R.UNVERIFIED, R.UNVERIFIED),
        (R.HIGH, R.UNVERIFIED, R.HIGH),
        (R.UNVERIFIED, R.HIGH, R.HIGH),
    ],
)
def test_aggregate_risk(
    controller, schema, expected
):

    assert aggregate_risk(
        controller, schema
    ) == expected
