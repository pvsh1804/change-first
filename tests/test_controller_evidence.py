from unittest.mock import MagicMock, patch

from app.skills.acm_relationships import (
    inspect_configpolicy_targets,
)


def make_policy(disabled=False, remediation="enforce"):
    return {
        "metadata": {
            "name": "monitoring-policy",
            "namespace": "change-test",
        },
        "spec": {
            "disabled": disabled,
            "remediationAction": remediation,
            "policy-templates": [
                {
                    "objectDefinition": {
                        "kind": "ConfigurationPolicy",
                        "metadata": {
                            "name": "monitoring-config-policy",
                        },
                        "spec": {
                            "object-templates": [
                                {
                                    "complianceType": "musthave",
                                    "objectDefinition": {
                                        "apiVersion": "v1",
                                        "kind": "ConfigMap",
                                        "metadata": {
                                            "name": "monitoring-config",
                                            "namespace": "change-test",
                                        },
                                        "data": {
                                            "config.yaml":
                                                "retention: 90d\n"
                                                "managed_by: ocm\n",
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


def inspect_policy(
    policies,
    clusters=("ocm-managed",),
    decisions_available=True,
):
    custom = MagicMock()

    custom.list_cluster_custom_object.return_value = {
        "items": policies
    }

    def namespaced(**kwargs):
        plural = kwargs["plural"]

        if plural == "placementbindings":
            return {
                "items": [{
                    "subjects": [{
                        "apiGroup":
                            "policy.open-cluster-management.io",
                        "kind": "Policy",
                        "name": "monitoring-policy",
                    }],
                    "placementRef": {
                        "apiGroup":
                            "cluster.open-cluster-management.io",
                        "kind": "Placement",
                        "name": "monitoring-placement",
                    },
                }]
            }

        if plural == "policysets":
            return {"items": []}

        if plural == "placementdecisions":
            if not decisions_available:
                return {"items": []}

            return {
                "items": [{
                    "status": {
                        "decisions": [
                            {"clusterName": cluster}
                            for cluster in clusters
                        ],
                    },
                }]
            }

        raise AssertionError(plural)

    custom.list_namespaced_custom_object.side_effect = namespaced

    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:
        client.return_value.CustomObjectsApi.return_value = custom

        return inspect_configpolicy_targets(
            "ConfigMap",
            "monitoring-config",
            "change-test",
            ["ocm-managed"],
        )


def test_structured_policy_evidence():
    result = inspect_policy([make_policy()])

    assert result.complete
    assert len(result.findings) == 1

    evidence = result.findings[0]

    assert evidence.name == "monitoring-policy"
    assert evidence.namespace == "change-test"
    assert evidence.remediation_action == "enforce"
    assert evidence.compliance_type == "musthave"
    assert evidence.clusters == ("ocm-managed",)


def test_desired_object_preserved():
    result = inspect_policy([make_policy()])

    desired = result.findings[0].desired_object

    assert desired["kind"] == "ConfigMap"
    assert "retention: 90d" in desired["data"]["config.yaml"]


def test_disabled_policy_excluded():
    result = inspect_policy([
        make_policy(disabled=True)
    ])

    assert result.complete
    assert result.findings == []


def test_inform_policy_preserved():
    result = inspect_policy([
        make_policy(remediation="inform")
    ])

    assert result.complete
    assert result.findings[0].remediation_action == "inform"


def test_other_cluster_excluded():
    result = inspect_policy(
        [make_policy()],
        clusters=("other-cluster",),
    )

    assert result.complete
    assert result.findings == []


def test_unresolved_placement():
    result = inspect_policy(
        [make_policy()],
        decisions_available=False,
    )

    assert not result.complete
    assert result.uncertainties


def test_desired_values_hidden_in_repr():
    result = inspect_policy([make_policy()])

    assert "retention: 90d" not in repr(result)


def test_api_failure_is_incomplete():
    with patch(
        "app.skills.acm_relationships._k8s_client"
    ) as client:
        client.side_effect = RuntimeError(
            "API unavailable"
        )

        result = inspect_configpolicy_targets(
            "ConfigMap",
            "monitoring-config",
            "change-test",
            ["ocm-managed"],
        )

    assert not result.complete
    assert result.error is not None
    assert result.findings == []
