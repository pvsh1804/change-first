from copy import deepcopy
from unittest.mock import patch

import httpx
import pytest

from app.skills.resource_changes import ResourceIdentity

from app.skills.live_resource import (
    LiveResourceStatus,
    fetch_live_resource,
)


CLUSTER = "ocm-managed"

IDENTITY = ResourceIdentity(
    group="",
    kind="ConfigMap",
    name="monitoring-config",
    namespace="change-test",
)

OBJECT = {
    "apiVersion": "v1",
    "kind": "ConfigMap",
    "metadata": {
        "name": "monitoring-config",
        "namespace": "change-test",
        "managedFields": [
            {"manager": "argocd-controller"}
        ],
        "ownerReferences": [],
        "annotations": {
            "argocd.argoproj.io/tracking-id":
                "monitoring-config-app:/ConfigMap:change-test/monitoring-config"
        },
    },
    "data": {
        "config.yaml": "retention: 15d\nmanaged_by: argocd"
    },
}


@pytest.fixture
def proxy():
    with (
        patch(
            "app.skills.acm_relationships._proxy_url",
            return_value="https://proxy.example/resource",
        ),
        patch(
            "app.skills.acm_relationships._proxy_token",
            return_value="test-token",
        ) as token,
        patch(
            "app.skills.acm_relationships._proxy_ssl_context",
            return_value=True,
        ),
        patch(
            "app.skills.live_resource.httpx.get"
        ) as get,
    ):
        yield get, token


