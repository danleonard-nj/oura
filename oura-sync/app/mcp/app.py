"""The MCP extension of the app: an `MCPServer` served by framework's MCPBlueprint.

`create_mcp_blueprint` builds the server, registers the tools, and picks the
endpoint's auth:

* OAuth (`mcp.oauth.owner_password` set) -- `with_oauth_server` accepts tokens
  issued by the authorization server in `app.mcp.oauth`. ChatGPT and other
  discovery-only clients need this. The static `mcp.api_key` is still accepted
  as a bearer credential for clients that can send a header.
* Otherwise -- `with_bearer` accepting `mcp.api_key` only.

The blueprint runs the SDK's Streamable HTTP session manager for as long as
Quart is serving, so `create_app` has nothing MCP-specific to do beyond
registering it.
"""

from __future__ import annotations

from depi import ServiceProvider
from framework.mcp import MCPBlueprint, shared_request_state
from framework.mcp.oauth import OwnerOAuthBlueprint
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from app.mcp.tools import register_tools
from app.models.config import McpConfig, ServiceConfig

INSTRUCTIONS = """\
Read-only access to the user's Oura Ring data through the Oura API v2.

Start with `oura_summary` for anything spanning several metrics or several days;
it joins sleep, readiness, activity, stress, resilience, SpO2 and workouts on the
calendar day in one call. Reach for a single-metric tool when the question is
narrow, and `oura_query` only for collections without a dedicated tool.

Dates are ISO-8601 (YYYY-MM-DD) and ranges are inclusive. Omitting both dates
gives a sensible recent window per tool. Oura keys daily records by the `day`
they belong to, which for sleep is the morning the night ended.

This data is personal health information. Do not repeat it beyond what answering
the question requires.\
"""

REALM = "oura"


def create_mcp_server(
    mcp: McpConfig, service: ServiceConfig, provider: ServiceProvider
) -> MCPServer:
    request_state_security = None
    if mcp.request_state_secrets:
        request_state_security = shared_request_state(
            [secret.get_secret_value() for secret in mcp.request_state_secrets],
            audience=mcp.server_name,
        )

    server = MCPServer(
        name=mcp.server_name,
        title="Oura Ring",
        instructions=INSTRUCTIONS,
        version="0.1.0",
        log_level=service.log_level,  # type: ignore[arg-type]
        request_state_security=request_state_security,
    )
    register_tools(server, provider)
    return server


def create_mcp_blueprint(
    mcp: McpConfig,
    service: ServiceConfig,
    provider: ServiceProvider,
    oauth: OwnerOAuthBlueprint | None = None,
) -> MCPBlueprint:
    """Build the blueprint serving MCP on `mcp.path`.

    `oauth` is the authorization server whose tokens are accepted alongside
    `mcp.api_key`; it must be registered on the same app.

    `transport_security` -- the SDK's DNS-rebinding guard defaults to a
    localhost-only allowlist. Production traffic arrives with the ingress
    hostname in the Host header, so `service.public_host` has to be in the allowlist or
    every request is rejected.

    `stateless_http` -- with it on, no session state lives in a replica's
    memory, so any replica can serve any request and no sticky sessions are
    needed. The trade-off is no server-initiated SSE streams between calls,
    which the tools here do not use.
    """
    blueprint = MCPBlueprint(
        "mcp",
        __name__,
        server=create_mcp_server(mcp, service, provider),
        stateless_http=mcp.stateless,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=mcp.allowed_hosts(service),
            allowed_origins=mcp.allowed_origins(service),
        ),
    )

    # McpConfig refuses an empty key, so MCP is never exposed unauthenticated.
    api_key = mcp.api_key.get_secret_value()

    if oauth is not None:
        blueprint.with_oauth_server(
            mcp.path,
            oauth,
            api_key=api_key,
            resource_name="Oura Ring",
            realm=REALM,
        )
    else:
        blueprint.with_bearer(mcp.path, api_key=api_key, realm=REALM)

    return blueprint
