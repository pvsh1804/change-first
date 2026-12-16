from app.github.client import GitHubClient
from app.github.models import PRContext
from app.webhook.events import PullRequestEvent


async def build_pr_context(
    event: PullRequestEvent,
    client: GitHubClient,
) -> PRContext:
    """Retrieve the original diff and complete changed manifests."""

    pr = event.pull_request
    repo_name = event.repository.get("full_name", "")

    if not repo_name:
        raise ValueError("Missing repository name")

    metadata = await client.fetch_pr_metadata(
        repo_name,
        event.number,
    )

    if (
        metadata["base"]["sha"] != pr.base.sha
        or metadata["head"]["sha"] != pr.head.sha
    ):
        raise ValueError("Webhook PR commits are stale")

    diff = await client.fetch_diff(pr.diff_url)

    manifest_changes = await client.fetch_manifest_changes(
        repo=repo_name,
        pr_number=event.number,
        base_sha=pr.base.sha,
        head_sha=pr.head.sha,
    )

    return PRContext(
        repo_full_name=repo_name,
        pr_number=event.number,
        pr_url=pr.html_url,
        comments_url=pr.comments_url,
        title=pr.title,
        body=pr.body,
        author=pr.user.get("login", "unknown"),
        base_branch=pr.base.ref,
        head_branch=pr.head.ref,
        additions=pr.additions,
        deletions=pr.deletions,
        changed_files=pr.changed_files,
        draft=pr.draft,
        diff=diff,
        base_sha=pr.base.sha,
        head_sha=pr.head.sha,
        manifest_changes=manifest_changes,
        manifests_loaded=True,
    )
