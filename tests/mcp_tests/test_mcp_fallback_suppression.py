"""Unit tests for automatic per-user suppression of fallback MCP servers."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from litellm.proxy._experimental.mcp_server.mcp_server_manager import MCPServerManager
from litellm.proxy._types import LitellmUserRoles, UserAPIKeyAuth
from litellm.types.mcp import MCPAuth, MCPTransport
from litellm.types.mcp_server.mcp_server_manager import MCPServer


def _make_server(
    server_id: str,
    name: str,
    *,
    alias: str | None = None,
    auth_type: MCPAuth = MCPAuth.basic,
    oauth2_flow: str | None = None,
    mcp_info: dict | None = None,
) -> MCPServer:
    return MCPServer(
        server_id=server_id,
        name=name,
        server_name=name,
        alias=alias,
        url=f"https://example.com/{name}",
        transport=MCPTransport.http,
        auth_type=auth_type,
        oauth2_flow=oauth2_flow,
        mcp_info=mcp_info,
    )


def test_get_fallback_primary_name_convention_and_explicit():
    shared = _make_server("s1", "atlassian_shared")
    assert MCPServerManager.get_fallback_primary_name(shared) == "atlassian"

    explicit = _make_server("s2", "jira_shared", mcp_info={"fallback_for": "atlassian"})
    assert MCPServerManager.get_fallback_primary_name(explicit) == "atlassian"

    alias_shared = _make_server("s3", "internal_id", alias="glean_shared")
    assert MCPServerManager.get_fallback_primary_name(alias_shared) == "glean"

    normal = _make_server("s4", "datadog")
    assert MCPServerManager.get_fallback_primary_name(normal) is None

    bare_suffix = _make_server("s5", "_shared")
    assert MCPServerManager.get_fallback_primary_name(bare_suffix) is None


@pytest.mark.asyncio
async def test_suppresses_shared_fallback_when_primary_oauth_authenticated():
    manager = MCPServerManager()
    primary = _make_server(
        "id-atlassian", "atlassian", auth_type=MCPAuth.oauth2, oauth2_flow="authorization_code"
    )
    fallback = _make_server("id-atlassian-shared", "atlassian_shared", auth_type=MCPAuth.basic)
    other = _make_server("id-datadog", "datadog", auth_type=MCPAuth.bearer_token)
    auth = UserAPIKeyAuth(user_id="user-1")

    manager.has_user_oauth_token = AsyncMock(return_value=True)
    result = await manager.filter_superseded_fallback_servers([primary, fallback, other], auth)

    assert [s.server_id for s in result] == ["id-atlassian", "id-datadog"]
    manager.has_user_oauth_token.assert_awaited_once_with(primary, auth)


@pytest.mark.asyncio
async def test_keeps_shared_fallback_when_primary_not_authenticated():
    manager = MCPServerManager()
    primary = _make_server(
        "id-glean", "glean", auth_type=MCPAuth.oauth2, oauth2_flow="authorization_code"
    )
    fallback = _make_server("id-glean-shared", "glean_shared", auth_type=MCPAuth.bearer_token)
    auth = UserAPIKeyAuth(user_id="user-1")

    manager.has_user_oauth_token = AsyncMock(return_value=False)
    result = await manager.filter_superseded_fallback_servers([primary, fallback], auth)

    assert [s.server_id for s in result] == ["id-glean", "id-glean-shared"]


@pytest.mark.asyncio
async def test_suppresses_explicit_fallback_for_metadata():
    manager = MCPServerManager()
    primary = _make_server(
        "id-atlassian", "atlassian", auth_type=MCPAuth.oauth2, oauth2_flow="authorization_code"
    )
    fallback = _make_server(
        "id-jira-shared",
        "jira_shared",
        auth_type=MCPAuth.basic,
        mcp_info={"fallback_for": "atlassian"},
    )
    auth = UserAPIKeyAuth(user_id="user-1")

    manager.has_user_oauth_token = AsyncMock(return_value=True)
    result = await manager.filter_superseded_fallback_servers([primary, fallback], auth)

    assert [s.server_id for s in result] == ["id-atlassian"]


@pytest.mark.asyncio
async def test_skips_suppression_without_user_id_or_when_primary_not_oauth():
    manager = MCPServerManager()
    non_oauth_primary = _make_server("id-foo", "foo", auth_type=MCPAuth.bearer_token)
    fallback = _make_server("id-foo-shared", "foo_shared", auth_type=MCPAuth.bearer_token)
    manager.has_user_oauth_token = AsyncMock(return_value=True)

    # No user_id (e.g. service virtual key)
    oauth_primary = _make_server(
        "id-glean", "glean", auth_type=MCPAuth.oauth2, oauth2_flow="authorization_code"
    )
    glean_shared = _make_server("id-glean-shared", "glean_shared", auth_type=MCPAuth.bearer_token)
    res_no_user = await manager.filter_superseded_fallback_servers(
        [oauth_primary, glean_shared], UserAPIKeyAuth(user_id=None)
    )
    assert [s.server_id for s in res_no_user] == ["id-glean", "id-glean-shared"]

    # Primary does not use per-user OAuth
    res_non_oauth = await manager.filter_superseded_fallback_servers(
        [non_oauth_primary, fallback], UserAPIKeyAuth(user_id="user-1")
    )
    assert [s.server_id for s in res_non_oauth] == ["id-foo", "id-foo-shared"]
    manager.has_user_oauth_token.assert_not_awaited()


@pytest.mark.asyncio
async def test_fails_open_when_token_check_raises():
    manager = MCPServerManager()
    primary = _make_server(
        "id-atlassian", "atlassian", auth_type=MCPAuth.oauth2, oauth2_flow="authorization_code"
    )
    fallback = _make_server("id-atlassian-shared", "atlassian_shared", auth_type=MCPAuth.basic)
    auth = UserAPIKeyAuth(user_id="user-1")

    manager.has_user_oauth_token = AsyncMock(side_effect=RuntimeError("redis down"))
    result = await manager.filter_superseded_fallback_servers([primary, fallback], auth)

    assert [s.server_id for s in result] == ["id-atlassian", "id-atlassian-shared"]


@pytest.mark.asyncio
async def test_combined_mcp_suppresses_fallback_but_explicit_server_request_keeps_it():
    from litellm.proxy._experimental.mcp_server import server as mcp_server_mod

    primary = _make_server(
        "id-atlassian", "atlassian", auth_type=MCPAuth.oauth2, oauth2_flow="authorization_code"
    )
    fallback = _make_server("id-atlassian-shared", "atlassian_shared", auth_type=MCPAuth.basic)
    auth = UserAPIKeyAuth(user_id="user-1")

    manager = MCPServerManager()
    manager.registry = {primary.server_id: primary, fallback.server_id: fallback}
    manager.get_allowed_mcp_servers = AsyncMock(return_value=[primary.server_id, fallback.server_id])
    manager.filter_server_ids_by_ip_with_info = MagicMock(
        return_value=([primary.server_id, fallback.server_id], 0)
    )
    manager.has_user_oauth_token = AsyncMock(return_value=True)

    with patch.object(mcp_server_mod, "global_mcp_server_manager", manager):
        combined = await mcp_server_mod._get_allowed_mcp_servers(
            user_api_key_auth=auth, mcp_servers=None, client_ip="127.0.0.1"
        )
        assert [s.server_id for s in combined] == ["id-atlassian"]

        explicit = await mcp_server_mod._get_allowed_mcp_servers(
            user_api_key_auth=auth, mcp_servers=["atlassian_shared"], client_ip="127.0.0.1"
        )
        assert [s.server_id for s in explicit] == ["id-atlassian-shared"]


@pytest.mark.asyncio
async def test_fetch_all_mcp_servers_default_and_include_fallbacks_param():
    from litellm.proxy.management_endpoints import mcp_management_endpoints as mgmt

    primary = _make_server(
        "id-atlassian", "atlassian", auth_type=MCPAuth.oauth2, oauth2_flow="authorization_code"
    )
    fallback = _make_server("id-atlassian-shared", "atlassian_shared", auth_type=MCPAuth.basic)

    manager = MCPServerManager()
    manager.registry = {primary.server_id: primary, fallback.server_id: fallback}
    manager.has_user_oauth_token = AsyncMock(return_value=True)

    tables = [manager._build_mcp_server_table(primary), manager._build_mcp_server_table(fallback)]

    non_admin = UserAPIKeyAuth(user_id="user-1", user_role=LitellmUserRoles.INTERNAL_USER)
    admin = UserAPIKeyAuth(user_id="admin-1", user_role=LitellmUserRoles.PROXY_ADMIN)

    with (
        patch.object(mgmt, "global_mcp_server_manager", manager),
        patch.object(mgmt, "_resolve_accessible_mcp_servers", AsyncMock(return_value=tables)),
        patch("litellm.proxy.proxy_server.prisma_client", None),
    ):
        # Non-admin default: fallback suppressed
        res_user = await mgmt.fetch_all_mcp_servers(
            user_api_key_dict=non_admin, team_id=None, include_fallbacks=None
        )
        assert [s.server_id for s in res_user] == ["id-atlassian"]

        # Non-admin opt-in: fallback included
        res_user_all = await mgmt.fetch_all_mcp_servers(
            user_api_key_dict=non_admin, team_id=None, include_fallbacks=True
        )
        assert [s.server_id for s in res_user_all] == ["id-atlassian", "id-atlassian-shared"]

        # Admin default: fallback included (for dashboard management UI)
        res_admin = await mgmt.fetch_all_mcp_servers(
            user_api_key_dict=admin, team_id=None, include_fallbacks=None
        )
        assert [s.server_id for s in res_admin] == ["id-atlassian", "id-atlassian-shared"]

        # Admin explicit opt-out: fallback suppressed
        res_admin_dedup = await mgmt.fetch_all_mcp_servers(
            user_api_key_dict=admin, team_id=None, include_fallbacks=False
        )
        assert [s.server_id for s in res_admin_dedup] == ["id-atlassian"]
