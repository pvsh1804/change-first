"""
Relationship resolvers — hub-side and cluster-proxy.

Five resolvers answer: "who else controls this object?"

  check_relationships_pre_agent  — DETERMINISTIC: always runs before agent, extracts
                                   target objects from diff and runs all hub-side +
                                   cluster-proxy checks. Essential safety checks are
                                   not left to LLM discretion.

  resolve_configpolicy_conflict  — another OCM Policy targeting same object
  resolve_argocd_conflict        — ArgoCD Application already managing same object
                                   (with destination cluster filtering)
  resolve_manifestwork           — active ManifestWork already delivering object to cluster
  fetch_object_from_cluster      — full object from managed cluster via cluster-proxy:
                                   managedFields (who wrote it), ownerReferences, data content

Three outcome levels (not binary CONFLICT/NO CONFLICT):
  SHARED_TARGET      — another system has touched this object (raise suspicion)
  POTENTIAL_CONFLICT — overlapping write scope (warn)
  CONFIRMED_CONFLICT — incompatible desired values (block)

cluster-proxy uses the pr-analyzer ManagedServiceAccount token synced back to hub
as Secret/pr-analyzer in each cluster's namespace. Token is rotated automatically by ACM.

Logging is controlled by TIER2_LOG_LEVEL config.
Set TIER2_LOG_LEVEL=debug to see every object inspected, every match attempted.
"""

from __future__ import annotations

import base64
import json
import logging

import httpx
from agents import function_tool

from app.skills.controller_evidence import (
    PolicyEvidence,
    PolicyInspection,
)

log = logging.getLogger(__name__)

_log_configured = False


def _ensure_log_level() -> None:
    """Apply TIER2_LOG_LEVEL to this module's logger on first call."""
    global _log_configured
    if _log_configured:
        return
    try:
        from app.config import get_settings
        level = get_settings().tier2_log_level.upper()
        log.setLevel(level)
        log.debug("[relationships] log level set to %s", level)
    except Exception:
        pass
    _log_configured = True


def _k8s_client():
    from kubernetes import client, config  # type: ignore
    try:
        config.load_incluster_config()
    except Exception:
        config.load_kube_config()
    return client


# ---------------------------------------------------------------------------
# Target object extraction from PR diff
# ---------------------------------------------------------------------------

def _extract_configpolicy_targets(diff: str) -> list[tuple[str, str, str]]:
    """
    Extract target objects from ConfigurationPolicy object-templates in the diff.

    For a ConfigurationPolicy like:
      spec.object-templates[].objectDefinition:
        kind: ConfigMap
        metadata: {name: cluster-monitoring-config, namespace: openshift-monitoring}

    Returns list of (kind, name, namespace) tuples.
    Namespace is "" for cluster-scoped resources.
    """
    from app.skills.acm_placement import _parse_yaml_docs
    docs = _parse_yaml_docs(diff)
    targets = []

    for doc in docs:
        if doc.get("kind") != "ConfigPolicy" and doc.get("kind") != "ConfigurationPolicy":
            continue
        for tpl in doc.get("spec", {}).get("object-templates", []):
            obj = tpl.get("objectDefinition", {})
            kind = obj.get("kind", "")
            name = obj.get("metadata", {}).get("name", "")
            namespace = obj.get("metadata", {}).get("namespace", "")
            if kind and name:
                log.debug("[extract_targets] found target: kind=%s name=%s ns=%s",
                          kind, name, namespace)
                targets.append((kind, name, namespace))

        # Also handle ConfigPolicy nested inside Policy (via policy-templates)
    for doc in docs:
        if doc.get("kind") != "Policy":
            continue
        for policy_tpl in doc.get("spec", {}).get("policy-templates", []):
            inner = policy_tpl.get("objectDefinition", {})
            if inner.get("kind") not in ("ConfigPolicy", "ConfigurationPolicy"):
                continue
            for tpl in inner.get("spec", {}).get("object-templates", []):
                obj = tpl.get("objectDefinition", {})
                kind = obj.get("kind", "")
                name = obj.get("metadata", {}).get("name", "")
                namespace = obj.get("metadata", {}).get("namespace", "")
                if kind and name:
                    log.debug("[extract_targets] found nested target: kind=%s name=%s ns=%s",
                              kind, name, namespace)
                    targets.append((kind, name, namespace))

    # Deduplicate
    seen = set()
    unique = []
    for t in targets:
        if t not in seen:
            seen.add(t)
            unique.append(t)
    return unique


