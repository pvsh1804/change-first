# Offline Controller Conflict Test Harness

## Purpose

Validate deterministic SHARED_TARGET detection and
controller conflict assessment without accessing a live
GitHub repository, Kubernetes cluster or LLM service.

The harness executes the actual Change-First resource
assessment pipeline using synthetic Kubernetes resources
and mocked external API responses.

## Run the harness

From the repository root:

```sh
python -m pytest tests/test_shared_target_harness.py -v
```

Run the complete regression suite:

```sh
python -m pytest -q
```

## Fixtures

| File | Purpose |
| --- | --- |
| configmap-base.yaml | Original Git configuration |
| configmap-head.yaml | Proposed Git configuration |
| configmap-live.yaml | Simulated deployed configuration |
| managed-clusters.yaml | Managed cluster inventory |
| argocd-applications.yaml | Argo CD controller relationships |
| ocm-policies.yaml | OCM governance policy scenarios |
| placement-bindings.yaml | Policy placement relationships |
| placement-decisions.yaml | Resolved policy destinations |
| manifestworks.yaml | ManifestWork controller scenarios |

## Scenario coverage

| Scenario | Expected risk |
| --- | --- |
| Normal GitOps update | LOW |
| Shared Argo CD target | MEDIUM |
| Conflicting ManifestWork | HIGH |
| Shared Policy target | MEDIUM |
| Conflicting Policy retention | HIGH |
| Compatible Policy enforcement | LOW |
| Inform-only Policy | LOW |
| Disabled Policy exclusion | LOW |
| Shared ManifestWork | MEDIUM |
| CreateOnly ManifestWork | MEDIUM |
| Argo CD cross-cluster isolation | LOW |
| ManifestWork cross-cluster isolation | LOW |
| Proxy unauthorized (401) | UNVERIFIED |
| Proxy forbidden (403) | UNVERIFIED |
| Unverified resource absence (404) | UNVERIFIED |
| Proxy unavailable (503) | UNVERIFIED |

## Offline execution

Kubernetes API responses, proxy HTTP responses,
proxy origin configuration and TLS context setup are mocked.

The production proxy URL builder and MSA token decoding
logic are exercised using a synthetic Kubernetes Secret.

The harness validates API groups, versions, namespaces,
PlacementDecision selectors, proxy destination URLs
and authorization headers.

Mock request validation failures are recorded and
checked during fixture teardown.

Socket connection and DNS resolution guards detect
unexpected network access during scenario execution.

The actual controller discovery, resource extraction,
compatibility evaluation, state comparison, risk
assessment and structured reporting logic are exercised.

## Validation results

- Existing regression baseline: 339 passing tests
- New offline integration scenarios: 16 passing tests
- Complete regression suite: 355 passing tests
- No regression failures

## Limitations

Fixtures are synthetic and currently focus on ConfigMap
updates within the supported deterministic assessment scope.

The harness does not establish live infrastructure
compatibility or prove actual controller reconciliation.

Complete ACM Search replacement and fresh upstream OCM
installation validation remain separate release requirements.
