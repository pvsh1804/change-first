"""Structured schema validation for resolved GitOps resources."""

from dataclasses import dataclass, field
from enum import Enum

from app.github.models import PRContext

from app.skills.assessment_pipeline import PRAssessment

from app.skills.resource_changes import (
    ResourceIdentity,
    extract_resource_changes,
)

from app.skills.schema_validator import (
    _validate_managed_resource,
)

from app.skills.risk_assessment import RiskLevel


class SchemaStatus(str, Enum):
    VALID = "VALID"
    INVALID = "INVALID"
    UNVERIFIED = "UNVERIFIED"


@dataclass
class ResourceSchemaAssessment:
    identity: ResourceIdentity
    cluster: str
    status: SchemaStatus
    error_count: int = 0
    reason: str = ""


@dataclass
class PRSchemaAssessment:

    findings: list[ResourceSchemaAssessment] = field(
        default_factory=list
    )

    uncertainties: list[str] = field(
        default_factory=list
    )

    @property
    def complete(self) -> bool:

        return (
            bool(self.findings)
            and not self.uncertainties
            and all(
                item.status != SchemaStatus.UNVERIFIED
                for item in self.findings
            )
        )

    @property
    def risk_level(self) -> RiskLevel:

        if any(
            item.status == SchemaStatus.INVALID
            for item in self.findings
        ):
            return RiskLevel.HIGH

        if not self.complete:
            return RiskLevel.UNVERIFIED

        return RiskLevel.LOW


def assess_pr_schema(
    ctx: PRContext,
    assessment: PRAssessment,
) -> PRSchemaAssessment:

    result = PRSchemaAssessment()

    if (
        ctx.repo_full_name != assessment.repo
        or ctx.pr_number != assessment.pr_number
        or ctx.base_sha != assessment.base_sha
        or ctx.head_sha != assessment.head_sha
    ):
        result.uncertainties.append(
            "PR assessment identity mismatch"
        )
        return result

    if not ctx.manifests_loaded:
        result.uncertainties.append(
            "Complete PR manifests unavailable"
        )
        return result

    if not ctx.base_sha or not ctx.head_sha:
        result.uncertainties.append(
            "PR commit information unavailable"
        )
        return result

    try:
        changes = extract_resource_changes(
            ctx.manifest_changes
        )
    except Exception:
        result.uncertainties.append(
            "Resource extraction failed"
        )
        return result

    by_identity = {}

    for change in changes:

        if change.identity in by_identity:
            result.uncertainties.append(
                "Duplicate resource identity"
            )
            return result

        by_identity[change.identity] = change

    if assessment.uncertainties:
        result.uncertainties.append(
            "PR resource coverage remains unresolved"
        )

    cache = {}
    inspected = set()
    covered = set()

    for resource in assessment.resources:

        identity = resource.identity
        cluster = resource.cluster

        key = (identity, cluster)

        if key in inspected:
            continue

        inspected.add(key)

        change = by_identity.get(identity)

        def add(status, reason, error_count=0):

            result.findings.append(
                ResourceSchemaAssessment(
                    identity=identity,
                    cluster=cluster,
                    status=status,
                    reason=reason,
                    error_count=error_count,
                )
            )

        if (
            change is None
            or change.after is None
            or change.operation != "MODIFIED"
            or identity.group != ""
            or identity.kind != "ConfigMap"
            or not cluster
        ):
            add(
                SchemaStatus.UNVERIFIED,
                "Unsupported or unresolved resource"
            )
            continue

        covered.add(identity)

        try:
            finding = _validate_managed_resource(
                change.after,
                "GitOps proposed manifest",
                cluster,
                cache,
            )

            if finding.errors and not finding.valid:
                add(
                    SchemaStatus.INVALID,
                    "Managed-cluster schema requirements "
                    "are not satisfied",
                    error_count=len(finding.errors),
                )

            elif finding.note or not finding.valid or finding.errors:
                add(
                    SchemaStatus.UNVERIFIED,
                    "Managed-cluster schema validation "
                    "could not be verified",
                )

            else:
                add(
                    SchemaStatus.VALID,
                    "Proposed manifest satisfies the "
                    "managed-cluster schema",
                )

        except Exception:
            add(
                SchemaStatus.UNVERIFIED,
                "Managed-cluster schema inspection failed",
            )

    if set(by_identity) - covered:
        result.uncertainties.append(
            "One or more resource changes were not validated"
        )

    if not result.findings:
        result.uncertainties.append(
            "No resolved resources available for validation"
        )

    return result


def aggregate_risk(
    controller_risk: RiskLevel,
    schema_risk: RiskLevel,
) -> RiskLevel:

    risks = {controller_risk, schema_risk}

    for level in (
        RiskLevel.HIGH,
        RiskLevel.UNVERIFIED,
        RiskLevel.MEDIUM,
        RiskLevel.LOW,
    ):
        if level in risks:
            return level

    return RiskLevel.UNVERIFIED