# ---------------------------------------------------------------------------
# Resolver 1: OCM Policy conflict
# ---------------------------------------------------------------------------

def inspect_configpolicy_targets(
    kind: str,
    name: str,
    namespace: str,
    target_clusters: list[str] | None = None,
) -> PolicyInspection:
    """Collect structured OCM Policy evidence."""

    _ensure_log_level()

    group = "policy.open-cluster-management.io"
    cluster_group = "cluster.open-cluster-management.io"

    try:
        custom = _k8s_client().CustomObjectsApi()

        policies = custom.list_cluster_custom_object(
            group=group,
            version="v1",
            plural="policies",
        ).get("items", [])

        findings = []
        uncertainties = []

        for policy in policies:
            metadata = policy.get("metadata", {})
            spec = policy.get("spec", {})
            labels = metadata.get("labels", {})

            policy_name = metadata.get("name", "")
            policy_ns = metadata.get("namespace", "")

            # Skip replicated policies to avoid duplicate findings.
            if "policy.open-cluster-management.io/root-policy" in labels:
                continue

            # Disabled policies do not actively enforce resources.
            if spec.get("disabled", False):
                continue

            matches = []

            for template in spec.get("policy-templates", []):
                inner = template.get("objectDefinition", {})

                if inner.get("kind") not in (
                    "ConfigurationPolicy", "ConfigPolicy"
                ):
                    continue

                inner_spec = inner.get("spec", {})
                inner_name = inner.get("metadata", {}).get("name", "")

                remediation = (
                    spec.get("remediationAction")
                    or inner_spec.get("remediationAction")
                    or "unknown"
                ).lower()

                for obj_template in inner_spec.get("object-templates", []):
                    obj = obj_template.get("objectDefinition", {})
                    obj_meta = obj.get("metadata", {})

                    if (
                        obj.get("kind") == kind
                        and obj_meta.get("name") == name
                        and obj_meta.get("namespace", "") == namespace
                    ):
                        matches.append((
                            inner_name,
                            remediation,
                            obj_template.get("complianceType", "unknown"),
                            obj,
                        ))

            if not matches:
                continue

            bindings = custom.list_namespaced_custom_object(
                group=group,
                version="v1",
                namespace=policy_ns,
                plural="placementbindings",
            ).get("items", [])

            policysets = custom.list_namespaced_custom_object(
                group=group,
                version="v1beta1",
                namespace=policy_ns,
                plural="policysets",
            ).get("items", [])

            matching_sets = {
                item.get("metadata", {}).get("name")
                for item in policysets
                if policy_name in item.get("spec", {}).get("policies", [])
            }

            selected_clusters = set()
            placement_found = False
            unresolved = False

            for binding in bindings:
                subjects = binding.get("subjects", [])

                bound = any(
                    subject.get("apiGroup") == group
                    and (
                        (
                            subject.get("kind") == "Policy"
                            and subject.get("name") == policy_name
                        )
                        or (
                            subject.get("kind") == "PolicySet"
                            and subject.get("name") in matching_sets
                        )
                    )
                    for subject in subjects
                )

                if not bound:
                    continue

                ref = binding.get("placementRef", {})

                if (
                    ref.get("kind") != "Placement"
                    or ref.get("apiGroup") != cluster_group
                ):
                    unresolved = True
                    continue

                placement_name = ref.get("name", "")

                if not placement_name:
                    unresolved = True
                    continue

                placement_found = True

                decisions = custom.list_namespaced_custom_object(
                    group=cluster_group,
                    version="v1beta1",
                    namespace=policy_ns,
                    plural="placementdecisions",
                    label_selector=(
                        "cluster.open-cluster-management.io/placement="
                        + placement_name
                    ),
                ).get("items", [])

                if not decisions:
                    unresolved = True

                for decision in decisions:
                    for entry in decision.get("status", {}).get("decisions", []):
                        cluster = entry.get("clusterName")

                        if cluster:
                            selected_clusters.add(cluster)

            overlap = (
                selected_clusters.intersection(target_clusters)
                if target_clusters
                else selected_clusters
            )

            if unresolved or not placement_found:
                uncertainties.append(
                    f"Policy/{policy_ns}/{policy_name}: "
                    "placement could not be fully resolved."
                )

            if not overlap:
                continue

            for inner_name, remediation, compliance, obj in matches:
                findings.append(
                    PolicyEvidence(
                        name=policy_name,
                        namespace=policy_ns,
                        configuration_policy=inner_name,
                        remediation_action=remediation,
                        compliance_type=compliance,
                        clusters=tuple(sorted(overlap)),
                        desired_object=obj,
                    )
                )

        return PolicyInspection(
            findings=findings,
            uncertainties=uncertainties,
        )

    except Exception as exc:
        log.warning(
            "OCM Policy inspection failed: %s",
            type(exc).__name__,
        )

        return PolicyInspection(error=str(exc))


