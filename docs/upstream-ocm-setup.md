# Change-First with Upstream OCM and kind

## Status

This guide documents the preliminary upstream OCM development
environment for Change-First.

The supported deterministic ConfigMap assessment workflow has
been tested with real GitHub pull requests, an upstream OCM hub,
a kind managed cluster, and Argo CD.

The complete fresh-cluster installation procedure still requires
independent validation.

ACM Search replacement remains a release blocker.

For the existing OpenShell deployment, refer to
[OpenShell deployment](../deploy/openshell.md).

For API dependencies and compatibility limitations, refer to
[API Compatibility Audit](api-compatibility-audit.md).

## 1. Architecture

Change-First performs pre-merge assessment of Kubernetes
configuration changes proposed through GitHub pull requests.

The upstream development architecture consists of:

- GitHub for pull request metadata and manifest retrieval.
- Change-First for deterministic resource assessment.
- An upstream OCM hub for cluster and controller evidence.
- A kind managed cluster acting as the spoke.
- ManagedServiceAccount for managed cluster authentication.
- Cluster Proxy for managed cluster API connectivity.
- OCM governance policies and ManifestWork for resource relationships.
- Argo CD for GitOps controller relationships.
- SQLite for assessment evidence persistence.

The supported deterministic assessment path does not require
LLM execution.

## 2. Prerequisites

Install the following tools before configuring the environment.

| Component | Previously tested version |
|---|---|
| Python | 3.10.12 |
| kind | v0.33.0 |
| kubectl client | v1.37.1 |
| clusteradm | v1.3.1-0-g90bdc31 |
| OCM bundle | 1.3.1 |
| Helm | v3.22.2 |
| ManagedServiceAccount chart | 0.12.0 |
| Cluster Proxy chart | 0.13.0 |

Additional requirements:

- A running Docker-compatible container runtime.
- Git and access to the Change-First repository.
- GitHub repository credentials.
- Sufficient CPU, memory and disk space for two kind clusters.
- Network access for initial installation and image downloads.

The previous development environment used WSL2 with Docker Desktop.

Verify the installed tools:

```bash
docker version
kind version
kubectl version --client
clusteradm version
helm version --short
python3 --version
```

## 3. Create the hub and spoke clusters

The following fresh-installation commands are proposed
for reproducing the development topology.

Do not recreate clusters if they already exist.

```bash
kind get clusters
kubectl config get-contexts
```

For a new environment:

```bash
kind create cluster --name hub
kind create cluster --name ocm-managed
```

The expected Kubernetes contexts are:

- kind-hub
- kind-ocm-managed

The previously tested hub used Kubernetes v1.37.0.
The managed cluster used Kubernetes v1.36.4.

The commands above use the default kind node image.
Pin compatible node images when reproducing exact versions.

Verify both clusters:

```bash
kubectl --context kind-hub get nodes
kubectl --context kind-ocm-managed get nodes
```

Both clusters must be reachable before continuing.

## 4. Initialize the OCM hub

Follow the upstream OCM installation documentation:

https://open-cluster-management.io/

The proposed initialization command is:

```bash
clusteradm init --context kind-hub --wait
```

Retrieve the generated join instructions securely:

```bash
clusteradm get token --context kind-hub
```

The join token is sensitive and must not be committed,
logged publicly or included in documentation.

Use the generated join command with:

- Managed cluster name: ocm-managed
- Managed cluster context: kind-ocm-managed

For a kind-to-kind topology, check the hub API endpoint
reachability and the clusteradm --force-internal-endpoint
option before joining.

Inspect pending certificate signing requests:

```bash
kubectl --context kind-hub get csr
```

Verify that the registration request belongs to the
intended managed cluster before accepting it.

```bash
clusteradm accept \
  --clusters ocm-managed \
  --context kind-hub
```

Verify registration:

```bash
kubectl --context kind-hub get managedclusters
```

