"""The OAuth authorization server MCP clients connect through.

framework's `OwnerOAuthBlueprint` serves `/authorize`, `/token`, `/register`,
`/revoke`, the RFC 8414 metadata and the `/consent` page, approved with
`mcp.oauth.owner_password`. The issuer is this app's origin, so all of them sit
at the root. ChatGPT cannot be pre-registered, so registration is open; it
grants nothing until the owner approves an authorization.
"""

from __future__ import annotations

from typing import Any

from depi import ServiceProvider
from framework.mcp.oauth import OAuthEvent, OAuthScope, OAuthStore, OwnerOAuthBlueprint

from app.models.audit import AuditAction, AuditEvent
from app.models.config import McpConfig, OuraConfig, ServiceConfig
from app.services.audit_service import AuditService
from app.utilities.logging import get_correlation_id

#: The single scope this server issues. Access is all-or-nothing: a client that
#: can read sleep can read readiness.
MCP_SCOPE = "oura:read"

_REFUSED_EVENTS = {
    OAuthEvent.CONSENT_DENIED,
    OAuthEvent.CONSENT_REJECTED,
    OAuthEvent.CONSENT_LOCKED_OUT,
    OAuthEvent.CONSENT_SERVER_LOCKED_OUT,
    OAuthEvent.REFRESH_TOKEN_REUSED,
}


def create_mcp_oauth_blueprint(
    mcp: McpConfig, service: ServiceConfig, provider: ServiceProvider
) -> OwnerOAuthBlueprint:
    async def audit_event(event: str, details: dict[str, Any]) -> None:
        # Anyone can register, so auditing it would let scanners fill the log.
        if event == OAuthEvent.CLIENT_REGISTERED:
            return
        await provider.resolve(AuditService).record(
            AuditEvent(
                action=AuditAction.MCP_OAUTH,
                account_id=provider.resolve(OuraConfig).account_id,
                correlation_id=get_correlation_id(),
                status="rejected" if event in _REFUSED_EVENTS else "ok",
                detail={"event": event, **details},
            )
        )

    return OwnerOAuthBlueprint(
        "mcp_oauth",
        __name__,
        issuer_url=service.public_base_url,
        scopes=[OAuthScope(MCP_SCOPE, "Read your sleep, readiness, activity and other Oura data")],
        owner_password=mcp.oauth.owner_password.get_secret_value(),
        display_name="Oura Ring",
        description="read your Oura Ring health data",
        # Resolved on first use: its clients bind to the serving loop.
        store=lambda: provider.resolve(OAuthStore),
        options=mcp.oauth.options(),
        on_event=audit_event,
    )