def _resolve_configpolicy_conflict(
    kind: str,
    name: str,
    namespace: str,
    target_clusters: list[str] | None = None,
) -> str:
    """Preserve the legacy relationship report interface."""

    inspection = inspect_configpolicy_targets(
        kind,
        name,
        namespace,
        target_clusters,
    )

    if inspection.error is not None:
        return (
            "Could not complete OCM Policy inspection: "
            + inspection.error
        )

    findings = []

    for evidence in inspection.findings:
        level = (
            "POTENTIAL_CONFLICT"
            if evidence.remediation_action == "enforce"
            else "SHARED_TARGET"
        )

        findings.append((
            level,
            f"Policy/{evidence.namespace}/{evidence.name} "
            f"(ConfigurationPolicy: {evidence.configuration_policy}, "
            f"remediationAction: {evidence.remediation_action}, "
            f"complianceType: {evidence.compliance_type}, "
            f"clusters: {', '.join(evidence.clusters)}) "
            f"[{level}]",
        ))

    uncertainties = inspection.uncertainties

    messages = []

    if findings:
        severity = (
            "POTENTIAL_CONFLICT"
            if any(level == "POTENTIAL_CONFLICT"
                   for level, _ in findings)
            else "SHARED_TARGET"
        )

        messages.append(
            f"Warning: {severity}: Existing OCM Policies "
            f"target {kind}/{name} in {namespace}:"
        )

        messages.extend(
            f"  - {message}" for _, message in findings
        )

        messages.append(
            "  Overlapping policy targets do not by themselves "
            "prove incompatible desired values."
        )

    if uncertainties:
        messages.append("Policy inspection incomplete:")
        messages.extend(
            f"  - {message}" for message in uncertainties
        )

    if not messages:
        return (
            f"No enabled OCM Policy with a resolved overlapping "
            f"placement targets {kind}/{name} in {namespace}."
        )

    return "\n".join(messages)



# ---------------------------------------------------------------------------
# Resolver 2: ArgoCD Application conflict
# ---------------------------------------------------------------------------

def _dest_matches_clusters(dest: dict, target_clusters: list[str] | None) -> bool:
    """
    Check if an ArgoCD Application's destination matches any of the target clusters.
    Uses best-effort substring matching — ArgoCD cluster names may differ from ACM names.
    Errs on the side of inclusion (raise suspicion when uncertain).
    """
    if not target_clusters:
        return True
    dest_name   = dest.get("name", "")
    dest_server = dest.get("server", "")
    for cluster in target_clusters:
        if cluster in dest_name or cluster in dest_server:
            return True
        if dest_name and dest_name in cluster:
            return True
    # Could not confirm destination — still flag it (raise suspicion to be safe)
    if dest_name in ("in-cluster", "", "https://kubernetes.default.svc"):
        # local cluster — may still be relevant
        return True
    return False