The managed cluster should be accepted, joined and available.

The fresh initialization and registration commands must
be validated against the installed clusteradm version.

## 5. Configure the test namespace and cluster selection

The upstream configuration files assume the following names:

- Managed cluster: ocm-managed
- ManagedClusterSet: default
- Hub namespace: change-test
- Managed resource namespace: change-test
- Additional resolver test namespace: ocm-resolver-test

Create the required namespaces if they do not exist:

```bash
kubectl --context kind-hub create namespace change-test \
  --dry-run=client -o yaml | \
  kubectl --context kind-hub apply -f -

kubectl --context kind-ocm-managed create namespace change-test \
  --dry-run=client -o yaml | \
  kubectl --context kind-ocm-managed apply -f -

kubectl --context kind-ocm-managed create namespace ocm-resolver-test \
  --dry-run=client -o yaml | \
  kubectl --context kind-ocm-managed apply -f -
```

Label the managed cluster:

```bash
kubectl --context kind-hub label managedcluster \
  ocm-managed change-test=true --overwrite
```

Verify the default ManagedClusterSet exists and that
the managed cluster belongs to it:

```bash
kubectl --context kind-hub get managedclustersets

kubectl --context kind-hub get managedcluster \
  ocm-managed --show-labels
```

Create the namespace binding:

```bash
kubectl --context kind-hub apply -f - <<'YAML'
apiVersion: cluster.open-cluster-management.io/v1beta2
kind: ManagedClusterSetBinding
metadata:
  name: default
  namespace: change-test
spec:
  clusterSet: default
YAML
```

Verify the binding:

```bash
kubectl --context kind-hub \
  -n change-test get managedclustersetbindings
```

Do not continue until the binding and cluster membership
are correct.

## 6. Enable OCM governance

Install the upstream OCM governance components according
to the OCM bundle and governance installation instructions.

The governance add-ons must be available on the hub before
they can be enabled for the managed cluster.

The following commands were used in the previous environment:

```bash
clusteradm addon enable \
  --names governance-policy-framework \
  --clusters ocm-managed \
  --context kind-hub

clusteradm addon enable \
  --names config-policy-controller \
  --clusters ocm-managed \
  --context kind-hub
```

Verify the add-ons:

```bash
kubectl --context kind-hub \
  get managedclusteraddons -n ocm-managed
```

Verify the governance APIs:

```bash
kubectl --context kind-hub \
  api-resources --api-group=policy.open-cluster-management.io
```

Policy, PlacementBinding and PolicySet resources must
be available for the corresponding relationship checks.

## 7. Install ManagedServiceAccount

Upstream project:

https://github.com/open-cluster-management-io/managed-serviceaccount

The previously tested Helm chart version was 0.12.0,
with application version 1.0.0.

The tested Helm configuration is provided in:

    deploy/upstream-ocm/msa-values.yaml

This configuration targets ocm-managed rather than
installing the add-on on every registered cluster.

Obtain the matching upstream Helm chart and its dependencies
using the installation instructions for that release.

Set MSA_CHART to the local chart directory or verified
chart reference before running:

```bash
helm upgrade --install managed-serviceaccount "$MSA_CHART" \
  --kube-context kind-hub \
  --namespace open-cluster-management \
  --create-namespace \
  -f deploy/upstream-ocm/msa-values.yaml
```

The Helm command is a proposed reproduction command.
Confirm the chart installation requirements before use.

Verify the CRD and add-on:

```bash
kubectl --context kind-hub get crd \
  managedserviceaccounts.authentication.open-cluster-management.io

kubectl --context kind-hub \
  -n ocm-managed get managedclusteraddons
```

Create the Change-First ManagedServiceAccount:

```bash
kubectl --context kind-hub apply \
  -f deploy/upstream-ocm/ocm-pr-analyzer-msa.yaml
```

Verify the ManagedServiceAccount:

```bash
kubectl --context kind-hub \
  -n ocm-managed get managedserviceaccount pr-analyzer
```

