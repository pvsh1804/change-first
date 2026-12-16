"""Resolve GitOps resource destinations using native OCM APIs."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from app.skills.resource_changes import ResourceChange


@dataclass(frozen=True)
class ArgoDestination:
    application: str
    application_namespace: str
    cluster: str | None
    server: str
    status: str
    reason: str


def _github_repo(url: str) -> str:
    """Normalize supported HTTPS GitHub repository URLs."""

    parsed = urlsplit(url)

    if (
        parsed.scheme != "https"
        or parsed.netloc.lower() != "github.com"
        or parsed.query
        or parsed.fragment
    ):
        return ""

    path = parsed.path.strip("/")

    if path.endswith(".git"):
        path = path[:-4]

    parts = path.split("/")

    if len(parts) != 2 or not all(parts):
        return ""

    return path.lower()


def _path_matches(file_path: str, source_path: str) -> bool:
    """Match repository directory boundaries exactly."""

    directory = source_path.rstrip("/")

    if directory in ("", "."):
        return True

    return file_path.startswith(directory + "/")


def _resource_matches(
    change: ResourceChange,
    resource: dict,
) -> bool:

    identity = change.identity

    return (
        resource.get("group", "") == identity.group
        and resource.get("kind") == identity.kind
        and resource.get("name") == identity.name
        and resource.get("namespace", "") == identity.namespace
    )


def _resolve_server(
    server: str,
    managed_clusters: list[dict],
) -> tuple[str | None, str]:

    if not server:
        return None, "Destination server unavailable"

    matches = set()

    for cluster in managed_clusters:

        configs = cluster.get("spec", {}).get(
            "managedClusterClientConfigs", []
        )

        name = cluster.get("metadata", {}).get("name")

        if name and any(
            config.get("url") == server
            for config in configs
        ):
            matches.add(name)

    if len(matches) == 1:
        return next(iter(matches)), "Exact OCM endpoint match"

    if len(matches) > 1:
        return None, "Ambiguous OCM endpoint mapping"

    return None, "No matching OCM endpoint"


def resolve_argocd_destinations(
    change: ResourceChange,
    repo_full_name: str,
    base_branch: str,
    applications: list[dict],
    managed_clusters: list[dict],
) -> list[ArgoDestination]:

    results = []

    for app in applications:

        metadata = app.get("metadata", {})
        spec = app.get("spec", {})
        status = app.get("status", {})

        app_name = metadata.get("name", "")
        app_namespace = metadata.get("namespace", "")

        destination = spec.get("destination", {})
        server = destination.get("server", "")

        resources = status.get("resources") or []

        if not any(
            _resource_matches(change, resource)
            for resource in resources
        ):
            continue

        def unresolved(reason):
            return ArgoDestination(
                application=app_name,
                application_namespace=app_namespace,
                cluster=None,
                server=server,
                status="UNRESOLVED",
                reason=reason,
            )

        # Multi-source Applications require separate handling.
        if spec.get("sources"):
            results.append(
                unresolved("Multi-source Application unsupported")
            )
            continue

        source = spec.get("source") or {}

        repo = _github_repo(source.get("repoURL", ""))

        if not repo:
            results.append(
                unresolved("Unsupported source repository URL")
            )
            continue

        if repo != repo_full_name.lower():
            continue

        revision = source.get("targetRevision", "")

        if revision != base_branch:
            if revision in ("", "HEAD"):
                results.append(
                    unresolved("Default branch not independently verified")
                )
            continue

        if not _path_matches(
            change.path,
            source.get("path", ""),
        ):
            continue

        if (
            change.previous_path
            and not _path_matches(
                change.previous_path,
                source.get("path", ""),
            )
        ):
            results.append(
                unresolved("Resource moved across source directories")
            )
            continue

        if any(
            key in source
            for key in ("chart", "helm", "kustomize", "plugin")
        ):
            results.append(
                unresolved("Rendered source requires additional analysis")
            )
            continue

        # Resolve by exact server, never substring matching.
        cluster, reason = _resolve_server(
            server,
            managed_clusters,
        )

        results.append(
            ArgoDestination(
                application=app_name,
                application_namespace=app_namespace,
                cluster=cluster,
                server=server,
                status="RESOLVED" if cluster else "UNRESOLVED",
                reason=reason,
            )
        )

    return results


def discover_argocd_inventory() -> tuple[list[dict], list[dict]]:
    """Read Application and ManagedCluster inventories from the hub."""

    from app.skills.acm_relationships import _k8s_client

    custom = _k8s_client().CustomObjectsApi()

    applications = custom.list_cluster_custom_object(
        group="argoproj.io",
        version="v1alpha1",
        plural="applications",
        _request_timeout=15,
    )

    clusters = custom.list_cluster_custom_object(
        group="cluster.open-cluster-management.io",
        version="v1",
        plural="managedclusters",
        _request_timeout=15,
    )

    for response in (applications, clusters):

        if response.get("metadata", {}).get("continue"):
            raise ValueError("Incomplete Kubernetes inventory")

        if not isinstance(response.get("items"), list):
            raise ValueError("Invalid Kubernetes inventory")

    return applications["items"], clusters["items"]