def _resolve_argocd_conflict(
    kind: str, name: str, namespace: str,
    target_clusters: list[str] | None = None
) -> str:
    """
    Scan ArgoCD Application resources on the hub for ones that already manage
    the same object via Application.status.resources (populated after first sync).

    target_clusters: when provided, filter to Applications whose destination
    matches one of the targeted clusters. Best-effort name matching.
    When destination is ambiguous, Application is still flagged (raise suspicion).

    Only catches ArgoCD on the hub. Standalone ArgoCD per cluster needs cluster-proxy.
    """
    _ensure_log_level()
    prefix = f"[argocd_conflict kind={kind} name={name} ns={namespace!r}]"
    log.info("%s --- starting scan --- target_clusters=%s", prefix, target_clusters)

    try:
        k8s = _k8s_client()
        custom = k8s.CustomObjectsApi()

        try:
            apps = custom.list_cluster_custom_object(
                group="argoproj.io",
                version="v1alpha1",
                plural="applications",
            )
        except Exception as e:
            if "404" in str(e) or "not found" in str(e).lower():
                log.info("%s ArgoCD CRDs not installed on hub — skipping", prefix)
                return "ℹ️ ArgoCD not installed on hub — Application conflict check skipped."
            raise

        items = apps.get("items", [])
        log.info("%s found %d ArgoCD Application(s) on hub", prefix, len(items))

        findings = []
        for app in items:
            app_name     = app.get("metadata", {}).get("name", "")
            app_ns       = app.get("metadata", {}).get("namespace", "")
            dest         = app.get("spec", {}).get("destination", {})
            dest_cluster = dest.get("name", dest.get("server", "unknown"))
            sync_status  = app.get("status", {}).get("sync", {}).get("status", "unknown")
            resources    = app.get("status", {}).get("resources", [])

            if not _dest_matches_clusters(dest, target_clusters):
                log.debug("%s skipping Application/%s — destination %s not in target clusters",
                          prefix, app_name, dest_cluster)
                continue

            log.debug("%s checking Application/%s ns=%s dest=%s sync=%s resources=%d",
                      prefix, app_name, app_ns, dest_cluster, sync_status, len(resources))

            for i, res in enumerate(resources):
                res_kind   = res.get("kind", "")
                res_name   = res.get("name", "")
                res_ns     = res.get("namespace", "")
                res_sync   = res.get("status", "unknown")
                res_health = res.get("health", {}).get("status", "unknown")

                log.debug("%s   resource[%d]: kind=%s name=%s ns=%s sync=%s health=%s",
                          prefix, i, res_kind, res_name, res_ns, res_sync, res_health)

                if res_kind == kind and res_name == name and res_ns == namespace:
                    log.info("%s *** SHARED_TARGET *** Application/%s ns=%s dest=%s "
                             "manages kind=%s name=%s sync=%s health=%s",
                             prefix, app_name, app_ns, dest_cluster,
                             res_kind, res_name, res_sync, res_health)
                    findings.append(
                        f"`Application/{app_name}` (namespace: {app_ns}, "
                        f"destination: {dest_cluster}, sync: {res_sync}, "
                        f"health: {res_health}) [SHARED_TARGET]"
                    )

        if findings:
            msg = (
                f"⚠️ SHARED_TARGET: ArgoCD Applications on hub also manage "
                f"`{kind}/{name}` in `{namespace}`:\n"
                + "\n".join(f"  - {f}" for f in findings)
                + "\n  ACM Policy enforcement may fight with ArgoCD sync."
                + "\n  ⚠️ Standalone ArgoCD on managed clusters not checked (requires cluster-proxy)."
            )
            log.info("%s result: %d finding(s)", prefix, len(findings))
            return msg

        log.info("%s result: no ArgoCD conflicts found", prefix)
        return (
            f"✅ No ArgoCD Applications on hub manage `{kind}/{name}` in `{namespace}`.\n"
            f"  ⚠️ Standalone ArgoCD on managed clusters not checked (requires cluster-proxy)."
        )

    except Exception as e:
        log.warning("%s scan failed: %s", prefix, e)
        return f"Could not scan ArgoCD Applications: {e}"


