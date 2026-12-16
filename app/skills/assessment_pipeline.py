"""Read-only deterministic assessment of GitOps resource changes."""

from dataclasses import dataclass, field

from app.github.models import PRContext

from app.skills.resource_changes import (
    extract_resource_changes,
)

from app.skills.argocd_resolver import (
    discover_argocd_inventory,
    resolve_argocd_destinations,
)

from app.skills.argocd_controller import (
    inspect_argocd_inventory,
)

from app.skills.acm_relationships import (
    inspect_configpolicy_targets,
)

from app.skills.controller_compatibility import (
    classify_policy_compatibility,
)

from app.skills.manifestwork_resolver import (
    inspect_manifestworks,
    classify_manifestwork,
)

from app.skills.live_resource import (
    fetch_live_resource,
)

from app.skills.state_comparison import (
    compare_resource_states,
    ComparisonResult,
    ComparisonStatus,
)

from app.skills.risk_assessment import (
    ResourceRiskAssessment,
    RiskLevel,
    assess_resource_risk,
)


@dataclass
class PRAssessment:
    repo: str
    pr_number: int
    base_sha: str
    head_sha: str

    resources: list[ResourceRiskAssessment] = field(
        default_factory=list
    )

    uncertainties: list[str] = field(
        default_factory=list
    )

    @property
    def complete(self) -> bool:
        return (
            bool(self.resources)
            and not self.uncertainties
            and all(
                resource.complete
                for resource in self.resources
            )
        )

    @property
    def risk_level(self) -> RiskLevel:

        if any(
            resource.risk_level == RiskLevel.HIGH
            for resource in self.resources
        ):
            return RiskLevel.HIGH

        if not self.complete:
            return RiskLevel.UNVERIFIED

        if any(
            resource.risk_level == RiskLevel.MEDIUM
            for resource in self.resources
        ):
            return RiskLevel.MEDIUM

        return RiskLevel.LOW


def assess_pr_resources(ctx: PRContext) -> PRAssessment:

    result = PRAssessment(
        repo=ctx.repo_full_name,
        pr_number=ctx.pr_number,
        base_sha=ctx.base_sha,
        head_sha=ctx.head_sha,
    )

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
            "PR resource extraction failed"
        )
        return result

    if not changes:
        result.uncertainties.append(
            "No supported resource changes extracted"
        )
        return result

    try:
        applications, managed_clusters = (
            discover_argocd_inventory()
        )
    except Exception:
        result.uncertainties.append(
            "Argo CD destination inventory unavailable"
        )
        return result

    seen_resources = set()

    for change in changes:

        identity = change.identity

        if identity in seen_resources:
            result.uncertainties.append(
                "Duplicate resource changes require analysis"
            )
            continue

        seen_resources.add(identity)

        if (
            identity.group != ""
            or identity.kind != "ConfigMap"
        ):
            result.uncertainties.append(
                "Unsupported resource type in PR"
            )
            continue

        if change.operation != "MODIFIED":
            result.uncertainties.append(
                "Creation or deletion requires additional analysis"
            )
            continue

        try:
            destinations = resolve_argocd_destinations(
                change,
                ctx.repo_full_name,
                ctx.base_branch,
                applications,
                managed_clusters,
            )
        except Exception:
            result.uncertainties.append(
                "Resource destination resolution failed"
            )
            continue

        if any(
            item.status != "RESOLVED"
            or not item.cluster
            for item in destinations
        ):
            result.uncertainties.append(
                "One or more destinations remain unresolved"
            )

        clusters = sorted({
            item.cluster
            for item in destinations
            if item.status == "RESOLVED"
            and item.cluster
        })

        if not clusters:
            result.uncertainties.append(
                "No verified GitOps destination found"
            )
            continue

        for cluster in clusters:

            findings = []
            inspection_notes = []

            policy_complete = False
            manifestwork_complete = False
            argocd_complete = False

            # 1. Live-state comparison
            try:
                live = fetch_live_resource(
                    cluster,
                    identity,
                )

                if live.cluster != cluster:
                    raise ValueError(
                        "Live cluster mismatch"
                    )

                comparison = compare_resource_states(
                    change,
                    live,
                )

            except Exception:
                comparison = ComparisonResult(
                    status=ComparisonStatus.UNVERIFIED,
                    reason="Live-state inspection failed",
                )

            # 2. OCM Policy inspection
            try:
                policies = inspect_configpolicy_targets(
                    kind=identity.kind,
                    name=identity.name,
                    namespace=identity.namespace,
                    target_clusters=[cluster],
                )

                policy_complete = policies.complete

                for evidence in policies.findings:
                    findings.append(
                        classify_policy_compatibility(
                            change,
                            evidence,
                            cluster,
                        )
                    )

            except Exception:
                policy_complete = False

                inspection_notes.append(
                    "Policy evidence processing failed"
                )

            # 3. ManifestWork inspection
            try:
                works = inspect_manifestworks(
                    identity,
                    cluster,
                )

                manifestwork_complete = works.complete

                for evidence in works.findings:
                    findings.append(
                        classify_manifestwork(
                            change,
                            evidence,
                        )
                    )

            except Exception:
                manifestwork_complete = False

                inspection_notes.append(
                    "ManifestWork evidence processing failed"
                )

            # 4. Argo CD controller inspection
            try:
                argo = inspect_argocd_inventory(
                    change,
                    cluster,
                    ctx.repo_full_name,
                    ctx.base_branch,
                    ctx.base_sha,
                    applications,
                    managed_clusters,
                )

                argocd_complete = argo.complete

                findings.extend(argo.findings)

            except Exception:
                argocd_complete = False

                inspection_notes.append(
                    "Argo CD evidence processing failed"
                )

            # 5. Deterministic risk calculation
            assessment = assess_resource_risk(
                identity,
                cluster,
                comparison,
                findings,
                policy_complete=policy_complete,
                manifestwork_complete=manifestwork_complete,
                argocd_complete=argocd_complete,
            )

            assessment.uncertainties.extend(
                inspection_notes
            )

            if inspection_notes:
                assessment.complete = False

            result.resources.append(assessment)

    result.uncertainties = list(
        dict.fromkeys(result.uncertainties)
    )

    return result
