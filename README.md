# PR Analyzer

## Upstream OCM Development Setup

Change-First includes a preliminary deterministic assessment
workflow for upstream Open Cluster Management (OCM), kind
managed clusters, and Argo CD.

- [Upstream OCM and kind setup guide](docs/upstream-ocm-setup.md)
- [API compatibility audit](docs/api-compatibility-audit.md)
- [Upstream OCM configuration files](deploy/upstream-ocm/)

The supported ConfigMap assessment path can operate without
LLM execution.

**Development status:** Complete ACM Search replacement and
fresh-installation validation remain pending. This setup is
not yet release-ready.

Listens for GitHub PR events and posts AI-driven analysis as a PR comment. Runs as a container in the hub cluster (OpenShift).

## How it works

1. GitHub sends a webhook event when a PR is opened, updated, or marked ready for review
2. The app fetches the PR diff and metadata
3. An OpenAI Agents SDK agent runs configured skills against the PR
4. The analysis is posted back as a PR comment

Scope: **open PRs only**. No action is taken after a PR is merged.

---

## GitHub PAT permissions

The `GITHUB_TOKEN` secret must be a Personal Access Token with the following permissions:

### Fine-grained PAT (recommended)
Go to GitHub → Settings → Developer settings → Personal access tokens → Fine-grained tokens

Under **Repository permissions**:
| Permission | Access | Reason |
|---|---|---|
| Pull requests | Write | Read PR data/diffs + post comments (PR comments share the Issues API but Write on Pull requests covers it) |

That's it — one permission only.

### Classic PAT
Go to GitHub → Settings → Developer settings → Personal access tokens → Tokens (classic)

| Scope | Reason |
|---|---|
| `repo` | Read PR data and post comments on private repos |
| `public_repo` | Sufficient if the target repo is public |

Fine-grained is preferred — it limits the token to specific repos and uses least-privilege permissions.

---

## Setup

Runs as a Sandbox workload in the `openshell` namespace under the
[agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox) operator and OpenShell
gateway.

### 1. Build and push the image
```bash
make build-push TAG=v0.3
```

### 2. Install agent-sandbox CRD
```bash
kubectl apply -f https://github.com/kubernetes-sigs/agent-sandbox/releases/download/v1.0.12/sandbox-with-extensions.yaml
```

### 3. Install OpenShell gateway
```bash
kubectl create namespace openshell
helm upgrade --install openshell oci://quay.io/ai-openshell/charts/openshell \
  --version <version> --namespace openshell --values deploy/values-ocp.yaml
```

### 4. Apply ConfigMap and Secret
```bash
# Edit deploy/configmap.yaml — set namespace: openshell
oc apply -f deploy/configmap.yaml
cp deploy/secret.template deploy/secret-openshell.yaml
# fill in real values, set namespace: openshell
oc apply -f deploy/secret-openshell.yaml
```

### 5. Apply RBAC
```bash
oc apply -f deploy/rbac.yaml
```

**Tier 2 only** — skip if `TIER2_ENABLED=false`. Generate the ManagedServiceAccount manifest
for your fleet's cluster names, then apply:
```bash
./deploy/gen-managedserviceaccount.sh <cluster1> <cluster2> ... > deploy/managedserviceaccount.yaml
oc apply -f deploy/managedserviceaccount.yaml
```

### 6. Deploy the Sandbox workload
```bash
oc apply -f deploy/pvc.yaml
oc apply -f deploy/skills-configmap.yaml
oc apply -f deploy/sandbox-pr-analyzer.yaml
```

### 7. Create the OCP Route and get the webhook URL
```bash
oc -n openshell create route passthrough openshell --service=openshell --port=8080
echo "https://$(oc -n openshell get route openshell -o jsonpath='{.spec.host}')/webhook"
```

### 8. Register the GitHub webhook
- Repo → Settings → Webhooks → Add webhook
- **Payload URL**: URL from step 7
- **Content type**: `application/json`
- **Secret**: value you set as `GITHUB_WEBHOOK_SECRET`
- **SSL verification**: Disable if your cluster uses a self-signed or internal CA (common on dev clusters).
- **Events**: Pull requests only

---

## Updating an existing deployment

For a new image version or config/skill changes:

```bash
# 1. Build and push new image
make build-push TAG=<new-tag>

# 2. Update image tag in deploy/sandbox-pr-analyzer.yaml, then apply
oc apply -f deploy/pvc.yaml
oc apply -f deploy/skills-configmap.yaml
oc apply -f deploy/sandbox-pr-analyzer.yaml

# 3. Force pod restart to pick up new spec
oc -n openshell delete pod pr-analyzer

# 4. Verify
oc -n openshell get pod pr-analyzer
oc -n openshell get pod pr-analyzer -o jsonpath='{.spec.containers[0].image}'
```

**Skill-only update** (no image rebuild needed — edit the ConfigMap, pod picks it up within ~60s):
```bash
oc -n openshell edit configmap pr-analyzer-skills
```

---

## Local development

```bash
make venv
source .venv/bin/activate
cp .env.example .env   # fill in values
make run-local
make test
```

---

## Skills

Skills are the checks the agent runs on each PR. Enabled skills are controlled by `ENABLED_SKILLS` in the ConfigMap — set to `all` or a comma-separated list of function names.

| Skill | What it checks |
|---|---|
| `check_pr_description` | PR has a meaningful description (≥ 30 chars) |
| `check_diff_size` | Diff is not too large to review meaningfully |
| `check_draft_targeting_protected_branch` | Draft PRs not targeting main/master/release |

To add a new skill: create a file in `app/skills/`, define `@function_tool` functions, add an import to `app/skills/__init__.py`, rebuild the image.

---

## GitHub App (v2 upgrade path)

The current setup uses a PAT — comments appear as the token owner's account. To get a proper bot identity (`pr-analyzer[bot]`), register a GitHub App and swap the auth logic in `app/github/client.py`. No other code changes needed.