# ---------------------------------------------------------------------------
# Resolver 3: ManifestWork inspection
# ---------------------------------------------------------------------------

def _resolve_manifestwork(cluster: str, kind: str, name: str, namespace: str) -> str:
    """
    Check whether an active ManifestWork in the cluster's namespace on the hub
    is already delivering this object directly.

    Note: ManifestWork delivers policy framework artifacts, not always the target
    object itself. Finding a match is strong evidence; not finding one does not
    mean no policy enforces this object (governance controllers evaluate and
    apply policies without a ManifestWork per target object).
    """
    _ensure_log_level()
    prefix = f"[manifestwork cluster={cluster} kind={kind} name={name} ns={namespace!r}]"
    log.info("%s --- starting scan in namespace=%s ---", prefix, cluster)

    try:
        k8s = _k8s_client()
        custom = k8s.CustomObjectsApi()

        mws = custom.list_namespaced_custom_object(
            group="work.open-cluster-management.io",
            version="v1",
            namespace=cluster,
            plural="manifestworks",
        )
        items = mws.get("items", [])
        log.info("%s found %d ManifestWork(s) in namespace=%s", prefix, len(items), cluster)

        matches = []
        for mw in items:
            mw_name   = mw.get("metadata", {}).get("name", "")
            manifests = mw.get("spec", {}).get("workload", {}).get("manifests", [])

            log.debug("%s checking ManifestWork/%s manifests=%d", prefix, mw_name, len(manifests))

            for i, manifest in enumerate(manifests):
                m_kind = manifest.get("kind", "")
                m_name = manifest.get("metadata", {}).get("name", "")
                m_ns   = manifest.get("metadata", {}).get("namespace", "")

                log.debug("%s   manifest[%d]: kind=%s name=%s ns=%s",
                          prefix, i, m_kind, m_name, m_ns)

                if m_kind == kind and m_name == name and m_ns == namespace:
                    log.info("%s *** SHARED_TARGET *** ManifestWork/%s delivers %s/%s to %s",
                             prefix, mw_name, kind, name, cluster)
                    matches.append(f"`ManifestWork/{mw_name}` [SHARED_TARGET]")

        if matches:
            msg = (
                f"⚠️ SHARED_TARGET: "
                + ", ".join(matches)
                + f" is already delivering `{kind}/{name}` in `{namespace}` "
                  f"to cluster `{cluster}`. "
                  "Another ACM policy is actively managing this object. "
                  "This PR creates a second controller on the same object."
            )
            log.info("%s result: %d ManifestWork match(es)", prefix, len(matches))
            return msg

        log.info("%s result: no ManifestWork match found", prefix)
        return (
            f"✅ No ManifestWork is directly delivering `{kind}/{name}` in `{namespace}` "
            f"to cluster `{cluster}`. Note: governance controllers may still enforce "
            "this object without a direct ManifestWork delivery."
        )

    except Exception as e:
        log.warning("%s scan failed: %s", prefix, e)
        return f"Could not scan ManifestWorks for cluster `{cluster}`: {e}"


# ---------------------------------------------------------------------------
# Resolver 4: cluster-proxy — full object fetch (managedFields + data content)
# ---------------------------------------------------------------------------

def _proxy_base() -> str:
    """Return the configured HTTPS Cluster Proxy endpoint."""
    from urllib.parse import urlsplit
    from app.config import get_settings

    base = get_settings().cluster_proxy_base_url.rstrip("/")
    parsed = urlsplit(base)

    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path
    ):
        raise ValueError(
            "CLUSTER_PROXY_BASE_URL must be an HTTPS origin"
        )

    return base


def _proxy_ssl_context():
    """Create a verified TLS context for Cluster Proxy."""
    import ssl
    from app.config import get_settings

    ca_file = get_settings().cluster_proxy_ca_file

    return ssl.create_default_context(
        cafile=ca_file or None
    )

