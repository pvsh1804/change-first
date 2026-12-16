"""Offline scenario tests for deterministic controller conflicts."""

from pathlib import Path
from copy import deepcopy
from unittest.mock import Mock
import base64
import socket
import ssl

import httpx
import pytest
import yaml

from app.github.models import PRContext, ManifestChange
from app.skills import acm_relationships as rel
from app.skills.assessment_pipeline import assess_pr_resources
from app.skills.assessment_report import assessment_to_dict


FIXTURES = Path(__file__).parent / "fixtures" / "shared_target"

REPO = "example/gitops"
CLUSTER = "ocm-managed"
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40


def load_yaml(name):
    return yaml.safe_load(
        (FIXTURES / name).read_text()
    )


def select_objects(filename, names):
    items = load_yaml(filename)["items"]

    selected = [
        item for item in items
        if item["metadata"]["name"] in names
    ]

    assert len(selected) == len(names)

    return selected


@pytest.fixture(autouse=True)
def block_network(monkeypatch):
    attempts = []

    def denied(*args, **kwargs):
        attempts.append("Unexpected network access")
        raise AssertionError("Live network access is forbidden")

    monkeypatch.setattr(socket.socket, "connect", denied)
    monkeypatch.setattr(socket.socket, "connect_ex", denied)
    monkeypatch.setattr(socket, "getaddrinfo", denied)

    yield

    assert not attempts, attempts


@pytest.fixture
def pr_context():
    return PRContext(
        repo_full_name=REPO,
        pr_number=1,
        pr_url="https://github.com/example/gitops/pull/1",
        comments_url=(
            "https://api.github.com/repos/example/"
            "gitops/issues/1/comments"
        ),
        title="Update monitoring retention",
        body="Increase retention from 15d to 30d",
        author="test-developer",
        base_branch="main",
        head_branch="update-retention",
        additions=1,
        deletions=1,
        changed_files=1,
        draft=False,
        diff="",
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
        manifests_loaded=True,
        manifest_changes=[
            ManifestChange(
                path="workloads/monitoring-config.yaml",
                status="modified",
                base_content=(
                    FIXTURES / "configmap-base.yaml"
                ).read_text(),
                head_content=(
                    FIXTURES / "configmap-head.yaml"
                ).read_text(),
            )
        ],
    )


