import hashlib
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app.github.client import GitHubClient
from app.github.models import ManifestChange


REPO = "example/test"
BASE_SHA = "a" * 40
HEAD_SHA = "b" * 40

PATH = "workloads/config.yaml"

BASE = b"""apiVersion: v1
kind: ConfigMap
metadata:
  name: monitoring-config
  namespace: change-test
data:
  retention: 15d
"""

HEAD = BASE.replace(b"15d", b"30d")


def blob_sha(raw):
    return hashlib.sha1(
        f"blob {len(raw)}\0".encode() + raw
    ).hexdigest()


def metadata(count=1):
    return {
        "base": {
            "sha": BASE_SHA,
            "repo": {"full_name": REPO},
        },
        "head": {
            "sha": HEAD_SHA,
            "repo": {"full_name": REPO},
        },
        "changed_files": count,
    }


def file_entry(status="modified", **kwargs):
    return {
        "filename": PATH,
        "status": status,
        "sha": blob_sha(HEAD),
        **kwargs,
    }


async def retrieve(
    files,
    contents,
    pr_metadata=None,
    latest_metadata=None,
):
    github = GitHubClient("test-token")

    initial = (
        metadata(len(files))
        if pr_metadata is None
        else pr_metadata
    )

    latest = (
        initial
        if latest_metadata is None
        else latest_metadata
    )

    async def fetch_file(repo, path, sha):
        return contents[(repo, path, sha)]

    async def handler(request):
        assert request.url.path.endswith("/files")

        return httpx.Response(
            200,
            json=files,
        )

    transport = httpx.MockTransport(handler)

    real_client = httpx.AsyncClient

    with (
        patch.object(
            github,
            "fetch_pr_metadata",
            new_callable=AsyncMock,
            side_effect=[initial, latest],
        ),
        patch.object(
            github,
            "fetch_file_at_ref",
            new_callable=AsyncMock,
            side_effect=fetch_file,
        ),
        patch(
            "app.github.client.httpx.AsyncClient",
            side_effect=lambda **kwargs: real_client(
                transport=transport,
                **kwargs,
            ),
        ),
    ):
        return await github.fetch_manifest_changes(
            REPO,
            2,
            BASE_SHA,
            HEAD_SHA,
        )


@pytest.mark.asyncio
async def test_modified_manifest():
    changes = await retrieve(
        [file_entry()],
        {
            (REPO, PATH, BASE_SHA): BASE,
            (REPO, PATH, HEAD_SHA): HEAD,
        },
    )

    assert len(changes) == 1
    assert changes[0].status == "modified"
    assert changes[0].base_content == BASE.decode()
    assert changes[0].head_content == HEAD.decode()


@pytest.mark.asyncio
async def test_added_manifest():
    changes = await retrieve(
        [file_entry("added")],
        {(REPO, PATH, HEAD_SHA): HEAD},
    )

    assert changes[0].base_content is None
    assert changes[0].head_content == HEAD.decode()


@pytest.mark.asyncio
async def test_removed_manifest():
    changes = await retrieve(
        [file_entry("removed")],
        {(REPO, PATH, BASE_SHA): BASE},
    )

    assert changes[0].base_content == BASE.decode()
    assert changes[0].head_content is None


@pytest.mark.asyncio
async def test_renamed_manifest():
    old_path = "old/config.yaml"

    changes = await retrieve(
        [
            file_entry(
                "renamed",
                previous_filename=old_path,
            )
        ],
        {
            (REPO, old_path, BASE_SHA): BASE,
            (REPO, PATH, HEAD_SHA): HEAD,
        },
    )

    assert changes[0].previous_path == old_path
    assert changes[0].path == PATH
    assert changes[0].base_content == BASE.decode()
    assert changes[0].head_content == HEAD.decode()


@pytest.mark.asyncio
async def test_non_yaml_file_ignored():
    changes = await retrieve(
        [file_entry(filename="README.md")],
        {},
    )

    assert changes == []


@pytest.mark.asyncio
async def test_invalid_blob_rejected():
    with pytest.raises(
        ValueError,
        match="integrity mismatch",
    ):
        await retrieve(
            [file_entry(sha="0" * 40)],
            {
                (REPO, PATH, BASE_SHA): BASE,
                (REPO, PATH, HEAD_SHA): HEAD,
            },
        )


@pytest.mark.asyncio
async def test_incomplete_file_listing_rejected():
    with pytest.raises(
        ValueError,
        match="Incomplete changed-file listing",
    ):
        await retrieve(
            [file_entry()],
            {},
            pr_metadata=metadata(2),
        )


@pytest.mark.asyncio
async def test_changed_head_commit_rejected():
    initial = metadata()
    initial["head"]["sha"] = "c" * 40

    with pytest.raises(
        ValueError,
        match="PR commits changed",
    ):
        await retrieve(
            [file_entry()],
            {},
            pr_metadata=initial,
        )


@pytest.mark.asyncio
async def test_pr_changes_during_retrieval():
    latest = metadata()
    latest["head"]["sha"] = "c" * 40

    with pytest.raises(
        ValueError,
        match="PR changed during manifest retrieval",
    ):
        await retrieve(
            [file_entry()],
            {
                (REPO, PATH, BASE_SHA): BASE,
                (REPO, PATH, HEAD_SHA): HEAD,
            },
            latest_metadata=latest,
        )


@pytest.mark.asyncio
async def test_unsupported_status_rejected():
    with pytest.raises(
        ValueError,
        match="Unsupported manifest change status",
    ):
        await retrieve(
            [file_entry("unknown")],
            {},
        )


@pytest.mark.asyncio
async def test_invalid_commit_sha_rejected():
    github = GitHubClient("test-token")

    with pytest.raises(
        ValueError,
        match="Invalid commit SHA",
    ):
        await github.fetch_file_at_ref(
            REPO,
            PATH,
            "main",
        )


def test_manifest_repr_hides_content():
    change = ManifestChange(
        path=PATH,
        status="modified",
        base_content="sensitive-base-content",
        head_content="sensitive-head-content",
    )

    assert "sensitive-base-content" not in repr(change)
    assert "sensitive-head-content" not in repr(change)