# Kind → (api_group, api_version, plural, namespaced)
_KIND_API = {
    "ConfigMap":            ("",                                   "v1",  "configmaps",            True),
    "Secret":               ("",                                   "v1",  "secrets",               True),
    "Pod":                  ("",                                   "v1",  "pods",                  True),
    "Service":              ("",                                   "v1",  "services",              True),
    "Namespace":            ("",                                   "v1",  "namespaces",            False),
    "Deployment":           ("apps",                               "v1",  "deployments",           True),
    "DaemonSet":            ("apps",                               "v1",  "daemonsets",            True),
    "StatefulSet":          ("apps",                               "v1",  "statefulsets",          True),
    "ImageDigestMirrorSet": ("config.openshift.io",                "v1",  "imagedigestmirrorsets", False),
    "ImageTagMirrorSet":    ("config.openshift.io",                "v1",  "imagetagmirrorsets",    False),
    "APIServer":            ("config.openshift.io",                "v1",  "apiservers",            False),
    "OAuth":                ("config.openshift.io",                "v1",  "oauths",                False),
    "MachineConfig":        ("machineconfiguration.openshift.io",  "v1",  "machineconfigs",        False),
}


def _proxy_token(cluster: str) -> str:
    k8s = _k8s_client()
    core = k8s.CoreV1Api()
    secret = core.read_namespaced_secret(name="pr-analyzer", namespace=cluster)
    raw = secret.data.get("token", "")
    return base64.b64decode(raw).decode()


def _proxy_url(cluster: str, kind: str, name: str, namespace: str) -> str | None:
    entry = _KIND_API.get(kind)
    if not entry:
        return None
    api_group, api_version, plural, namespaced = entry
    base = (
        f"{_proxy_base()}/{cluster}/apis/{api_group}/{api_version}"
        if api_group
        else f"{_proxy_base()}/{cluster}/api/{api_version}"
    )
    if namespaced and namespace:
        return f"{base}/namespaces/{namespace}/{plural}/{name}"
    return f"{base}/{plural}/{name}"


