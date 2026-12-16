"""Deterministic resource-level controller risk assessment."""

from dataclasses import dataclass, field
from enum import Enum

from app.skills.resource_changes import ResourceIdentity

from app.skills.controller_evidence import (
    ControllerClassification as C,
    ControllerFinding,
)

from app.skills.state_comparison import (
    ComparisonResult,
    ComparisonStatus as S,
)


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    UNVERIFIED = "UNVERIFIED"


@dataclass
class ResourceRiskAssessment:
    identity: ResourceIdentity
    cluster: str
    risk_level: RiskLevel
    complete: bool
    comparison_status: S

    controller_findings: list[ControllerFinding] = field(
        default_factory=list
    )

    reasons: list[str] = field(default_factory=list)

    uncertainties: list[str] = field(default_factory=list)

    conflicting_paths: tuple[
        tuple[str, ...], ...
    ] = ()


def assess_resource_risk(
    identity: ResourceIdentity,
    cluster: str,
    comparison: ComparisonResult,
    controller_findings: list[ControllerFinding],
    *,
    policy_complete: bool,
    manifestwork_complete: bool,
    argocd_complete: bool,
) -> ResourceRiskAssessment:

    reasons = []
    uncertainties = []
    conflicting_paths = set()
    accepted_findings = []

    high = False
    medium = False
    expected_controllers = 0

    if not cluster:
        uncertainties.append(
            "Destination cluster unavailable"
        )

    if identity.group != "" or identity.kind != "ConfigMap":
        uncertainties.append(
            "Resource outside supported risk assessment scope"
        )

    if not policy_complete:
        uncertainties.append(
            "OCM Policy inspection incomplete"
        )

    if not manifestwork_complete:
        uncertainties.append(
            "ManifestWork inspection incomplete"
        )

    if not argocd_complete:
        uncertainties.append(
            "Argo CD inspection incomplete"
        )

    for finding in controller_findings:

        if finding.cluster != cluster:
            uncertainties.append(
                "Controller evidence belongs to another cluster"
            )
            continue

        accepted_findings.append(finding)

        classification = finding.classification

        if classification == C.POTENTIAL_CONFLICT:
            high = True

            reasons.append(
                "Incompatible explicit controller requirements"
            )

            conflicting_paths.update(
                finding.conflicting_paths
            )

        elif classification == C.SHARED_TARGET:
            medium = True

            reasons.append(
                "Additional controller shares the resource target"
            )

        elif classification == C.EXPECTED_CONTROLLER:
            if finding.controller_type == "ARGOCD":
                expected_controllers += 1
            else:
                uncertainties.append(
                    "Unexpected expected-controller evidence"
                )

        elif classification == C.UNVERIFIED:
            uncertainties.append(
                "Controller compatibility could not be verified"
            )

        elif classification == C.COMPATIBLE_ENFORCEMENT:
            reasons.append(
                "Supported explicit controller requirements agree"
            )

        elif classification == C.OBSERVATION_ONLY:
            reasons.append(
                "Observation-only controller identified"
            )

        elif classification == C.INACTIVE:
            reasons.append(
                "Inactive controller identified"
            )

        else:
            uncertainties.append(
                "Unknown controller classification"
            )

    if expected_controllers == 0:
        uncertainties.append(
            "Expected GitOps controller not established"
        )

    elif expected_controllers > 1:
        medium = True

        reasons.append(
            "Multiple expected GitOps controllers identified"
        )

    status = comparison.status

    if status == S.EXPECTED_UPDATE:
        reasons.append(
            "Changed live fields match previous Git state"
        )

    elif status == S.ALREADY_APPLIED:
        reasons.append(
            "Live resource matches proposed desired state"
        )

    elif status == S.NO_CONTENT_CHANGE:
        reasons.append(
            "No relevant desired-state changes detected"
        )

    elif status in {
        S.DIVERGED,
        S.PARTIALLY_APPLIED,
        S.EXISTING_RESOURCE,
        S.RESOURCE_ABSENT,
    }:
        medium = True

        reasons.append(
            f"Unexpected live resource state: {status.value}"
        )

    elif status in {
        S.EXPECTED_CREATION,
        S.EXPECTED_DELETION,
        S.ALREADY_ABSENT,
    }:
        uncertainties.append(
            "Creation or deletion semantics require analysis"
        )

    else:
        uncertainties.append(
            "Live-state comparison could not be verified"
        )

    complete = not uncertainties

    if high:
        risk = RiskLevel.HIGH

    elif not complete:
        risk = RiskLevel.UNVERIFIED

    elif medium:
        risk = RiskLevel.MEDIUM

    else:
        risk = RiskLevel.LOW

        reasons.append(
            "No incompatible requirements identified "
            "within supported inspection scope"
        )

    return ResourceRiskAssessment(
        identity=identity,
        cluster=cluster,
        risk_level=risk,
        complete=complete,
        comparison_status=status,
        controller_findings=accepted_findings,
        reasons=list(dict.fromkeys(reasons)),
        uncertainties=list(dict.fromkeys(uncertainties)),
        conflicting_paths=tuple(sorted(conflicting_paths)),
    )
