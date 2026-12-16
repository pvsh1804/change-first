from unittest.mock import MagicMock, patch

import pytest

from app.skills.acm_relationships import (
    _resolve_configpolicy_conflict,
)


def make_policy(
    disabled=False,
    remediation="enforce",
    namespace="change-test",
):
    return {
        "metadata": {
            "name": "existing-policy",
            "namespace": "policies",
        },
        "spec": {
            "disabled": disabled,
            "remediationAction": remediation,
            "policy-templates": [
                {
                    "objectDefinition": {
                        "kind": "ConfigurationPolicy",
                        "metadata": {
                            "name": "existing-config-policy"
                        },
                        "spec": {
                            "remediationAction": "inform",
                            "object-templates": [
                                {
                                    "complianceType": "musthave",
                                    "objectDefinition": {
                                        "kind": "ConfigMap",
                                        "metadata": {
                                            "name": "monitoring-config",
                                            "namespace": namespace,
                                        },
                                    },
                                }
                            ],
                        },
                    }
                }
            ],
        },
    }


def make_binding():
    return {
        "subjects": [
            {
                "apiGroup": "policy.open-cluster-management.io",
                "kind": "Policy",
                "name": "existing-policy",
            }
        ],
        "placementRef": {
            "apiGroup": "cluster.open-cluster-management.io",
            "kind": "Placement",
            "name": "existing-placement",
        },
    }


def run_resolver(
    policies,
    clusters=None,
    bindings=None,
    decisions_available=True,
    policysets=None,
):
    custom = MagicMock()

    custom.list_cluster_custom_object.return_value = {
        "items": policies
    }

    def list_namespaced(**kwargs):
        plural = kwargs["plural"]

        if plural == "placementbindings":
            return {
                "items": (
                    [make_binding()]
                    if bindings is None
                    else bindings
                )
            }

        if plural == "policysets":
            return {"items": policysets or []}

        if plural == "placementdecisions":
            if not decisions_available:
                return {"items": []}

            return {
                "items": [
                    {
                        "status": {
                            "decisions": [
                                {"clusterName": cluster}
                                for cluster in (
                                    clusters
                                    if clusters is not None
                                    else ["ocm-managed"]
                                )
                            ]
                        }
                    }
                ]
            }

        raise AssertionError(f"Unexpected API: {plural}")

    custom.list_namespaced_custom_object.side_effect = (
        list_namespaced
    )

    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:
        client.return_value.CustomObjectsApi.return_value = custom

        return _resolve_configpolicy_conflict(
            kind="ConfigMap",
            name="monitoring-config",
            namespace="change-test",
            target_clusters=["ocm-managed"],
        )


def test_no_existing_policy():
    result = run_resolver([])
    assert "No enabled OCM Policy" in result


def test_disabled_policy_excluded():
    result = run_resolver([
        make_policy(disabled=True)
    ])
    assert "POTENTIAL_CONFLICT" not in result
    assert "SHARED_TARGET" not in result


def test_enforce_policy_conflict():
    result = run_resolver([
        make_policy(remediation="enforce")
    ])
    assert "POTENTIAL_CONFLICT" in result
    assert "existing-policy" in result
    assert "ocm-managed" in result


def test_inform_policy_shared_target():
    result = run_resolver([
        make_policy(remediation="inform")
    ])
    assert "SHARED_TARGET" in result
    assert "POTENTIAL_CONFLICT" not in result


def test_different_cluster_excluded():
    result = run_resolver(
        [make_policy()],
        clusters=["another-cluster"],
    )
    assert "POTENTIAL_CONFLICT" not in result
    assert "SHARED_TARGET" not in result


def test_different_namespace_excluded():
    result = run_resolver([
        make_policy(namespace="another-namespace")
    ])
    assert "No enabled OCM Policy" in result


def test_replicated_policy_excluded():
    policy = make_policy()

    policy["metadata"]["labels"] = {
        "policy.open-cluster-management.io/root-policy":
            "policies.existing-policy"
    }

    result = run_resolver([policy])

    assert "No enabled OCM Policy" in result


def test_missing_placement_reports_uncertainty():
    result = run_resolver(
        [make_policy()],
        bindings=[],
    )
    assert "Policy inspection incomplete" in result


def test_missing_decisions_reports_uncertainty():
    result = run_resolver(
        [make_policy()],
        decisions_available=False,
    )
    assert "Policy inspection incomplete" in result


def test_policyset_binding():
    binding = make_binding()

    binding["subjects"][0]["kind"] = "PolicySet"
    binding["subjects"][0]["name"] = "test-policyset"

    policyset = {
        "metadata": {"name": "test-policyset"},
        "spec": {"policies": ["existing-policy"]},
    }

    result = run_resolver(
        [make_policy()],
        bindings=[binding],
        policysets=[policyset],
    )

    assert "POTENTIAL_CONFLICT" in result


def test_api_failure_is_explicit():
    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:
        client.side_effect = RuntimeError("API unavailable")

        result = _resolve_configpolicy_conflict(
            "ConfigMap",
            "monitoring-config",
            "change-test",
            ["ocm-managed"],
        )

    assert "Could not complete OCM Policy inspection" in result
    assert "API unavailable" in result