@pytest.fixture
def offline_environment(monkeypatch):

    errors = []

    def require(condition, message):
        if not condition:
            errors.append(message)
            raise AssertionError(message)

    def configure(
        extra_apps=(),
        policies=(),
        works=(),
        proxy_status=200,
    ):
        applications = select_objects(
            "argocd-applications.yaml",
            ("monitoring-config-app", *extra_apps),
        )

        clusters = load_yaml(
            "managed-clusters.yaml"
        )["items"]

        selected_policies = select_objects(
            "ocm-policies.yaml", policies
        )

        selected_works = select_objects(
            "manifestworks.yaml", works
        )

        bindings = load_yaml(
            "placement-bindings.yaml"
        )["items"]

        decisions = load_yaml(
            "placement-decisions.yaml"
        )["items"]

        calls = []

        api_contracts = {
            "applications": ("argoproj.io", "v1alpha1"),
            "managedclusters": (
                "cluster.open-cluster-management.io", "v1"
            ),
            "policies": (
                "policy.open-cluster-management.io", "v1"
            ),
            "placementbindings": (
                "policy.open-cluster-management.io", "v1"
            ),
            "policysets": (
                "policy.open-cluster-management.io", "v1beta1"
            ),
            "placementdecisions": (
                "cluster.open-cluster-management.io", "v1beta1"
            ),
            "manifestworks": (
                "work.open-cluster-management.io", "v1"
            ),
        }

        def validate_api(kwargs):
            plural = kwargs.get("plural")
            require(
                plural in api_contracts,
                f"Unexpected API resource: {plural}",
            )
            actual = (
                kwargs.get("group"),
                kwargs.get("version"),
            )
            require(
                actual == api_contracts[plural],
                f"Incorrect API contract: {plural}: {actual}",
            )

        def cluster_list(**kwargs):
            validate_api(kwargs)
            require(
                kwargs["plural"] in {
                    "applications", "managedclusters", "policies"
                },
                "Incorrect cluster-scoped API request",
            )
            plural = kwargs["plural"]
            calls.append(("cluster", plural))

            inventories = {
                "applications": applications,
                "managedclusters": clusters,
                "policies": selected_policies,
            }

            if plural not in inventories:
                raise AssertionError(
                    f"Unexpected cluster API: {plural}"
                )

            return {
                "metadata": {},
                "items": deepcopy(inventories[plural]),
            }

        def namespaced_list(**kwargs):
            validate_api(kwargs)

            plural = kwargs["plural"]
            require(
                plural in {
                    "placementbindings", "placementdecisions",
                    "policysets", "manifestworks"
                },
                "Incorrect namespaced API request",
            )

            expected_namespace = (
                CLUSTER if plural == "manifestworks"
                else "policies"
            )
            require(
                kwargs.get("namespace") == expected_namespace,
                f"Incorrect namespace for {plural}",
            )

            if plural == "placementdecisions":
                require(
                    kwargs.get("label_selector") ==
                    "cluster.open-cluster-management.io/"
                    "placement=monitoring-placement",
                    "Incorrect PlacementDecision selector",
                )
            plural = kwargs["plural"]
            namespace = kwargs["namespace"]

            calls.append((namespace, plural))

            inventories = {
                "placementbindings": bindings,
                "placementdecisions": decisions,
                "policysets": [],
                "manifestworks": selected_works,
            }

            if plural not in inventories:
                raise AssertionError(
                    f"Unexpected namespaced API: {plural}"
                )

            items = [
                obj for obj in inventories[plural]
                if obj["metadata"].get("namespace")
                == namespace
            ]

            return {
                "metadata": {},
                "items": deepcopy(items),
            }

        client = Mock()
        custom = client.CustomObjectsApi.return_value

        custom.list_cluster_custom_object.side_effect = (
            cluster_list
        )

        custom.list_namespaced_custom_object.side_effect = (
            namespaced_list
        )

        monkeypatch.setattr(
            rel, "_k8s_client", lambda: client
        )

        monkeypatch.setattr(
            rel,
            "_proxy_base",
            lambda: "https://proxy.example.invalid",
        )

        monkeypatch.setattr(
            rel,
            "_proxy_ssl_context",
            ssl.create_default_context,
        )

        def read_token_secret(**kwargs):
            require(
                kwargs == {
                    "name": "pr-analyzer",
                    "namespace": CLUSTER,
                },
                "Incorrect MSA token Secret request",
            )
            calls.append(("token", CLUSTER))
            return Mock(data={
                "token": base64.b64encode(
                    b"offline-test-token"
                ).decode()
            })

        client.CoreV1Api.return_value.read_namespaced_secret.side_effect = (
            read_token_secret
        )

        def proxy_get(url, **kwargs):
            calls.append(("proxy", url))

            require(
                url == (
                    f"https://proxy.example.invalid/{CLUSTER}"
                    "/api/v1/namespaces/change-test"
                    "/configmaps/monitoring-config"
                ),
                f"Incorrect proxy endpoint: {url}",
            )
            require(
                kwargs.get("follow_redirects") is False,
                "Proxy redirects must be disabled",
            )
            require(
                kwargs.get("trust_env") is False,
                "Proxy environment inheritance must be disabled",
            )
            require(
                kwargs.get("headers", {}).get("Authorization")
                == "Bearer offline-test-token",
                "Incorrect proxy authorization",
            )
            require(
                isinstance(kwargs.get("verify"), ssl.SSLContext),
                "Verified TLS context is required",
            )

            return httpx.Response(
                proxy_status,
                json=load_yaml("configmap-live.yaml")
                if proxy_status == 200 else {},
            )

        monkeypatch.setattr(httpx, "get", proxy_get)

        return calls

    yield configure

    assert not errors, errors