def test_successful_retrieval(proxy):
    get, _ = proxy

    get.return_value = httpx.Response(
        200,
        json=OBJECT,
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.FOUND
    assert result.found
    assert result.object_data == OBJECT

    assert result.managed_fields == [
        {"manager": "argocd-controller"}
    ]

    assert result.owner_references == []
    assert result.annotations

    assert get.call_args.kwargs["verify"] is True
    assert get.call_args.kwargs["follow_redirects"] is False
    assert get.call_args.kwargs["trust_env"] is False


@pytest.mark.parametrize(
    "code,expected",
    [
        (401, LiveResourceStatus.UNAUTHORIZED),
        (403, LiveResourceStatus.FORBIDDEN),
        (500, LiveResourceStatus.PROXY_ERROR),
        (503, LiveResourceStatus.PROXY_ERROR),
        (302, LiveResourceStatus.PROXY_ERROR),
    ],
)
def test_http_failures(proxy, code, expected):
    get, _ = proxy
    get.return_value = httpx.Response(code)

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == expected
    assert not result.found
    assert result.object_data is None


def test_confirmed_absence(proxy):
    get, _ = proxy

    get.return_value = httpx.Response(
        404,
        json={
            "kind": "Status",
            "reason": "NotFound",
            "code": 404,
            "details": {
                "name": "monitoring-config",
                "kind": "configmaps",
            },
        },
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.NOT_FOUND


def test_proxy_route_404(proxy):
    get, _ = proxy

    get.return_value = httpx.Response(
        404,
        text="route not found",
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.PROXY_ERROR


def test_wrong_not_found_identity(proxy):
    get, _ = proxy

    get.return_value = httpx.Response(
        404,
        json={
            "kind": "Status",
            "reason": "NotFound",
            "code": 404,
            "details": {
                "name": "different-config",
                "kind": "configmaps",
            },
        },
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.PROXY_ERROR


def test_timeout(proxy):
    get, _ = proxy

    get.side_effect = httpx.ReadTimeout(
        "request timed out"
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.TIMEOUT


def test_connection_failure(proxy):
    get, _ = proxy

    get.side_effect = httpx.ConnectError(
        "connection failed"
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.PROXY_ERROR


def test_empty_token(proxy):
    get, token = proxy

    token.return_value = ""

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.TOKEN_ERROR
    get.assert_not_called()


def test_token_exception_is_sanitized(proxy):
    get, token = proxy

    token.side_effect = RuntimeError(
        "sensitive-token-information"
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.TOKEN_ERROR

    assert "sensitive-token-information" not in repr(result)

    get.assert_not_called()


@pytest.mark.parametrize(
    "identity",
    [
        ResourceIdentity("", "ConfigMap", "config", ""),
        ResourceIdentity("", "ConfigMap", "../config", "test"),
        ResourceIdentity("", "Namespace", "test", "default"),
        ResourceIdentity("", "ConfigMap", "config", "a/b"),
    ],
)
def test_invalid_identity(proxy, identity):
    get, _ = proxy

    result = fetch_live_resource(CLUSTER, identity)

    assert result.status == LiveResourceStatus.INVALID_IDENTITY
    get.assert_not_called()


def test_invalid_cluster(proxy):
    get, _ = proxy

    result = fetch_live_resource("../cluster", IDENTITY)

    assert result.status == LiveResourceStatus.INVALID_IDENTITY
    get.assert_not_called()


def test_unsupported_kind(proxy):
    get, _ = proxy

    identity = ResourceIdentity(
        "example.io", "CustomKind", "example", "test"
    )

    result = fetch_live_resource(CLUSTER, identity)

    assert result.status == LiveResourceStatus.UNSUPPORTED_RESOURCE
    get.assert_not_called()


def test_wrong_api_group(proxy):
    get, _ = proxy

    identity = ResourceIdentity(
        "example.io", "ConfigMap", "config", "test"
    )

    result = fetch_live_resource(CLUSTER, identity)

    assert result.status == LiveResourceStatus.UNSUPPORTED_RESOURCE
    get.assert_not_called()


def test_secret_not_retrieved(proxy):
    get, token = proxy

    identity = ResourceIdentity(
        "", "Secret", "credentials", "test"
    )

    result = fetch_live_resource(CLUSTER, identity)

    assert result.status == LiveResourceStatus.SENSITIVE_RESOURCE

    get.assert_not_called()
    token.assert_not_called()


@pytest.mark.parametrize(
    "field,value",
    [
        ("kind", "Secret"),
        ("apiVersion", "example.io/v1"),
    ],
)
def test_returned_identity_mismatch(proxy, field, value):
    get, _ = proxy

    obj = deepcopy(OBJECT)
    obj[field] = value

    get.return_value = httpx.Response(200, json=obj)

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.INVALID_IDENTITY


def test_wrong_namespace(proxy):
    get, _ = proxy

    obj = deepcopy(OBJECT)
    obj["metadata"]["namespace"] = "default"

    get.return_value = httpx.Response(200, json=obj)

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.INVALID_IDENTITY


def test_invalid_json(proxy):
    get, _ = proxy

    get.return_value = httpx.Response(
        200,
        text="not JSON",
    )

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.INVALID_RESPONSE


def test_invalid_metadata(proxy):
    get, _ = proxy

    obj = deepcopy(OBJECT)
    obj["metadata"] = "invalid"

    get.return_value = httpx.Response(200, json=obj)

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.INVALID_RESPONSE


def test_invalid_managed_fields(proxy):
    get, _ = proxy

    obj = deepcopy(OBJECT)
    obj["metadata"]["managedFields"] = "invalid"

    get.return_value = httpx.Response(200, json=obj)

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.status == LiveResourceStatus.INVALID_RESPONSE


def test_resource_content_hidden_from_repr(proxy):
    get, _ = proxy

    obj = deepcopy(OBJECT)
    obj["data"]["private"] = "sensitive-test-content"

    get.return_value = httpx.Response(200, json=obj)

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.found
    assert "sensitive-test-content" not in repr(result)


def test_complete_content_preserved(proxy):
    get, _ = proxy

    obj = deepcopy(OBJECT)
    obj["data"]["large-config"] = "x" * 2000

    get.return_value = httpx.Response(200, json=obj)

    result = fetch_live_resource(CLUSTER, IDENTITY)

    assert result.found
    assert len(result.object_data["data"]["large-config"]) == 2000
