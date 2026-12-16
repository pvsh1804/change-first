"""Extract changed Kubernetes resources from complete manifests."""

from dataclasses import dataclass, field

import yaml

from app.github.models import ManifestChange


@dataclass(frozen=True)
class ResourceIdentity:
    group: str
    kind: str
    name: str
    namespace: str


@dataclass
class ResourceChange:
    identity: ResourceIdentity
    operation: str
    path: str
    before: dict | None = field(repr=False)
    after: dict | None = field(repr=False)
    previous_path: str | None = None


def _resource_identity(doc: dict) -> ResourceIdentity:
    api_version = doc.get("apiVersion")
    kind = doc.get("kind")
    metadata = doc.get("metadata")

    if not isinstance(api_version, str) or not api_version:
        raise ValueError("Missing or invalid apiVersion")

    if not isinstance(kind, str) or not kind:
        raise ValueError("Missing or invalid kind")

    if not isinstance(metadata, dict):
        raise ValueError("Missing or invalid metadata")

    name = metadata.get("name")
    namespace = metadata.get("namespace", "")

    if not isinstance(name, str) or not name:
        raise ValueError("Missing or invalid resource name")

    if not isinstance(namespace, str):
        raise ValueError("Invalid resource namespace")

    group = (
        api_version.split("/", 1)[0]
        if "/" in api_version
        else ""
    )

    return ResourceIdentity(
        group=group,
        kind=kind,
        name=name,
        namespace=namespace,
    )


def _parse_resources(
    content: str | None,
) -> dict[ResourceIdentity, dict]:

    if content is None:
        return {}

    resources = {}

    try:
        for doc in yaml.safe_load_all(content):

            if doc is None:
                continue

            if not isinstance(doc, dict):
                continue

            # Ignore ordinary YAML configuration files.
            if "apiVersion" not in doc and "kind" not in doc:
                continue

            identity = _resource_identity(doc)

            if identity in resources:
                raise ValueError(
                    "Duplicate Kubernetes resource identity"
                )

            resources[identity] = doc

    except yaml.YAMLError:
        raise ValueError("Invalid YAML manifest") from None

    return resources


def extract_resource_changes(
    manifest_changes: list[ManifestChange],
) -> list[ResourceChange]:

    changes = []

    for manifest in manifest_changes:

        before = _parse_resources(
            manifest.base_content
        )

        after = _parse_resources(
            manifest.head_content
        )

        identities = set(before) | set(after)

        for identity in sorted(
            identities,
            key=lambda item: (
                item.group,
                item.kind,
                item.namespace,
                item.name,
            ),
        ):
            old = before.get(identity)
            new = after.get(identity)

            if old is None:
                operation = "ADDED"

            elif new is None:
                operation = "REMOVED"

            elif old != new:
                operation = "MODIFIED"

            else:
                continue

            changes.append(
                ResourceChange(
                    identity=identity,
                    operation=operation,
                    path=manifest.path,
                    before=old,
                    after=new,
                    previous_path=manifest.previous_path,
                )
            )

    return changes