@pytest.mark.parametrize(
    "extra_apps,works,expected_classification,expected_risk",
    [
        pytest.param(
            (),
            (),
            "EXPECTED_CONTROLLER",
            "LOW",
            id="normal-gitops-update",
        ),
        pytest.param(
            ("competing-config-app",),
            (),
            "SHARED_TARGET",
            "MEDIUM",
            id="shared-argocd-target",
        ),
        pytest.param(
            (),
            ("conflicting-monitoring-work",),
            "POTENTIAL_CONFLICT",
            "HIGH",
            id="conflicting-manifestwork",
        ),
    ],
)
def test_controller_conflict_scenario(
    pr_context,
    offline_environment,
    extra_apps,
    works,
    expected_classification,
    expected_risk,
):
    calls = offline_environment(
        extra_apps=extra_apps,
        works=works,
    )

    assessment = assess_pr_resources(pr_context)
    report = assessment_to_dict(assessment)

    assert assessment.complete, report
    assert assessment.risk_level.value == expected_risk, report

    assert len(report["resources"]) == 1

    resource = report["resources"][0]

    assert resource["cluster"] == CLUSTER

    assert resource["identity"] == {
        "group": "",
        "kind": "ConfigMap",
        "name": "monitoring-config",
        "namespace": "change-test",
    }, report

    assert resource["comparison_status"] == (
        "EXPECTED_UPDATE"
    ), report

    expected_controllers = [
        controller
        for controller in resource["controllers"]
        if controller["classification"] == "EXPECTED_CONTROLLER"
    ]

    assert len(expected_controllers) == 1, report
    assert expected_controllers[0]["name"] == (
        "monitoring-config-app"
    ), report
    assert expected_controllers[0]["namespace"] == "argocd"
    assert expected_controllers[0]["cluster"] == CLUSTER
    assert expected_controllers[0]["controller_type"] == "ARGOCD"

    assert all(
        controller["cluster"] == CLUSTER
        for controller in resource["controllers"]
    ), report

    if resource["risk_level"] == "HIGH":
        assert resource["conflicting_paths"] == [
            ["data", "retention"]
        ], report

        conflicts = [
            controller
            for controller in resource["controllers"]
            if controller["classification"] == "POTENTIAL_CONFLICT"
        ]

        assert len(conflicts) == 1, report
        assert conflicts[0]["conflicting_paths"] == [
            ["data", "retention"]
        ], report

        assert conflicts[0]["name"] in {
            "conflicting-policy",
            "conflicting-monitoring-work",
        }, report
    else:
        assert not resource["conflicting_paths"], report

    classifications = {
        controller["classification"]
        for controller in resource["controllers"]
    }

    assert expected_classification in classifications, report

    assert "EXPECTED_CONTROLLER" in classifications

    assert ("cluster", "applications") in calls
    assert ("cluster", "managedclusters") in calls
    assert ("cluster", "policies") in calls
    assert (CLUSTER, "manifestworks") in calls
    assert any(call[0] == "proxy" for call in calls)


@pytest.mark.parametrize(
    "policies,works,classification,risk",
    [
        pytest.param(
            ("shared-target-policy",),
            (),
            "SHARED_TARGET",
            "MEDIUM",
            id="policy-shared-target",
        ),
        pytest.param(
            ("conflicting-policy",),
            (),
            "POTENTIAL_CONFLICT",
            "HIGH",
            id="policy-conflicting-retention",
        ),
        pytest.param(
            ("compatible-policy",),
            (),
            "COMPATIBLE_ENFORCEMENT",
            "LOW",
            id="policy-compatible-retention",
        ),
        pytest.param(
            ("inform-policy",),
            (),
            "OBSERVATION_ONLY",
            "LOW",
            id="policy-inform-mode",
        ),
        pytest.param(
            ("disabled-policy",),
            (),
            None,
            "LOW",
            id="policy-disabled",
        ),
        pytest.param(
            (),
            ("shared-monitoring-work",),
            "SHARED_TARGET",
            "MEDIUM",
            id="manifestwork-shared-target",
        ),
        pytest.param(
            (),
            ("create-only-monitoring-work",),
            "SHARED_TARGET",
            "MEDIUM",
            id="manifestwork-create-only",
        ),
    ],
)
def test_ocm_controller_scenario(
    pr_context,
    offline_environment,
    policies,
    works,
    classification,
    risk,
):
    offline_environment(
        policies=policies,
        works=works,
    )

    assessment = assess_pr_resources(pr_context)
    report = assessment_to_dict(assessment)

    assert assessment.complete, report
    assert assessment.risk_level.value == risk, report
    assert len(report["resources"]) == 1

    resource = report["resources"][0]

    assert resource["cluster"] == CLUSTER

    assert resource["identity"] == {
        "group": "",
        "kind": "ConfigMap",
        "name": "monitoring-config",
        "namespace": "change-test",
    }, report

    assert resource["comparison_status"] == (
        "EXPECTED_UPDATE"
    ), report

    expected_controllers = [
        controller
        for controller in resource["controllers"]
        if controller["classification"] == "EXPECTED_CONTROLLER"
    ]

    assert len(expected_controllers) == 1, report
    assert expected_controllers[0]["name"] == (
        "monitoring-config-app"
    ), report
    assert expected_controllers[0]["namespace"] == "argocd"
    assert expected_controllers[0]["cluster"] == CLUSTER
    assert expected_controllers[0]["controller_type"] == "ARGOCD"

    assert all(
        controller["cluster"] == CLUSTER
        for controller in resource["controllers"]
    ), report

    if resource["risk_level"] == "HIGH":
        assert resource["conflicting_paths"] == [
            ["data", "retention"]
        ], report

        conflicts = [
            controller
            for controller in resource["controllers"]
            if controller["classification"] == "POTENTIAL_CONFLICT"
        ]

        assert len(conflicts) == 1, report
        assert conflicts[0]["conflicting_paths"] == [
            ["data", "retention"]
        ], report

        assert conflicts[0]["name"] in {
            "conflicting-policy",
            "conflicting-monitoring-work",
        }, report
    else:
        assert not resource["conflicting_paths"], report

    classifications = {
        controller["classification"]
        for controller in resource["controllers"]
    }

    if classification is None:
        # Disabled policies are excluded during discovery.
        assert classifications == {
            "EXPECTED_CONTROLLER"
        }, report
        assert len(resource["controllers"]) == 1, report
    else:
        assert classification in classifications, report

    assert "EXPECTED_CONTROLLER" in classifications


