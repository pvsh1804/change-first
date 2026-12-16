"""Read-only structured inspection of native OCM ManifestWorks."""

from dataclasses import dataclass, field, replace
from copy import deepcopy

from app.skills.controller_evidence import (
    ControllerClassification as C,
    ControllerFinding,
    PolicyEvidence,
)

from app.skills.controller_compatibility import (
    classify_policy_compatibility,
)

from app.skills.resource_changes import (
    ResourceChange,
    ResourceIdentity,
)


@dataclass
class ManifestWorkEvidence:
    name: str
    cluster: str
    strategy: str
    terminating: bool
    applied: bool
    available: bool
    desired_object: dict = field(repr=False)


@dataclass
class ManifestWorkInspection:
    inspected_works: int = 0
    inspected_manifests: int = 0

    findings: list[ManifestWorkEvidence] = field(
        default_factory=list
    )

    uncertainties: list[str] = field(
        default_factory=list
    )

    @property
    def complete(self):
        return not self.uncertainties


def _identity(obj):
    metadata = obj.get("metadata", {})
    api_version = obj.get("apiVersion", "")

    group = (
        api_version.split("/", 1)[0]
        if "/" in api_version
        else ""
    )

    return ResourceIdentity(
        group=group,
        kind=obj.get("kind", ""),
        name=metadata.get("name", ""),
        namespace=metadata.get("namespace", ""),
    )


def _strategy(spec, identity):
    # Initial supported scope: core ConfigMaps.
    if identity.group != "" or identity.kind != "ConfigMap":
        return "Unknown"

    matches = []

    for config in spec.get("manifestConfigs") or []:
        resource = config.get("resourceIdentifier", {})

        if (
            resource.get("group", "") == identity.group
            and resource.get("resource") == "configmaps"
            and resource.get("name") == identity.name
            and resource.get("namespace", "") == identity.namespace
        ):
            matches.append(config)

    if len(matches) > 1:
        return "Unknown"

    if not matches:
        return "Update"

    strategy = matches[0].get("updateStrategy")

    if strategy is None:
        return "Update"

    return strategy.get("type", "Unknown")


def _condition_true(conditions, condition_type, generation):
    if generation is None:
        return False

    matches = [
        condition
        for condition in conditions
        if condition.get("type") == condition_type
    ]

    return (
        len(matches) == 1
        and matches[0].get("status") == "True"
        and matches[0].get("observedGeneration") == generation
    )


def inspect_manifestwork_inventory(
    identity: ResourceIdentity,
    cluster: str,
    inventory: dict,
) -> ManifestWorkInspection:

    result = ManifestWorkInspection()

    if identity.group != "" or identity.kind != "ConfigMap":
        result.uncertainties.append(
            "Resource type outside supported inspection scope"
        )
        return result

    if inventory.get("metadata", {}).get("continue"):
        result.uncertainties.append(
            "ManifestWork inventory is incomplete"
        )

    works = inventory.get("items")

    if not isinstance(works, list):
        result.uncertainties.append(
            "Invalid ManifestWork inventory"
        )
        return result

    for work in works:
        result.inspected_works += 1

        try:
            metadata = work["metadata"]
            spec = work["spec"]

            name = metadata["name"]

            if metadata.get("namespace") != cluster:
                result.uncertainties.append(
                    "Unexpected ManifestWork namespace"
                )
                continue

            manifests = spec["workload"]["manifests"]

            if not isinstance(manifests, list):
                raise ValueError("Invalid manifest list")

            conditions = (
                work.get("status", {}).get("conditions") or []
            )

            generation = metadata.get("generation")

            for obj in manifests:
                result.inspected_manifests += 1

                if not isinstance(obj, dict):
                    result.uncertainties.append(
                        "Unsupported manifest representation"
                    )
                    continue

                if obj.get("kind") == "List":
                    result.uncertainties.append(
                        "Nested resource list requires inspection"
                    )
                    continue

                if not obj.get("apiVersion") or not obj.get("kind"):
                    result.uncertainties.append(
                        "Manifest identity unavailable"
                    )
                    continue

                target = _identity(obj)

                if (
                    target.group == identity.group
                    and target.kind == identity.kind
                    and target.name == identity.name
                    and not target.namespace
                ):
                    result.uncertainties.append(
                        "Matching ConfigMap has unresolved namespace"
                    )
                    continue

                if target != identity:
                    continue

                strategy = _strategy(spec, identity)

                if strategy not in {
                    "Update",
                    "CreateOnly",
                    "ServerSideApply",
                    "ReadOnly",
                }:
                    result.uncertainties.append(
                        "ManifestWork update strategy unresolved"
                    )

                result.findings.append(
                    ManifestWorkEvidence(
                        name=name,
                        cluster=cluster,
                        strategy=strategy,
                        terminating=bool(
                            metadata.get("deletionTimestamp")
                        ),
                        applied=_condition_true(
                            conditions,
                            "Applied",
                            generation,
                        ),
                        available=_condition_true(
                            conditions,
                            "Available",
                            generation,
                        ),
                        desired_object=deepcopy(obj),
                    )
                )

        except (KeyError, TypeError, ValueError, AttributeError):
            result.uncertainties.append(
                "Malformed ManifestWork evidence"
            )

    return result


