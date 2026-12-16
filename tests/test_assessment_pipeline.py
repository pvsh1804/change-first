from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.github.models import (
    PRContext,
    ManifestChange,
)

from app.skills.controller_evidence import (
    ControllerClassification as C,
    ControllerFinding,
    PolicyInspection,
    PolicyEvidence,
)

from app.skills.manifestwork_resolver import (
    ManifestWorkInspection,
)

from app.skills.argocd_controller import (
    ArgoControllerInspection,
)

from app.skills.state_comparison import (
    ComparisonResult,
    ComparisonStatus as S,
)

from app.skills.risk_assessment import (
    RiskLevel as R,
)

from app.skills.assessment_pipeline import (
    assess_pr_resources,
)


MODULE = "app.skills.assessment_pipeline"

CLUSTER = "ocm-managed"

BASE_MANIFEST = """
apiVersion: v1
kind: ConfigMap
metadata:
  name: monitoring-config
  namespace: change-test
data:
  retention: 15d
"""

HEAD_MANIFEST = BASE_MANIFEST.replace(
    "15d", "30d"
)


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
                base_content=BASE_MANIFEST,
                head_content=HEAD_MANIFEST,
            )
        ],
        manifests_loaded=True,
    )


def expected_controller(cluster=CLUSTER):
    return ControllerFinding(
        controller_type="ARGOCD",
        name="monitoring-config-app",
        namespace="argocd",
        cluster=cluster,
        classification=C.EXPECTED_CONTROLLER,
        reason="Expected controller",
    )


@pytest.fixture
def services():
    with (
        patch(
            MODULE + ".discover_argocd_inventory",
            return_value=([], []),
        ) as inventory,
        patch(
            MODULE + ".resolve_argocd_destinations",
            return_value=[
                SimpleNamespace(
                    status="RESOLVED",
                    cluster=CLUSTER,
                )
            ],
        ) as destinations,
        patch(
            MODULE + ".fetch_live_resource",
            return_value=SimpleNamespace(
                cluster=CLUSTER
            ),
        ) as live,
        patch(
            MODULE + ".compare_resource_states",
            return_value=ComparisonResult(
                status=S.EXPECTED_UPDATE,
                reason="Expected update",
            ),
        ) as comparison,
        patch(
            MODULE + ".inspect_configpolicy_targets",
            return_value=PolicyInspection(),
        ) as policy,
        patch(
            MODULE + ".inspect_manifestworks",
            return_value=ManifestWorkInspection(),
        ) as work,
        patch(
            MODULE + ".inspect_argocd_inventory",
            return_value=ArgoControllerInspection(
                findings=[expected_controller()]
            ),
        ) as argo,
    ):
        yield SimpleNamespace(
            inventory=inventory,
            destinations=destinations,
            live=live,
            comparison=comparison,
            policy=policy,
            work=work,
            argo=argo,
        )


def test_expected_update(ctx, services):
    result = assess_pr_resources(ctx)

    assert result.risk_level == R.LOW
    assert result.complete
    assert len(result.resources) == 1

    services.inventory.assert_called_once()
    services.live.assert_called_once()
    services.policy.assert_called_once()
    services.work.assert_called_once()
    services.argo.assert_called_once()


def test_manifests_unavailable(ctx, services):
    ctx.manifests_loaded = False

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete

    services.inventory.assert_not_called()


def test_missing_commit(ctx, services):
    ctx.base_sha = ""

    assert (
        assess_pr_resources(ctx).risk_level
        == R.UNVERIFIED
    )


def test_empty_changes(ctx, services):
    ctx.manifest_changes = []

    result = assess_pr_resources(ctx)

    assert not result.complete
    assert result.risk_level == R.UNVERIFIED


def test_inventory_failure(ctx, services):
    services.inventory.side_effect = RuntimeError(
        "sensitive-api-error"
    )

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED
    assert "sensitive-api-error" not in repr(result)


def test_no_destination(ctx, services):
    services.destinations.return_value = []

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED

    services.live.assert_not_called()


def test_unresolved_destination(ctx, services):
    services.destinations.return_value.append(
        SimpleNamespace(
            status="UNRESOLVED",
            cluster=None,
        )
    )

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED
    assert len(result.resources) == 1


def test_live_failure(ctx, services):
    services.live.side_effect = RuntimeError()

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED

    services.policy.assert_called_once()
    services.work.assert_called_once()


@pytest.mark.parametrize(
    "inspection",
    ["policy", "work", "argo"],
)
def test_inspection_failure(
    ctx, services, inspection
):
    getattr(
        services, inspection
    ).side_effect = RuntimeError()

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED
    assert not result.complete


def test_live_divergence(ctx, services):
    services.comparison.return_value = (
        ComparisonResult(
            status=S.DIVERGED,
            reason="Live state differs",
        )
    )

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.MEDIUM


def test_policy_conflict(ctx, services):
    services.policy.return_value = PolicyInspection(
        findings=[
            PolicyEvidence(
                name="monitoring-policy",
                namespace="change-test",
                configuration_policy="config-policy",
                remediation_action="enforce",
                compliance_type="musthave",
                clusters=(CLUSTER,),
                desired_object={
                    "apiVersion": "v1",
                    "kind": "ConfigMap",
                    "metadata": {
                        "name": "monitoring-config",
                        "namespace": "change-test",
                    },
                    "data": {
                        "retention": "90d"
                    },
                },
            )
        ]
    )

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.HIGH
    assert result.complete

    assert result.resources[0].conflicting_paths == (
        ("data", "retention"),
    )


def test_high_preserved_with_failure(ctx, services):
    services.argo.return_value.findings.append(
        ControllerFinding(
            controller_type="OCM_POLICY",
            name="conflicting-policy",
            namespace="change-test",
            cluster=CLUSTER,
            classification=C.POTENTIAL_CONFLICT,
            reason="Explicit conflict",
        )
    )

    services.work.side_effect = RuntimeError()

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.HIGH
    assert not result.complete


def test_duplicate_destination(ctx, services):
    services.destinations.return_value *= 2

    result = assess_pr_resources(ctx)

    assert len(result.resources) == 1
    services.live.assert_called_once()


def test_multiple_clusters(ctx, services):
    services.destinations.return_value.append(
        SimpleNamespace(
            status="RESOLVED",
            cluster="second-cluster",
        )
    )

    services.live.side_effect = (
        lambda cluster, identity:
        SimpleNamespace(cluster=cluster)
    )

    services.argo.side_effect = (
        lambda change, cluster, *args:
        ArgoControllerInspection(
            findings=[
                expected_controller(cluster)
            ]
        )
    )

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.LOW
    assert len(result.resources) == 2
    assert services.live.call_count == 2


def test_wrong_live_cluster(ctx, services):
    services.live.return_value.cluster = "other"

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED


def test_unsupported_resource(ctx, services):
    change = ctx.manifest_changes[0]

    change.base_content = (
        BASE_MANIFEST.replace(
            "kind: ConfigMap", "kind: Secret"
        )
    )

    change.head_content = (
        HEAD_MANIFEST.replace(
            "kind: ConfigMap", "kind: Secret"
        )
    )

    result = assess_pr_resources(ctx)

    assert result.risk_level == R.UNVERIFIED
    services.live.assert_not_called()
