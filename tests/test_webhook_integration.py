from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from app.webhook.router import _process_pr


def make_event():
    return SimpleNamespace(
        number=2,
        repository={
            "full_name": "example/gitops"
        },
    )


def make_context():
    return SimpleNamespace(
        comments_url=(
            "https://api.github.com/repos/"
            "example/gitops/issues/2/comments"
        ),
        manifests_loaded=True,
    )


@pytest.mark.asyncio
async def test_complete_context_reaches_runner():

    event = make_event()
    ctx = make_context()

    with (
        patch(
            "app.webhook.router.get_settings",
            return_value=SimpleNamespace(
                github_token="test-token"
            ),
        ),
        patch(
            "app.github.client.GitHubClient"
        ) as client_class,
        patch(
            "app.github.context.build_pr_context",
            new_callable=AsyncMock,
            return_value=ctx,
        ) as builder,
        patch(
            "app.agent.runner.analyze_pr",
            new_callable=AsyncMock,
            return_value="Deterministic report",
        ) as analyzer,
    ):
        client = client_class.return_value
        client.post_comment = AsyncMock()

        await _process_pr(event)

        builder.assert_awaited_once_with(
            event, client
        )

        analyzer.assert_awaited_once_with(ctx)

        client.post_comment.assert_awaited_once_with(
            ctx.comments_url,
            "Deterministic report",
        )


@pytest.mark.asyncio
async def test_context_failure_prevents_publication():

    with (
        patch(
            "app.webhook.router.get_settings",
            return_value=SimpleNamespace(
                github_token="test-token"
            ),
        ),
        patch(
            "app.github.client.GitHubClient"
        ) as client_class,
        patch(
            "app.github.context.build_pr_context",
            new_callable=AsyncMock,
            side_effect=ValueError(
                "Webhook PR commits are stale"
            ),
        ),
        patch(
            "app.agent.runner.analyze_pr",
            new_callable=AsyncMock,
        ) as analyzer,
    ):
        client = client_class.return_value
        client.post_comment = AsyncMock()

        await _process_pr(make_event())

        analyzer.assert_not_called()
        client.post_comment.assert_not_called()


@pytest.mark.asyncio
async def test_analysis_failure_prevents_publication():

    with (
        patch(
            "app.webhook.router.get_settings",
            return_value=SimpleNamespace(
                github_token="test-token"
            ),
        ),
        patch(
            "app.github.client.GitHubClient"
        ) as client_class,
        patch(
            "app.github.context.build_pr_context",
            new_callable=AsyncMock,
            return_value=make_context(),
        ),
        patch(
            "app.agent.runner.analyze_pr",
            new_callable=AsyncMock,
            side_effect=RuntimeError(
                "Assessment failed"
            ),
        ),
    ):
        client = client_class.return_value
        client.post_comment = AsyncMock()

        await _process_pr(make_event())

        client.post_comment.assert_not_called()