def inspect_manifestworks(
    identity: ResourceIdentity,
    cluster: str,
) -> ManifestWorkInspection:

    from app.skills.acm_relationships import _k8s_client

    try:
        custom = _k8s_client().CustomObjectsApi()

        inventory = custom.list_namespaced_custom_object(
            group="work.open-cluster-management.io",
            version="v1",
            namespace=cluster,
            plural="manifestworks",
            _request_timeout=15,
        )

        return inspect_manifestwork_inventory(
            identity,
            cluster,
            inventory,
        )

    except Exception:
        return ManifestWorkInspection(
            uncertainties=[
                "ManifestWork API inspection failed"
            ]
        )


def classify_manifestwork(
    change: ResourceChange,
    evidence: ManifestWorkEvidence,
) -> ControllerFinding:

    def finding(classification, reason):
        return ControllerFinding(
            controller_type="OCM_MANIFESTWORK",
            name=evidence.name,
            namespace=evidence.cluster,
            cluster=evidence.cluster,
            classification=classification,
            reason=reason,
        )

    if _identity(evidence.desired_object) != change.identity:
        return finding(
            C.UNVERIFIED,
            "ManifestWork resource identity does not match",
        )

    if evidence.terminating:
        return finding(
            C.UNVERIFIED,
            "ManifestWork is terminating",
        )

    if evidence.strategy == "ReadOnly":
        return finding(
            C.OBSERVATION_ONLY,
            "ManifestWork uses ReadOnly strategy",
        )

    if evidence.strategy == "CreateOnly":
        return finding(
            C.SHARED_TARGET,
            "CreateOnly delivery; recreation risks not evaluated",
        )

    if evidence.strategy == "ServerSideApply":
        return finding(
            C.UNVERIFIED,
            "Server-side apply field ownership requires analysis",
        )

    if evidence.strategy != "Update":
        return finding(
            C.UNVERIFIED,
            "ManifestWork update strategy is unsupported",
        )

    # Reuse the existing static ConfigMap comparison.
    # This adapter does not imply a ManifestWork is a Policy.
    comparison_input = PolicyEvidence(
        name=evidence.name,
        namespace=evidence.cluster,
        configuration_policy="",
        remediation_action="enforce",
        compliance_type="musthave",
        clusters=(evidence.cluster,),
        desired_object=evidence.desired_object,
    )

    comparison = classify_policy_compatibility(
        change,
        comparison_input,
        evidence.cluster,
    )

    classification = comparison.classification

    if classification == C.POTENTIAL_CONFLICT:
        reason = (
            "ManifestWork Update strategy declares "
            "incompatible explicit values"
        )

    elif classification == C.COMPATIBLE_ENFORCEMENT:
        # Agreement on explicit values does not establish
        # compatible Update or field ownership semantics.
        classification = C.SHARED_TARGET

        reason = (
            "Explicit values agree; full Update "
            "semantics remain unverified"
        )

    else:
        reason = (
            "ManifestWork desired-state compatibility "
            "could not be established"
        )

    return replace(
        comparison,
        controller_type="OCM_MANIFESTWORK",
        classification=classification,
        reason=reason,
    )