Verify the associated token Secret exists without
displaying its contents:

```bash
kubectl --context kind-hub \
  -n ocm-managed get secret pr-analyzer
```

The tested configuration enables automatic token rotation
with a validity period of 24 hours.

## 8. Configure restricted managed cluster RBAC

Apply the provided ManifestWork:

```bash
kubectl --context kind-hub apply \
  -f deploy/upstream-ocm/ocm-pr-analyzer-rbac.yaml
```

Verify its status:

```bash
kubectl --context kind-hub \
  -n ocm-managed get manifestwork pr-analyzer-proxy-rbac
```

The ManifestWork grants get and list permissions for
ConfigMaps in the following managed cluster namespaces:

- change-test
- ocm-resolver-test

The tested ServiceAccount namespace is:

    open-cluster-management-managed-serviceaccount

Verify that this matches the installed add-on configuration.

```bash
kubectl --context kind-ocm-managed \
  -n open-cluster-management-managed-serviceaccount \
  get serviceaccount pr-analyzer
```

Check authorization using ServiceAccount impersonation:

```bash
MSA_USER=system:serviceaccount:open-cluster-management-managed-serviceaccount:pr-analyzer

kubectl --context kind-ocm-managed auth can-i \
  get configmaps -n change-test --as="$MSA_USER"

kubectl --context kind-ocm-managed auth can-i \
  get secrets -n change-test --as="$MSA_USER"

kubectl --context kind-ocm-managed auth can-i \
  create configmaps -n change-test --as="$MSA_USER"

kubectl --context kind-ocm-managed auth can-i \
  patch configmaps -n change-test --as="$MSA_USER"

kubectl --context kind-ocm-managed auth can-i \
  get configmaps -n default --as="$MSA_USER"
```

Expected results:

| Authorization check | Expected |
|---|---|
| Read ConfigMaps in change-test | yes |
| Read Secrets | no |
| Create ConfigMaps | no |
| Patch ConfigMaps | no |
| Read ConfigMaps in default | no |

These checks assume the ServiceAccount has not received
additional permissions from other RBAC bindings.

The Change-First assessment identity should not modify
managed resources.

## 9. Install Cluster Proxy

Upstream project:

https://github.com/open-cluster-management-io/cluster-proxy

The previously tested chart version was 0.13.0,
with application version 1.1.0.

The tested configuration is provided in:

    deploy/upstream-ocm/cluster-proxy-values.yaml

Create the Placement used for add-on installation:

```bash
kubectl --context kind-hub apply \
  -f deploy/upstream-ocm/cluster-proxy-placement.yaml
```

Verify the Placement and its decisions:

```bash
kubectl --context kind-hub \
  -n change-test get placement change-first-proxy-placement

kubectl --context kind-hub \
  -n change-test get placementdecisions \
  -l cluster.open-cluster-management.io/placement=change-first-proxy-placement
```

The Placement must select ocm-managed.

Obtain the matching Cluster Proxy chart and required CRDs
using the upstream release instructions.

The previous installation required applying the matching
Cluster Proxy CRD definitions separately.

Set PROXY_CHART to the verified chart reference or
local chart directory before running:

```bash
helm upgrade --install cluster-proxy "$PROXY_CHART" \
  --kube-context kind-hub \
  --namespace open-cluster-management \
  --create-namespace \
  -f deploy/upstream-ocm/cluster-proxy-values.yaml
```

This is a proposed reproduction command and must be
validated against the matching chart release.

Verify the add-on and hub services:

```bash
kubectl --context kind-hub \
  -n ocm-managed get managedclusteraddons

kubectl --context kind-hub \
  -n open-cluster-management get pods

kubectl --context kind-hub \
  -n open-cluster-management get services
```

## 10. Configure local Cluster Proxy connectivity

The previous development environment used a local
port-forward to the Cluster Proxy user service.