def _fetch_object_from_cluster(cluster: str, namespace: str, kind: str, name: str) -> str:
    """
    Fetch the full object from a managed cluster via cluster-proxy.

    managedFields = supporting evidence (not proof of active reconciliation).
    Raises SHARED_TARGET suspicion when another manager appears.
    Returns current data/spec content for comparison with what the PR proposes.
    """
    _ensure_log_level()
    prefix = f"[fetch_from_cluster cluster={cluster} kind={kind} name={name} ns={namespace!r}]"
    log.info("%s --- starting cluster-proxy fetch ---", prefix)

    try:
        url = _proxy_url(cluster, kind, name, namespace)
    except ValueError:
        return "Invalid Cluster Proxy endpoint configuration."
    if url is None:
        msg = (
            f"Kind `{kind}` not in known API map — cannot build cluster-proxy URL. "
            "Add it to _KIND_API in acm_relationships.py."
        )
        log.warning("%s %s", prefix, msg)
        return msg

    log.debug("%s proxy URL: %s", prefix, url)

    try:
        token = _proxy_token(cluster)
        if not token or not token.strip():
            raise ValueError("ManagedServiceAccount token is empty")
        log.debug("%s token read from Secret/pr-analyzer in ns=%s (len=%d)",
                  prefix, cluster, len(token))
    except Exception as e:
        msg = (
            f"Could not read pr-analyzer token from Secret in namespace `{cluster}`: {e}. "
            "Ensure the ManagedServiceAccount is created and the token has been synced."
        )
        log.warning("%s %s", prefix, msg)
        return msg

    try:
        resp = httpx.get(
            url,
            headers={"Authorization": f"Bearer {token}"},
            verify=_proxy_ssl_context(),
            follow_redirects=False,
            trust_env=False,
            timeout=15,
        )
        log.debug("%s HTTP status: %s", prefix, resp.status_code)

        if resp.status_code == 401:
            return (
                f"401 Unauthorized — Cluster Proxy authentication "
                f"failed for cluster `{cluster}`. "
                "Check the ManagedServiceAccount token."
            )

        if resp.status_code == 403:
            return (
                f"403 Forbidden — pr-analyzer lacks permission "
                f"to read `{kind}/{name}` on cluster `{cluster}`."
            )

        if resp.status_code == 404:
            try:
                status = resp.json()
            except ValueError:
                status = {}

            details = (
                status.get("details") or {}
                if isinstance(status, dict)
                else {}
            )

            if (
                isinstance(status, dict)
                and status.get("kind") == "Status"
                and status.get("reason") == "NotFound"
                and status.get("code") == 404
                and isinstance(details, dict)
                and details.get("name") == name
                and details.get("kind") == _KIND_API[kind][2]
                and (details.get("group") or "") == _KIND_API[kind][0]
            ):
                return (
                    f"`{kind}/{name}` not found on cluster "
                    f"`{cluster}`. Object is currently absent."
                )

            return (
                f"404 from Cluster Proxy for `{kind}/{name}` "
                f"on `{cluster}` — resource absence could not "
                "be verified. Check the proxy route and API."
            )

        resp.raise_for_status()
        obj = resp.json()

        if (
            not isinstance(obj, dict)
            or obj.get("kind") != kind
            or obj.get("metadata", {}).get("name") != name
            or (
                _KIND_API[kind][3]
                and obj.get("metadata", {}).get("namespace")
                    != namespace
            )
        ):
            return (
                "Cluster Proxy returned an unexpected resource "
                "identity; inspection could not be completed."
            )
        log.debug("%s raw object keys: %s", prefix, list(obj.keys()))

        meta          = obj.get("metadata", {})
        managed_fields = meta.get("managedFields", [])
        owner_refs    = meta.get("ownerReferences", [])
        data          = obj.get("data", obj.get("spec", {}))

        log.info("%s found — managedFields=%d ownerRefs=%d data_keys=%s",
                 prefix, len(managed_fields), len(owner_refs),
                 list(data.keys()) if data else [])

        for mf in managed_fields:
            log.debug("%s   managedField: manager=%s op=%s time=%s",
                      prefix, mf.get("manager"), mf.get("operation"), mf.get("time"))
        for ref in owner_refs:
            log.debug("%s   ownerRef: kind=%s name=%s controller=%s",
                      prefix, ref.get("kind"), ref.get("name"), ref.get("controller"))

        lines = [f"**Object:** `{kind}/{name}` on cluster `{cluster}`"]

        if managed_fields:
            lines.append(
                "\n**managedFields** (supporting evidence — who has written to this object; "
                "not proof of active reconciliation):"
            )
            for mf in managed_fields:
                lines.append(
                    f"  - `{mf.get('manager', 'unknown')}` "
                    f"({mf.get('operation', '?')}, {mf.get('time', '?')}) [SHARED_TARGET]"
                )
        else:
            lines.append("\n**managedFields:** none recorded")

        if owner_refs:
            lines.append("\n**ownerReferences:**")
            for ref in owner_refs:
                lines.append(
                    f"  - {ref.get('kind')}/{ref.get('name')} "
                    f"(controller={ref.get('controller', False)})"
                )
        else:
            lines.append("\n**ownerReferences:** none")

        if kind == "Secret":
            lines.append("\n**Secret content:** REDACTED")
        elif data:
            lines.append(f"\n**Current content keys:** {list(data.keys())}")
            for k, v in data.items():
                v_str = str(v)
                truncated = v_str[:500] + "..." if len(v_str) > 500 else v_str
                lines.append(f"\n**data.{k}:**\n```\n{truncated}\n```")

        result = "\n".join(lines)
        log.info("%s returning %d chars", prefix, len(result))
        return result

    except Exception as e:
        log.warning("%s cluster-proxy fetch failed: %s", prefix, e)
        return f"cluster-proxy fetch failed for `{kind}/{name}` on `{cluster}`: {e}"


# ---------------------------------------------------------------------------
# Pre-agent deterministic relationship check
# Runs before the agent — essential safety checks not left to LLM discretion
# ---------------------------------------------------------------------------

