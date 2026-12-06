"""Unauthenticated routes that serve MapTiler styles and their assets through this server.

The MapTiler API key stays on the server: the browser receives a style document whose URLs point at
the proxy mounted here, and the proxy adds the key to each upstream request. Fonts, sprites and tiles
are fetched by MapLibre workers that cannot carry the app's credentials, so these routes are public
and rate limited by client IP instead.
"""

import hashlib
import json
import time

from fastapi import APIRouter, Request, Response, status

import core.dependencies as core_dependencies
import core.etag as core_etag
import core.exceptions as core_exceptions
import core.openapi_contract as core_openapi_contract
import core.rate_limit as core_rate_limit
import modules.server_settings.map_service as server_settings_map_service
import modules.server_settings.schema as server_settings_schema
import modules.server_settings.service as server_settings_service

router = APIRouter()

# Browser cache for a style's assets. Sprites, fonts and tiles are immutable for a given URL.
_ASSET_CACHE_MAX_AGE = 86400

# The style document is revalidated on every use: it changes when the administrator saves a new
# style, and a blind max-age left an open app rendering the previous one. Its ETag makes the
# revalidation a 304 that costs no MapTiler request.
_STYLE_CACHE_CONTROL = "public, no-cache"

#: How long a style's validator stays valid. The validator cannot hash the style's content without
#: fetching it, so it ages in windows: within one window a repeat request is a 304 without a MapTiler
#: call; across a window the next request fetches the style again, so an edit to a custom map (which
#: keeps its id) reaches clients.
_STYLE_VALIDATOR_WINDOW_SECONDS = 300


def _style_validator(style_id: str, api_key: str | None) -> str:
    """Build the validator of a style response from the settings that shape it.

    The key is hashed, never echoed: the validator is sent to the browser. The current time window is
    part of the hash, so an upstream edit that keeps the style id and key still shows once the window
    passes.

    Args:
        style_id: The configured MapTiler style id.
        api_key: The MapTiler key the upstream request uses.

    Returns:
        The unquoted entity tag.
    """
    window = int(time.time()) // _STYLE_VALIDATOR_WINDOW_SECONDS
    return hashlib.sha256(f"{style_id}\0{api_key or ''}\0{window}".encode()).hexdigest()[:16]


@router.get("/styles", response_model=list[server_settings_schema.MaptilerStyleTemplate])
@core_rate_limit.limiter.limit(core_rate_limit.PUBLIC_READ)
def list_maptiler_styles(request: Request) -> list[server_settings_schema.MaptilerStyleTemplate]:
    """List the built-in MapTiler styles an administrator can select (unauthenticated).

    Protection Mechanisms:
    - Rate limiting: the PUBLIC_READ per-IP limit applies.

    The list is fixed in the code, so it costs no MapTiler request and needs no key.
    The response lists the built-in MapTiler vector styles in catalogue order.
    """
    return server_settings_map_service.get_maptiler_styles()


@router.get(
    "/style.json",
    response_class=Response,
    responses={
        **core_openapi_contract.binary_response("application/json", description="The MapTiler style."),
        304: {"description": "Not modified"},
    },
    name="read_public_map_style",
)
@core_rate_limit.limiter.limit(core_rate_limit.EXPENSIVE_PUBLIC_READ)
def read_public_map_style(
    request: Request,
    db: core_dependencies.DbSession,
) -> Response:
    """Serve the configured MapTiler style with its URLs pointing at this proxy (unauthenticated).

    Protection Mechanisms:
    - Rate limiting: the EXPENSIVE_PUBLIC_READ per-IP limit applies, because each request fetches
      the style from MapTiler.
    - The MapTiler key is added server-side and never appears in the response.

    The response is the style document MapLibre renders. It fails with 503 when
    MapTiler is not configured or unreachable, with 400 when MapTiler rejects
    the stored key or style, and with 429 when MapTiler rate limits the request.
    It must be revalidated: the ETag changes with the style, the key and a time
    window, so a saved style shows on the next map, an upstream edit shows once
    the window passes, and a client that holds the document gets a 304 without a
    MapTiler request.
    """
    style_id, api_key = server_settings_service.get_maptiler_proxy_config(db)
    if style_id is None:
        raise core_exceptions.ServiceUnavailableError("MapTiler is not configured")
    if not api_key:
        raise core_exceptions.ServiceUnavailableError("MapTiler API key is not configured")
    etag = _style_validator(style_id, api_key)
    headers = {"Cache-Control": _STYLE_CACHE_CONTROL, "ETag": f'"{etag}"'}
    if core_etag.matches_if_none_match_tag(request.headers.get("if-none-match"), etag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers=headers)
    style = server_settings_map_service.fetch_style(style_id, api_key)
    proxy_base = str(request.url_for("read_public_map_style")).rsplit("/", 1)[0] + "/proxy"
    rewritten = server_settings_map_service.rewrite_maptiler_urls(style, proxy_base)
    return Response(
        content=json.dumps(rewritten).encode(),
        media_type="application/json",
        headers=headers,
    )