In a separate terminal:

```bash
kubectl --context kind-hub \
  -n open-cluster-management port-forward \
  --address 127.0.0.1 \
  svc/cluster-proxy-addon-user 19092:9092
```

Obtain the trusted CA certificate from the installed
Cluster Proxy configuration.

Save it locally as proxy-server-ca.crt.

The exact CA source must be confirmed against the
installed chart version.

Configure the application:

```bash
export CLUSTER_PROXY_BASE_URL=https://127.0.0.1:19092
export CLUSTER_PROXY_CA_FILE=/absolute/path/to/proxy-server-ca.crt
```

The tested Cluster Proxy values include localhost and
127.0.0.1 in the certificate subject alternative names.

Do not disable TLS verification.

Do not expose the development port-forward publicly.

## 11. Configure Argo CD

Argo CD is an external integration used for detecting
GitOps controller relationships.

Upstream documentation:

https://argo-cd.readthedocs.io/

The previous environment installed Argo CD on the hub
and registered ocm-managed as an application destination.

For reproduction:

1. Install a compatible Argo CD release on the hub.
2. Register the managed cluster as an Argo CD destination.
3. Configure restricted permissions for the Argo CD identity.
4. Create a test Application targeting change-test.
5. Synchronize a test ConfigMap from a Git repository.
6. Verify Application status and live resource tracking.

The Argo CD deployment identity is separate from the
read-only Change-First assessment identity.

Verify Applications:

```bash
kubectl --context kind-hub \
  get applications.argoproj.io -A
```

Verify the managed ConfigMap:

```bash
kubectl --context kind-ocm-managed \
  -n change-test get configmaps
```

The exact Argo CD installation version and complete
registration procedure remain to be documented and
validated for a fresh environment.

## 12. Configure Change-First

From the Change-First repository root:

```bash
python3 -m venv .venv
source .venv/bin/activate

python -m pip install -r requirements.txt
```

Create a local environment configuration using the
existing example:

```bash
test -f .env || cp .env.example .env
```

Review app/config.py and .env.example for the complete
configuration requirements.

Configure valid GitHub credentials and a webhook secret.

GitHub repository permissions must support:

- Reading pull request metadata and diffs.
- Reading repository manifest contents.
- Publishing pull request comments.

Access to the relevant base and head repositories
is required for manifest retrieval.

Enable the supported deterministic assessment mode:

```bash
export LLM_ENABLED=false
export TIER2_ENABLED=true
export CLUSTER_PROXY_BASE_URL=https://127.0.0.1:19092
export CLUSTER_PROXY_CA_FILE=/absolute/path/to/proxy-server-ca.crt
```

The current configuration model still requires AI
configuration fields even when LLM execution is disabled.

This is a known configuration limitation.

Never commit the actual .env file, GitHub credentials,
webhook secrets or ManagedServiceAccount tokens.

## 13. Configure hub access and SQLite storage

The local development process must use the OCM hub
Kubernetes context.

```bash
kubectl config use-context kind-hub
```

This changes the active kubeconfig context.

Verify access:

```bash
kubectl get managedclusters
kubectl get manifestworks -A
kubectl get applications.argoproj.io -A
```

The local development environment uses the configured
kubeconfig identity.

This identity may have broader permissions than the
intended production Change-First ServiceAccount.

Production deployment requires a separate restricted
hub identity and an explicit RBAC review.

The current application database path is:

    /data/pr-analyzer.db

Ensure /data exists and is writable by the application
process.

Do not change permissions on an existing shared
/data directory without reviewing its ownership.

## 14. Start Change-First locally

Activate the virtual environment and ensure the Cluster
Proxy port-forward remains running.

```bash
source .venv/bin/activate

python -m uvicorn app.main:app \
  --host 127.0.0.1 \
  --port 8080
```

Verify the health endpoint:

```bash
curl -fsS http://127.0.0.1:8080/healthz
```

