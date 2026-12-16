from unittest.mock import AsyncMock

import pytest

from app.github.client import GitHubClient
from app.github.context import build_pr_context
from app.github.models import ManifestChange
from app.webhook.events import PullRequestEvent


BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40

REPO = "example/test"

DIFF = """@@ -5,1 +5,1 @@
-retention: 15d
+retention: 30d
"""


def make_event():
    return PullRequestEvent.model_validate({
        "action": "opened",
        "number": 2,
        "repository": {"full_name": REPO},
        "pull_request": {
            "html_url":
                "https://github.com/example/test/pull/2",
            "title": "Update monitoring retention",
            "body": "Change retention from 15d to 30d",
            "diff_url":
                "https://github.com/example/test/pull/2.diff",
            "comments_url":
                "https://api.github.com/repos/example/test/issues/2/comments",
            "additions": 1,
            "deletions": 1,
            "changed_files": 1,
            "base": {
                "ref": "main",
                "sha": BASE_SHA,
            },
            "head": {
                "ref": "feature/retention",
                "sha": HEAD_SHA,
            },
            "user": {"login": "testuser"},
        },
    })


def make_client():
    client = AsyncMock(spec=GitHubClient)

    client.fetch_pr_metadata.return_value = {
        "base": {"sha": BASE_SHA},
        "head": {"sha": HEAD_SHA},
    }

    client.fetch_diff.return_value = DIFF

    client.fetch_manifest_changes.return_value = [
        ManifestChange(
            path="workloads/config.yaml",
            status="modified",
            base_content="retention: 15d",
            head_content="retention: 30d",
        )
    ]

    return client


@pytest.mark.asyncio
async def test_complete_context():
    event = make_event()
    client = make_client()

    ctx = await build_pr_context(event, client)

    assert ctx.repo_full_name == REPO
    assert ctx.pr_number == 2
    assert ctx.manifests_loaded is True
    assert len(ctx.manifest_changes) == 1

    assert ctx.manifest_changes[0].base_content == (
        "retention: 15d"
    )

    assert ctx.manifest_changes[0].head_content == (
        "retention: 30d"
    )


@pytest.mark.asyncio
async def test_original_diff_preserved():
    ctx = await build_pr_context(
        make_event(),
        make_client(),
    )

    assert ctx.diff == DIFF
    assert ctx.additions == 1
    assert ctx.deletions == 1
    assert ctx.changed_files == 1


@pytest.mark.asyncio
async def test_commit_shas_forwarded():
    client = make_client()

    ctx = await build_pr_context(make_event(), client)

    assert ctx.base_sha == BASE_SHA
    assert ctx.head_sha == HEAD_SHA

    client.fetch_manifest_changes.assert_awaited_once_with(
        repo=REPO,
        pr_number=2,
        base_sha=BASE_SHA,
        head_sha=HEAD_SHA,
    )


@pytest.mark.asyncio
async def test_stale_webhook_rejected():
    client = make_client()

    client.fetch_pr_metadata.return_value["head"]["sha"] = (
        "c" * 40
    )

    with pytest.raises(ValueError, match="stale"):
        await build_pr_context(make_event(), client)

    client.fetch_diff.assert_not_awaited()
    client.fetch_manifest_changes.assert_not_awaited()


@pytest.mark.asyncio
async def test_manifest_failure_propagates():
    client = make_client()

    client.fetch_manifest_changes.side_effect = (
        RuntimeError("Manifest retrieval failed")
    )

    with pytest.raises(
        RuntimeError,
        match="Manifest retrieval failed",
    ):
        await build_pr_context(make_event(), client)


@pytest.mark.asyncio
async def test_diff_failure_propagates():
    client = make_client()

    client.fetch_diff.side_effect = (
        RuntimeError("Diff retrieval failed")
    )

    with pytest.raises(
        RuntimeError,
        match="Diff retrieval failed",
    ):
        await build_pr_context(make_event(), client)

    client.fetch_manifest_changes.assert_not_awaited()


@pytest.mark.asyncio
async def test_empty_manifest_list_is_valid():
    client = make_client()

    client.fetch_manifest_changes.return_value = []

    ctx = await build_pr_context(make_event(), client)

    assert ctx.manifests_loaded is True
    assert ctx.manifest_changes == []


@pytest.mark.asyncio
async def test_missing_repository_rejected():
    event = make_event()
    event.repository = {}

    client = make_client()

    with pytest.raises(
        ValueError,
        match="Missing repository name",
    ):
        await build_pr_context(event, client)

    client.fetch_pr_metadata.assert_not_awaited()
