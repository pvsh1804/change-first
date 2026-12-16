"""Deterministic comparison of supported controller requirements."""

from app.skills.controller_evidence import (
    ControllerClassification,
    ControllerFinding,
    PolicyEvidence,
)

from app.skills.resource_changes import ResourceChange


def _identity(obj):
    metadata = obj.get("metadata", {})

    return (
        obj.get("apiVersion"),
        obj.get("kind"),
        metadata.get("name"),
        metadata.get("namespace", ""),
    )


def _contains_template(value):
    if isinstance(value, str):
        return "{{" in value or "}}" in value

    if isinstance(value, dict):
        return any(
            _contains_template(key)
            or _contains_template(item)
            for key, item in value.items()
        )

    if isinstance(value, list):
        return any(_contains_template(item) for item in value)

    return False


def classify_policy_compatibility(
    change: ResourceChange,
    evidence: PolicyEvidence,
    cluster: str,
) -> ControllerFinding:

    def finding(classification, reason, paths=()):
        return ControllerFinding(
            controller_type="OCM_POLICY",
            name=evidence.name,
            namespace=evidence.namespace,
            cluster=cluster,
            classification=classification,
            reason=reason,
            conflicting_paths=tuple(paths),
        )

    C = ControllerClassification

    if cluster not in evidence.clusters:
        return finding(
            C.UNVERIFIED,
            "Policy target cluster does not match",
        )

    desired = evidence.desired_object
    proposed = change.after

    if change.identity.group != "" or (
        change.identity.kind != "ConfigMap"
    ):
        return finding(
            C.UNVERIFIED,
            "Resource type not supported by compatibility engine",
        )

    expected_identity = (
        "v1",
        "ConfigMap",
        change.identity.name,
        change.identity.namespace,
    )

    if _identity(desired) != expected_identity:
        return finding(
            C.UNVERIFIED,
            "Policy resource identity could not be verified",
        )

    if _contains_template(desired):
        return finding(
            C.UNVERIFIED,
            "Dynamic Policy template requires resolution",
        )

    remediation = evidence.remediation_action.lower()
    compliance = evidence.compliance_type.lower()

    if remediation == "inform":
        return finding(
            C.OBSERVATION_ONLY,
            "Policy observes compliance without enforcement",
        )

    if remediation != "enforce":
        return finding(
            C.UNVERIFIED,
            "Unknown remediation action",
        )

    if compliance != "musthave":
        return finding(
            C.UNVERIFIED,
            "Compliance type requires additional analysis",
        )

    if proposed is None:
        return finding(
            C.UNVERIFIED,
            "Deletion and pruning semantics require analysis",
        )

    if _identity(proposed) != expected_identity:
        return finding(
            C.UNVERIFIED,
            "Proposed resource identity could not be verified",
        )

    if _contains_template(proposed):
        return finding(
            C.UNVERIFIED,
            "Proposed resource contains unresolved templates",
        )

    supported_fields = {
        "apiVersion",
        "kind",
        "metadata",
        "data",
        "binaryData",
    }

    supported_metadata = {
        "name",
        "namespace",
    }

    if set(desired) - supported_fields:
        return finding(
            C.UNVERIFIED,
            "Additional Policy requirements are unsupported",
        )

    if set(desired.get("metadata", {})) - supported_metadata:
        return finding(
            C.UNVERIFIED,
            "Policy metadata requirements need analysis",
        )

    conflicts = []
    missing = []
    compared = 0

    for section in ("data", "binaryData"):
        required = desired.get(section, {})
        proposed_values = proposed.get(section, {})

        if not isinstance(required, dict) or not isinstance(
            proposed_values, dict
        ):
            return finding(
                C.UNVERIFIED,
                "Invalid ConfigMap data structure",
            )

        for mapping in (required, proposed_values):
            if not all(
                isinstance(key, str)
                and isinstance(value, str)
                for key, value in mapping.items()
            ):
                return finding(
                    C.UNVERIFIED,
                    "ConfigMap values must be strings",
                )

        for key, required_value in required.items():
            path = (section, key)

            if key not in proposed_values:
                missing.append(path)
                continue

            compared += 1

            if proposed_values[key] != required_value:
                conflicts.append(path)

    if conflicts:
        return finding(
            C.POTENTIAL_CONFLICT,
            "Proposed values disagree with enforced Policy values",
            sorted(conflicts),
        )

    if missing:
        return finding(
            C.UNVERIFIED,
            "Policy-required fields are absent from proposed manifest",
        )

    if compared == 0:
        return finding(
            C.SHARED_TARGET,
            "Same resource targeted but no explicit values compared",
        )

    return finding(
        C.COMPATIBLE_ENFORCEMENT,
        "All supported explicit Policy requirements agree",
    )