@pytest.mark.parametrize(
    "extra_apps,works",
    [
        pytest.param(
            ("secondary-config-app",),
            (),
            id="argocd-different-cluster",
        ),
        pytest.param(
            (),
            ("secondary-monitoring-work",),
            id="manifestwork-different-cluster",
        ),
    ],
)
def test_cross_cluster_isolation(
    pr_context,
    offline_environment,
    extra_apps,
    works,
):
    offline_environment(
        extra_apps=extra_apps,
        works=works,
    )

    assessment = assess_pr_resources(pr_context)
    report = assessment_to_dict(assessment)

    assert assessment.complete, report
    assert assessment.risk_level.value == "LOW", report

    assert len(report["resources"]) == 1

    resource = report["resources"][0]

    assert resource["cluster"] == CLUSTER

    assert resource["identity"] == {
        "group": "",
        "kind": "ConfigMap",
        "name": "monitoring-config",
        "namespace": "change-test",
    }, report

    assert resource["comparison_status"] == (
        "EXPECTED_UPDATE"
    ), report

    expected_controllers = [
        controller
        for controller in resource["controllers"]
        if controller["classification"] == "EXPECTED_CONTROLLER"
    ]

    assert len(expected_controllers) == 1, report
    assert expected_controllers[0]["name"] == (
        "monitoring-config-app"
    ), report
    assert expected_controllers[0]["namespace"] == "argocd"
    assert expected_controllers[0]["cluster"] == CLUSTER
    assert expected_controllers[0]["controller_type"] == "ARGOCD"

    assert all(
        controller["cluster"] == CLUSTER
        for controller in resource["controllers"]
    ), report

    if resource["risk_level"] == "HIGH":
        assert resource["conflicting_paths"] == [
            ["data", "retention"]
        ], report

        conflicts = [
            controller
            for controller in resource["controllers"]
            if controller["classification"] == "POTENTIAL_CONFLICT"
        ]

        assert len(conflicts) == 1, report
        assert conflicts[0]["conflicting_paths"] == [
            ["data", "retention"]
        ], report

        assert conflicts[0]["name"] in {
            "conflicting-policy",
            "conflicting-monitoring-work",
        }, report
    else:
        assert not resource["conflicting_paths"], report

    classifications = {
        controller["classification"]
        for controller in resource["controllers"]
    }

    assert classifications == {
        "EXPECTED_CONTROLLER"
    }, report


@pytest.mark.parametrize(
    "proxy_status",
    [
        pytest.param(401, id="proxy-unauthorized"),
        pytest.param(403, id="proxy-forbidden"),
        pytest.param(404, id="unverified-resource-absence"),
        pytest.param(503, id="proxy-unavailable"),
    ],
)
def test_incomplete_live_evidence(
    pr_context,
    offline_environment,
    proxy_status,
):
    calls = offline_environment(
        proxy_status=proxy_status,
    )

    assessment = assess_pr_resources(pr_context)
    report = assessment_to_dict(assessment)

    assert not assessment.complete, report

    assert assessment.risk_level.value == (
        "UNVERIFIED"
    ), report

    assert any(
        call[0] == "proxy"
        for call in calls
    )
