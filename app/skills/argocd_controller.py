"""Structured inspection of Argo CD controller relationships."""

from dataclasses import dataclass, field

from app.skills.argocd_resolver import (
    discover_argocd_inventory,
    resolve_argocd_destinations,
    _resolve_server,
)

from app.skills.controller_evidence import (
    ControllerClassification as C,
    ControllerFinding,
)

from app.skills.resource_changes import ResourceChange


@dataclass
class ArgoControllerInspection:
    inspected_applications: int = 0

    findings: list[ControllerFinding] = field(
        default_factory=list
    )

    uncertainties: list[str] = field(
        default_factory=list
    )

    @property
    def complete(self):
        return not self.uncertainties


def _matches_resource(resource, identity):
    return (
        (resource.get("group") or "") == identity.group
        and resource.get("kind") == identity.kind
        and resource.get("name") == identity.name
        and (resource.get("namespace") or "")
            == identity.namespace
    )


def _current_comparison(spec, status):
    compared = (
        status.get("sync", {}).get("comparedTo") or {}
    )

    if compared.get("destination") != spec.get("destination"):
        return False

    if spec.get("sources"):
        return compared.get("sources") == spec.get("sources")

    return compared.get("source") == spec.get("source")


def inspect_argocd_inventory(
    change: ResourceChange,
    cluster: str,
    repo_full_name: str,
    base_branch: str,
    base_sha: str,
    applications: list[dict],
    managed_clusters: list[dict],
) -> ArgoControllerInspection:

    result = ArgoControllerInspection()

    if not isinstance(applications, list) or not isinstance(
        managed_clusters, list
    ):
        result.uncertainties.append(
            "Invalid Argo CD inventory"
        )
        return result

    seen = set()

    for app in applications:
        result.inspected_applications += 1

        try:
            metadata = app["metadata"]
            spec = app["spec"]
            status = app.get("status") or {}

            name = metadata["name"]
            namespace = metadata["namespace"]

            key = (namespace, name)

            if key in seen:
                result.uncertainties.append(
                    "Duplicate Application identity"
                )
                continue

            seen.add(key)

            def finding(classification, reason):
                return ControllerFinding(
                    controller_type="ARGOCD",
                    name=name,
                    namespace=namespace,
                    cluster=cluster,
                    classification=classification,
                    reason=reason,
                )

            def unverified(reason):
                result.findings.append(
                    finding(C.UNVERIFIED, reason)
                )
                result.uncertainties.append(reason)

            resources = status.get("resources")

            if not isinstance(resources, list):
                result.uncertainties.append(
                    "Application resource inventory unavailable"
                )
                continue

            if any(
                not isinstance(resource, dict)
                for resource in resources
            ):
                result.uncertainties.append(
                    "Malformed Application resource inventory"
                )
                continue

            matches = [
                resource for resource in resources
                if _matches_resource(
                    resource,
                    change.identity,
                )
            ]

            if not matches:
                if not _current_comparison(spec, status):
                    result.uncertainties.append(
                        "Application resource inventory may be stale"
                    )
                continue

            destination = spec.get("destination") or {}

            resolved_cluster, reason = _resolve_server(
                destination.get("server", ""),
                managed_clusters,
            )

            if not resolved_cluster:
                unverified(reason)
                continue

            if resolved_cluster != cluster:
                continue

            if metadata.get("deletionTimestamp"):
                unverified("Application is terminating")
                continue

            if len(matches) != 1:
                unverified(
                    "Duplicate Application resource entries"
                )
                continue

            if matches[0].get("requiresPruning"):
                unverified(
                    "Resource is marked for pruning"
                )
                continue

            if not _current_comparison(spec, status):
                unverified(
                    "Application comparison does not match current spec"
                )
                continue

            if not status.get("reconciledAt"):
                unverified(
                    "Application reconciliation evidence unavailable"
                )
                continue

            if status.get("conditions"):
                unverified(
                    "Application reports unresolved conditions"
                )
                continue

            # Reuse the existing source resolver.
            destinations = resolve_argocd_destinations(
                change,
                repo_full_name,
                base_branch,
                [app],
                managed_clusters,
            )

            if any(
                item.status == "UNRESOLVED"
                for item in destinations
            ):
                unverified(
                    "Application source relationship unresolved"
                )
                continue

            expected = any(
                item.status == "RESOLVED"
                and item.cluster == cluster
                for item in destinations
            )

            if expected:
                sync = status.get("sync") or {}

                if (
                    not base_sha
                    or sync.get("revision") != base_sha
                    or sync.get("status") != "Synced"
                ):
                    unverified(
                        "Application is not verified at PR base revision"
                    )
                    continue

                result.findings.append(
                    finding(
                        C.EXPECTED_CONTROLLER,
                        "Application matches PR source and base revision",
                    )
                )

            else:
                result.findings.append(
                    finding(
                        C.SHARED_TARGET,
                        "Another Application reports the same resource; "
                        "desired-state compatibility is unverified",
                    )
                )

        except (KeyError, TypeError, ValueError, AttributeError):
            result.uncertainties.append(
                "Malformed Application evidence"
            )

    return result


def inspect_argocd_controllers(
    change: ResourceChange,
    cluster: str,
    repo_full_name: str,
    base_branch: str,
    base_sha: str,
) -> ArgoControllerInspection:

    try:
        applications, managed_clusters = (
            discover_argocd_inventory()
        )

        return inspect_argocd_inventory(
            change,
            cluster,
            repo_full_name,
            base_branch,
            base_sha,
            applications,
            managed_clusters,
        )

    except Exception:
        return ArgoControllerInspection(
            uncertainties=[
                "Argo CD inventory inspection failed"
            ]
        )