The local API documentation is available at:

    http://127.0.0.1:8080/docs

The health endpoint confirms application responsiveness.
It does not verify GitHub, OCM, Cluster Proxy or database
connectivity.

Localhost execution does not require OpenShift Route,
OpenShell or Agent Sandbox.

## 15. Run regression tests

From the repository root:

```bash
source .venv/bin/activate

python -m pytest -q --tb=short
```

Previously verified result:

    339 passed, 1 warning

The tests also passed from an independent clean Git
worktree at implementation commit 62635d8.

These results establish regression coverage for the
preliminary implementation.

They do not establish complete upstream compatibility
or successful installation on a fresh cluster.

## 16. Previously validated assessment scenarios

### Scenario A: Shared controller target

An OCM Policy and an Argo CD Application target the
same ConfigMap identity.

The assessment identifies overlapping controller
relationships and evaluates the available evidence.

A disabled or observational policy must not automatically
be classified as an active reconciliation conflict.

### Scenario B: Expected GitOps update

A GitHub pull request modifies a ConfigMap already
managed by the expected Argo CD Application.

The previously tested supported assessment returned:

- Controller classification: EXPECTED_CONTROLLER
- State comparison: EXPECTED_UPDATE
- Supported assessment risk: LOW
- Assessment complete: true
- LLM turns: 0

The result was persisted in SQLite and an assessment
comment was present on the GitHub pull request.

The PR was not merged and its proposed configuration
was not applied by Change-First.

LOW applies only to the supported assessment scope.
It is not a guarantee that the entire PR is safe.

### Scenario C: Placement blast radius

Placement expansion and cluster eligibility assessment
remain experimental.

The unfinished Placement blast radius implementation
is not included in the preliminary review branch.

## 17. GitHub webhook integration

Change-First accepts GitHub webhook requests at:

    POST /webhook

The application verifies the webhook HMAC signature,
builds the pull request context and schedules assessment.

For live GitHub delivery, configure a reachable HTTPS
endpoint with trusted TLS and the matching webhook secret.

The previously validated real PR assessments were
invoked programmatically.

Automatic end-to-end live webhook delivery has not
yet been validated.

Do not expose the local development server directly
to the public internet without appropriate controls.

## 18. Troubleshooting

### Docker is unavailable in WSL

Check that Docker Desktop is running and WSL integration
is enabled for the development distribution.

Do not delete existing kind clusters as a first
troubleshooting step.

### Kubernetes API connection refused

Check the container runtime and cluster containers:

```bash
docker ps -a
kind get clusters
kubectl config get-contexts
```

Confirm that the existing hub and spoke are running.

### ManagedServiceAccount token unavailable

Check ManagedServiceAccount status, add-on availability
and the existence of its associated Secret.

Do not print or share token contents.

### Cluster Proxy connection failure

Check the proxy service, port-forward, managed add-on
availability and trusted CA configuration.

Do not disable TLS verification to bypass certificate
errors.

### HTTP 401 or 403

HTTP 401 indicates an authentication failure.

HTTP 403 indicates insufficient authorization.

Neither response establishes that the requested
resource is absent.

### ACM Search unavailable

The legacy Tier 2 tools still depend on ACM Search.

The supported structured ConfigMap assessment path
uses native relationship evidence and Cluster Proxy.

Complete removal of the legacy dependency is pending.

## 19. Current limitations

- Complete ACM Search replacement is pending.
- The structured assessment path has limited resource coverage.
- Placement evaluation does not reproduce the full scheduler.
- General GitHub merge-base handling requires improvement.
- Production hub and managed cluster RBAC require review.
- Existing deployment manifests have namespace inconsistencies.
- AI configuration fields remain required in deterministic mode.
- Automatic live webhook delivery remains unverified.
- Fresh-cluster installation remains unverified.
- The dedicated offline conflict scenario harness is pending.

This guide is a development draft and must not be
treated as a production installation guide.