@router.get(
    "/proxy/{path:path}",
    response_class=Response,
    responses=core_openapi_contract.binary_response("*/*", description="A MapTiler style asset."),
    name="proxy_maptiler_asset",
)
@core_rate_limit.limiter.limit(core_rate_limit.MAP_ASSET)
def proxy_maptiler_asset(
    request: Request,
    path: str,
    db: core_dependencies.DbSession,
) -> Response:
    """Fetch a MapTiler style asset (tile, sprite, font or resource) with the server's key.

    Protection Mechanisms:
    - Rate limiting: the MAP_ASSET per-IP limit applies, higher than PUBLIC_READ because a map load
      fetches many small assets.
    - The path is restricted to the style-asset prefixes MapTiler serves, so the route cannot proxy
      unrelated MapTiler products with the stored key.
    - The outbound request goes through the SSRF-safe transport, and the caller's query string is
      forwarded without its ``key`` parameter.

    The response is the upstream body with its media type. A path that is not a
    MapTiler style asset is a 404. An instance not using MapTiler, or whose key
    MapTiler refuses, is a 503; a MapTiler rate limit is a 429.
    """
    safe_path = server_settings_map_service.safe_proxy_path(path)
    style_id, api_key = server_settings_service.get_maptiler_proxy_config(db)
    if style_id is None:
        raise core_exceptions.ServiceUnavailableError("MapTiler is not configured")
    params = {name: value for name, value in request.query_params.items() if name.lower() != "key"}
    asset = server_settings_map_service.fetch_asset(safe_path, api_key=api_key, params=params)
    if asset.status_code == status.HTTP_404_NOT_FOUND:
        raise core_exceptions.NotFoundError("Map asset not found")
    if asset.status_code in (status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN):
        # The refused key is the server's, not the visitor's, so this is not a bad request.
        raise core_exceptions.ServiceUnavailableError("MapTiler refused the server's API key")
    if asset.status_code >= 400:
        raise core_exceptions.InvalidInputError("MapTiler refused the map asset")
    content = asset.content
    # A TileJSON document points at tile and resource URLs, and may carry the key in them. Rewrite
    # them like the style document so the browser keeps talking to this proxy.
    if "json" in asset.content_type.lower():
        content = _rewrite_json_asset(asset.content, request)
    return Response(
        content=content,
        media_type=asset.content_type,
        headers={"Cache-Control": f"public, max-age={_ASSET_CACHE_MAX_AGE}"},
    )


def _rewrite_json_asset(content: bytes, request: Request) -> bytes:
    """Point a proxied JSON document's MapTiler URLs at this proxy.

    Args:
        content: The upstream JSON body.
        request: The proxy request, used to build the same-origin proxy base.

    Returns:
        The rewritten document, or the original bytes when MapTiler did not return JSON.
    """
    try:
        document = json.loads(content)
    except ValueError:
        return content
    proxy_base = str(request.url_for("read_public_map_style")).rsplit("/", 1)[0] + "/proxy"
    return json.dumps(server_settings_map_service.rewrite_maptiler_urls(document, proxy_base)).encode()
