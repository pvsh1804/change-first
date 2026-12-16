"""Structured controller evidence for deterministic PR analysis."""

from dataclasses import dataclass, field
from enum import Enum


class ControllerClassification(str, Enum):
    EXPECTED_CONTROLLER = "EXPECTED_CONTROLLER"
    SHARED_TARGET = "SHARED_TARGET"
    COMPATIBLE_ENFORCEMENT = "COMPATIBLE_ENFORCEMENT"
    POTENTIAL_CONFLICT = "POTENTIAL_CONFLICT"
    OBSERVATION_ONLY = "OBSERVATION_ONLY"
    INACTIVE = "INACTIVE"
    UNVERIFIED = "UNVERIFIED"


@dataclass
class PolicyEvidence:
    name: str
    namespace: str
    configuration_policy: str
    remediation_action: str
    compliance_type: str
    clusters: tuple[str, ...]

    desired_object: dict = field(repr=False)


@dataclass
class PolicyInspection:
    findings: list[PolicyEvidence] = field(
        default_factory=list
    )

    uncertainties: list[str] = field(
        default_factory=list
    )

    error: str | None = field(
        default=None,
        repr=False,
    )

    @property
    def complete(self) -> bool:
        return (
            self.error is None
            and not self.uncertainties
        )


@dataclass
class ControllerFinding:
    controller_type: str
    name: str
    namespace: str
    cluster: str
    classification: ControllerClassification
    reason: str

    conflicting_paths: tuple[
        tuple[str, ...], ...
    ] = ()
