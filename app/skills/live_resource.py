"""Structured read-only resource retrieval through OCM Cluster Proxy."""

from dataclasses import dataclass, field
from enum import Enum
import re

import httpx

from app.skills import acm_relationships as rel
from app.skills.resource_changes import ResourceIdentity


class LiveResourceStatus(str, Enum):
    FOUND = "FOUND"
    NOT_FOUND = "NOT_FOUND"
    UNAUTHORIZED = "UNAUTHORIZED"
    FORBIDDEN = "FORBIDDEN"
    UNSUPPORTED_RESOURCE = "UNSUPPORTED_RESOURCE"
    INVALID_IDENTITY = "INVALID_IDENTITY"
    PROXY_ERROR = "PROXY_ERROR"
    TOKEN_ERROR = "TOKEN_ERROR"
    TIMEOUT = "TIMEOUT"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    SENSITIVE_RESOURCE = "SENSITIVE_RESOURCE"


@dataclass
class LiveResourceResult:
    cluster: str
    identity: ResourceIdentity
    status: LiveResourceStatus
    reason: str = ""

    object_data: dict | None = field(
        default=None,
        repr=False,
    )

    @property
    def found(self) -> bool:
        return self.status == LiveResourceStatus.FOUND

    @property
    def managed_fields(self) -> list:
        if not self.object_data:
            return []

        return (
            self.object_data.get("metadata", {})
            .get("managedFields", [])
        )

    @property
    def owner_references(self) -> list:
        if not self.object_data:
            return []

        return (
            self.object_data.get("metadata", {})
            .get("ownerReferences", [])
        )

    @property
    def annotations(self) -> dict:
        if not self.object_data:
            return {}

        return (
            self.object_data.get("metadata", {})
            .get("annotations", {})
        )


def _valid_name(value: str) -> bool:
    """Conservatively validate Kubernetes URL path segments."""

    return (
        isinstance(value, str)
        and 0 < len(value) <= 253
        and re.fullmatch(
            r"[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?",
            value,
        ) is not None
        and ".." not in value
    )


def fetch_live_resource(
    cluster: str,
    identity: ResourceIdentity,
) -> LiveResourceResult:
    """Retrieve one resource without changing cluster state."""

    def result(
        status: LiveResourceStatus,
        reason: str,
        obj: dict | None = None,
    ) -> LiveResourceResult:

        return LiveResourceResult(
            cluster=cluster,
            identity=identity,
            status=status,
            reason=reason,
            object_data=obj,
        )

    entry = rel._KIND_API.get(identity.kind)

    if entry is None:
        return result(
            LiveResourceStatus.UNSUPPORTED_RESOURCE,
            "Resource kind is not in the supported API map.",
        )

    group, version, plural, namespaced = entry

    if identity.group != group:
        return result(
            LiveResourceStatus.UNSUPPORTED_RESOURCE,
            "Resource API group does not match the API map.",
        )

    if not _valid_name(cluster) or not _valid_name(identity.name):
        return result(
            LiveResourceStatus.INVALID_IDENTITY,
            "Invalid cluster or resource name.",
        )

    if namespaced and not _valid_name(identity.namespace):
        return result(
            LiveResourceStatus.INVALID_IDENTITY,
            "A valid resource namespace is required.",
        )

    if not namespaced and identity.namespace:
        return result(
            LiveResourceStatus.INVALID_IDENTITY,
            "Cluster-scoped resource must not have a namespace.",
        )

    # Do not retrieve Secret payloads for deterministic comparison.
    if identity.kind == "Secret":
        return result(
            LiveResourceStatus.SENSITIVE_RESOURCE,
            "Secret payload inspection is intentionally disabled.",
        )

    try:
        url = rel._proxy_url(
            cluster,
            identity.kind,
            identity.name,
            identity.namespace,
        )

        if not url:
            raise ValueError("Missing proxy URL")

        ssl_context = rel._proxy_ssl_context()

    except Exception:
        return result(
            LiveResourceStatus.PROXY_ERROR,
            "Cluster Proxy endpoint or TLS configuration is invalid.",
        )

    try:
        token = rel._proxy_token(cluster)

        if not token or not token.strip():
            raise ValueError("Empty token")

    except Exception:
        return result(
            LiveResourceStatus.TOKEN_ERROR,
            "ManagedServiceAccount token is unavailable.",
        )

    try:
        response = httpx.get(
            url,
            headers={
                "Authorization": f"Bearer {token}",
            },
            verify=ssl_context,
            follow_redirects=False,
            trust_env=False,
            timeout=15,
        )

    except httpx.TimeoutException:
        return result(
            LiveResourceStatus.TIMEOUT,
            "Cluster Proxy request timed out.",
        )

    except Exception:
        return result(
            LiveResourceStatus.PROXY_ERROR,
            "Cluster Proxy connection failed.",
        )

    if response.status_code == 401:
        return result(
            LiveResourceStatus.UNAUTHORIZED,
            "Cluster Proxy authentication failed.",
        )

    if response.status_code == 403:
        return result(
            LiveResourceStatus.FORBIDDEN,
            "Insufficient permission to read the resource.",
        )

    if response.status_code == 404:
        try:
            body = response.json()
        except ValueError:
            body = {}

        details = (
            body.get("details") or {}
            if isinstance(body, dict)
            else {}
        )

        if (
            isinstance(body, dict)
            and body.get("kind") == "Status"
            and body.get("reason") == "NotFound"
            and body.get("code") == 404
            and isinstance(details, dict)
            and details.get("name") == identity.name
            and details.get("kind") == plural
            and (details.get("group") or "") == group
        ):
            return result(
                LiveResourceStatus.NOT_FOUND,
                "Kubernetes confirms resource absence.",
            )

        return result(
            LiveResourceStatus.PROXY_ERROR,
            "404 response did not establish resource absence.",
        )

    if response.status_code != 200:
        return result(
            LiveResourceStatus.PROXY_ERROR,
            f"Unexpected HTTP status {response.status_code}.",
        )

    try:
        obj = response.json()
    except ValueError:
        return result(
            LiveResourceStatus.INVALID_RESPONSE,
            "Response is not valid JSON.",
        )

    if not isinstance(obj, dict):
        return result(
            LiveResourceStatus.INVALID_RESPONSE,
            "Response is not a Kubernetes object.",
        )

    metadata = obj.get("metadata")

    if not isinstance(metadata, dict):
        return result(
            LiveResourceStatus.INVALID_RESPONSE,
            "Resource metadata is missing or invalid.",
        )

    expected_api_version = (
        f"{group}/{version}" if group else version
    )

    if (
        obj.get("apiVersion") != expected_api_version
        or obj.get("kind") != identity.kind
        or metadata.get("name") != identity.name
        or (metadata.get("namespace") or "") != identity.namespace
    ):
        return result(
            LiveResourceStatus.INVALID_IDENTITY,
            "Returned resource identity does not match the request.",
        )

    for key in ("managedFields", "ownerReferences"):
        value = metadata.get(key, [])

        if (
            not isinstance(value, list)
            or any(not isinstance(item, dict) for item in value)
        ):
            return result(
                LiveResourceStatus.INVALID_RESPONSE,
                "Invalid resource ownership metadata.",
            )

    if not isinstance(metadata.get("annotations", {}), dict):
        return result(
            LiveResourceStatus.INVALID_RESPONSE,
            "Invalid resource annotations.",
        )

    return result(
        LiveResourceStatus.FOUND,
        "Resource retrieved and identity verified.",
        obj,
    )