def check_relationships_pre_agent(diff: str, clusters: list[str]) -> str:
    """
    Run ALL relationship checks for target objects identified in the diff.
    Called by runner.py before the agent runs — always executes regardless
    of LLM reasoning.

    Extracts target objects from ConfigurationPolicy object-templates,
    then for each object:
      - Hub-side: configpolicy conflict, argocd conflict, manifestwork (per cluster)
      - cluster-proxy: full object fetch (managedFields, ownerRefs, current data)

    Returns a formatted findings string, empty if no targets found.
    """
    _ensure_log_level()
    log.info("[pre_agent_relationships] starting — clusters=%s", clusters)

    targets = _extract_configpolicy_targets(diff)
    if not targets:
        log.info("[pre_agent_relationships] no ConfigurationPolicy targets found in diff")
        return ""

    log.info("[pre_agent_relationships] found %d target object(s): %s", len(targets), targets)

    sections = []
    for kind, name, namespace in targets:
        obj_id = f"`{kind}/{name}`" + (f" in `{namespace}`" if namespace else " (cluster-scoped)")
        lines = [f"\n### Relationship check: {obj_id}"]

        # Hub-side checks (run once per object)
        lines.append(
            _resolve_configpolicy_conflict(
                kind, name, namespace,
                target_clusters=clusters,
            )
        )
        lines.append(_resolve_argocd_conflict(kind, name, namespace, target_clusters=clusters))

        # Per-cluster checks
        for cluster in clusters:
            lines.append(_resolve_manifestwork(cluster, kind, name, namespace))
            lines.append(_fetch_object_from_cluster(cluster, namespace, kind, name))

        sections.append("\n".join(lines))

    if not sections:
        return ""

    header = "## Pre-merge Relationship Findings\n"
    return header + "\n".join(sections)


# ---------------------------------------------------------------------------
# function_tool wrappers — available for agent deep-dive investigation
# ---------------------------------------------------------------------------

def _tool_resolve_configpolicy_conflict(kind: str, name: str, namespace: str) -> str:
    """
    Check whether another ACM ConfigurationPolicy on the hub already targets
    the same object (kind/name/namespace). Raises suspicion even for inform-mode.

    kind: Kubernetes resource kind (e.g. "ConfigMap")
    name: resource name (e.g. "cluster-monitoring-config")
    namespace: resource namespace (empty string for cluster-scoped resources)
    """
    return _resolve_configpolicy_conflict(kind, name, namespace)


def _tool_resolve_argocd_conflict(kind: str, name: str, namespace: str) -> str:
    """
    Check whether an ArgoCD Application on the hub already manages the same object.
    Filters by destination cluster when called from pre-agent context.

    kind: Kubernetes resource kind
    name: resource name
    namespace: resource namespace
    """
    return _resolve_argocd_conflict(kind, name, namespace)


def _tool_resolve_manifestwork(cluster: str, kind: str, name: str, namespace: str) -> str:
    """
    Check whether a ManifestWork in the cluster's namespace on the hub
    is already delivering this object to that cluster.

    cluster: managed cluster name (e.g. "dsf-mc")
    kind: Kubernetes resource kind
    name: resource name
    namespace: resource namespace
    """
    return _resolve_manifestwork(cluster, kind, name, namespace)


def _tool_fetch_object_from_cluster(
    cluster: str, namespace: str, kind: str, name: str
) -> str:
    """
    Fetch the full object from a managed cluster via cluster-proxy.
    Returns managedFields, ownerReferences, and current data/spec content.

    cluster: managed cluster name (e.g. "dsf-mc")
    namespace: object namespace (empty string for cluster-scoped resources)
    kind: resource kind — must be in known list (ConfigMap, Secret, Deployment,
          ImageDigestMirrorSet, MachineConfig, APIServer, OAuth, etc.)
    name: resource name
    """
    return _fetch_object_from_cluster(cluster, namespace, kind, name)


resolve_configpolicy_conflict = function_tool(_tool_resolve_configpolicy_conflict)
resolve_argocd_conflict       = function_tool(_tool_resolve_argocd_conflict)
resolve_manifestwork          = function_tool(_tool_resolve_manifestwork)
fetch_object_from_cluster     = function_tool(_tool_fetch_object_from_cluster)

ALL_RELATIONSHIP_SKILLS = [
    resolve_configpolicy_conflict,
    resolve_argocd_conflict,
    resolve_manifestwork,
    fetch_object_from_cluster,
]
