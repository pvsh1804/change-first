# Change-First API Compatibility Audit

## Status

This document describes the preliminary upstream OCM
compatibility implementation based on the agent-sandbox branch.

The supported deterministic ConfigMap assessment workflow
has been tested against an OCM hub, a kind managed cluster,
and Argo CD.

Complete ACM Search replacement remains a release blocker.

## 1. Objective

Enable Change-First to perform pre-merge Kubernetes resource
assessments using upstream Open Cluster Management APIs and
standard Kubernetes APIs, without requiring Red Hat ACM Search.

The objective is not to remove legitimate external integrations
such as GitHub and Argo CD.

## 2. Upstream OCM Core APIs

| API group | Version | Resource | Purpose |
|---|---|---|---|
| cluster.open-cluster-management.io | v1 | ManagedCluster | Cluster discovery and selector evaluation |
| cluster.open-cluster-management.io | v1beta1 | PlacementDecision | Resolve selected managed clusters |
| work.open-cluster-management.io | v1 | ManifestWork | Inspect delivered workload relationships |

These APIs belong to upstream OCM.

The current Placement evaluation is limited and does not
fully reproduce the OCM Placement scheduling algorithm.

## 3. OCM Governance and Add-on Dependencies

| API group or component | Version | Resource or service |
|---|---|---|
| policy.open-cluster-management.io | v1 | Policy |
| policy.open-cluster-management.io | v1 | PlacementBinding |
| policy.open-cluster-management.io | v1beta1 | PolicySet |
| authentication.open-cluster-management.io | v1beta1 | ManagedServiceAccount |
| Cluster Proxy | Add-on service | Managed cluster API connectivity |

These components belong to the wider upstream OCM ecosystem
but require additional installation and configuration.

ConfigurationPolicy definitions are also inspected as part
of governance policy resource relationships.

ManagedServiceAccount provides authentication credentials.
Cluster Proxy provides connectivity to managed cluster APIs.

## 4. Standard Kubernetes APIs

Change-First uses standard Kubernetes APIs for resource
retrieval, authentication and schema validation.

Relevant API endpoints include:

- /api/{version}
- /apis/{group}
- /apis/{group}/{version}
- /openapi/v3/api/{version}
- /openapi/v3/apis/{group}/{version}

The structured live resource implementation validates
resource identity and distinguishes authentication,
authorization, connectivity and resource absence.

Secret payload retrieval is intentionally disabled in
the structured live resource implementation.

## 5. External Integrations

| Integration | API | Compatibility decision |
|---|---|---|
| Argo CD | argoproj.io/v1alpha1 Application | Retain |
| GitHub | REST API | Retain |
| OpenAI-compatible provider | Model inference API | Optional execution for supported deterministic assessments |
| Agent Sandbox | agents.x-k8s.io/v1beta1 | Separate deployment dependency |
| OpenShift | route.openshift.io/v1 | Provide a standard Kubernetes alternative |

Argo CD and GitHub are intentional external integrations,
not ACM-specific dependencies.

## 6. Remaining ACM Search Dependency

Source file:

    app/skills/acm_cluster.py

Endpoint:

    https://search-search-api.open-cluster-management.svc.cluster.local:4010/searchapi/graphql

The following functions still depend on ACM Search:

- _search_resources()
- _fetch_object_on_cluster()
- _check_object_ownership()

The fetch_object_on_cluster and check_object_ownership
tools remain registered in ALL_TIER2_SKILLS.

### Existing limitations

- TLS certificate verification is disabled.
- Search queries are limited to 20 results.
- Failed requests can return an empty result.
- Resource selection uses the first returned item.
- Ownership indicators can be classified as conflicts
  without comparing desired resource states.

An empty Search result does not establish resource absence.

### Proposed replacement

For hub resources, use the standard Kubernetes API.

For managed cluster resources, use Cluster Proxy with
ManagedServiceAccount authentication and verified TLS.

Reuse the structured resource retrieval implementation:

    app/skills/live_resource.py

Reuse controller relationship evidence from:

    app/skills/acm_relationships.py
    app/skills/manifestwork_resolver.py
    app/skills/argocd_resolver.py
    app/skills/argocd_controller.py
    app/skills/controller_compatibility.py

Controller relationships must be evaluated using resource
identity, controller intent, live state and available
evidence rather than ownership annotations alone.

The replacement must preserve explicit uncertainty when
evidence cannot be retrieved or verified.

## 7. GitHub API Dependencies

The GitHub client retrieves:

- Pull request metadata.
- Pull request diffs.
- Paginated changed-file listings.
- Manifest contents at specific commit SHAs.

It also publishes assessment comments.

Repository access must permit pull request inspection,
comment publication and reading manifest contents.

The current implementation verifies head manifest integrity
and checks whether PR commit references change during retrieval.

General merge-base handling and final pre-publication
revision validation remain areas for improvement.

## 8. Deployment Compatibility Findings

The existing deployment configuration requires additional
work before it can be used unchanged on a standard kind
cluster.

Identified issues include:

- OpenShift Route dependency.
- Namespace inconsistencies between deployment resources.
- ManagedServiceAccount namespace differences.
- Broad managed cluster view permissions.
- Missing deterministic and Cluster Proxy settings in
  the example environment configuration.
- Required AI configuration fields even when LLM execution
  is disabled.
- Existing container image references that do not contain
  the preliminary implementation.

The upstream development guide therefore documents local
execution separately from the existing OpenShell deployment.

## 9. Validation Evidence

Implementation baseline: 26c32eb

Baseline correction commit: 4adeddb

Preliminary implementation commit: 62635d8

Regression test results:

| Test environment | Passed | Failed |
|---|---:|---:|
| Original baseline | 34 | 5 |
| Preliminary implementation before baseline corrections | 334 | 5 |
| Preliminary implementation after baseline corrections | 339 | 0 |
| Independent clean worktree | 339 | 0 |

The supported deterministic workflow has been exercised
against real GitHub pull requests and live OCM and Argo CD
resources.

The assessment path was invoked programmatically.
Automatic live webhook delivery has not yet been validated.

Passing regression tests does not establish complete
upstream OCM compatibility.

## 10. Remaining Release Requirements

- Replace all runtime ACM Search dependencies.
- Validate the replacement without ACM Search installed.
- Complete the dedicated offline SHARED_TARGET test harness.
- Improve unsupported-resource handling.
- Complete Placement blast radius integration.
- Review and restrict deployment RBAC.
- Validate GitHub merge-base handling.
- Reproduce installation on a fresh OCM hub and kind spoke.
- Validate automatic webhook delivery end to end.

This document remains preliminary until these requirements
are addressed and the implementation is reviewed.
