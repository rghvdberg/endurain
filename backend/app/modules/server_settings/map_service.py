"""MapTiler style handling: fetching, proxying and the raster style used for thumbnails.

The API key stays on the server. The browser and the thumbnail renderer ask this
instance's proxy for the style document and every asset it references, and the
proxy adds the key to the upstream MapTiler request. That also means MapTiler
never sees the visitor's origin, so a key need not be domain-restricted for the
app to work.

The module is I/O only at its edges: the URL rewriter is pure, so the proxy
tests can state exactly what a browser receives.
"""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

import httpx2

import core.config as core_config
import core.exceptions as core_exceptions
import core.logger as core_logger
import core.network as core_network
import modules.server_settings.change_utils as server_settings_change_utils
import modules.server_settings.constants as server_settings_constants
import modules.server_settings.schema as server_settings_schema

logger = core_logger.get_logger(__name__)

#: Paths under ``api.maptiler.com`` a style may reference. The proxy is fixed to MapTiler, but
#: restricting the prefixes keeps it from being used against other MapTiler products with our key.
_PROXY_PATH_PREFIXES = ("maps/", "tiles/", "fonts/", "sprites/", "resources/")

#: Outbound timeout for one style or asset request.
_REQUEST_TIMEOUT_SECONDS = 10.0

#: Character set kept literal when building the upstream path. Spaces (font stack names) and other
#: reserved characters are percent-encoded; commas separate font names and stay literal.
_PATH_SAFE_CHARACTERS = "/:@!$&'()*+,;=~-._"


@dataclass(frozen=True)
class MaptilerAsset:
    """One upstream MapTiler response.

    Attributes:
        content: The response body.
        content_type: The upstream media type, or ``application/octet-stream`` when absent.
        status_code: The upstream status code.
    """

    content: bytes
    content_type: str
    status_code: int


def decrypt_maptiler_api_key(encrypted_api_key: str | None) -> str | None:
    """Decrypt the stored MapTiler API key.

    Args:
        encrypted_api_key: The stored (encrypted) key, or None / empty when unset.

    Returns:
        The plain-text key, or None when no key is set.

    Raises:
        ServiceUnavailableError: When the stored key cannot be decrypted, for example
            after the encryption key changed.
    """
    return server_settings_change_utils.decrypt_secret(
        encrypted_api_key, server_settings_constants.MAPTILER_API_KEY_LABEL
    )


def get_maptiler_styles() -> list[server_settings_schema.MaptilerStyleTemplate]:
    """Return the built-in MapTiler vector styles an administrator can pick.

    Returns:
        One template per built-in style, in the order the constants declare them.
    """
    return [
        server_settings_schema.MaptilerStyleTemplate(
            style_id=style_id,
            name=fields["name"],
            map_background_color=fields["map_background_color"],
        )
        for style_id, fields in server_settings_constants.MAPTILER_STYLES.items()
    ]


def thumbnail_style_id(style_id: str | None, thumbnail_style_id: str | None) -> str:
    """Return the built-in style the thumbnails render with.

    A custom map cannot be rasterised by MapTiler on its free plan, so it falls back to the built-in
    style the administrator selected, or ``streets-v2`` when none was selected.

    Args:
        style_id: The configured style, built-in or custom.
        thumbnail_style_id: The administrator's built-in thumbnail style, or None for automatic.

    Returns:
        A key of :data:`server_settings_constants.MAPTILER_STYLES`.
    """
    if thumbnail_style_id:
        return thumbnail_style_id
    if style_id in server_settings_constants.MAPTILER_STYLES:
        return style_id or server_settings_constants.DEFAULT_MAPTILER_THUMBNAIL_STYLE
    return server_settings_constants.DEFAULT_MAPTILER_THUMBNAIL_STYLE


def thumbnail_tile_url(style_id: str | None, thumbnail_style: str | None) -> str:
    """Build the raster tile template the activity-thumbnail renderer fetches.

    Args:
        style_id: The configured style, built-in or custom.
        thumbnail_style: The administrator's built-in thumbnail style, or None for automatic.

    Returns:
        A MapTiler raster tile URL with ``{z}/{x}/{y}`` placeholders.
    """
    style = thumbnail_style_id(style_id, thumbnail_style)
    return f"{server_settings_constants.MAPTILER_API_ORIGIN}/maps/{style}/256/{{z}}/{{x}}/{{y}}.png"


def rewrite_maptiler_urls(value: object, proxy_base: str) -> object:
    """Point every MapTiler URL in a style or TileJSON document at this instance's proxy.

    The key is stripped from the rewritten URL: the proxy adds the stored key on the server side, so a
    client never receives it. Non-MapTiler strings and non-container values are returned unchanged.

    Args:
        value: A decoded style or TileJSON document, or any part of one.
        proxy_base: Absolute base URL of the proxy, without a trailing slash.

    Returns:
        The document with MapTiler URLs replaced.
    """
    if isinstance(value, dict):
        return {key: rewrite_maptiler_urls(child, proxy_base) for key, child in value.items()}
    if isinstance(value, list):
        return [rewrite_maptiler_urls(child, proxy_base) for child in value]
    if not isinstance(value, str) or not value.startswith(server_settings_constants.MAPTILER_API_ORIGIN):
        return value
    parts = urlsplit(value)
    query = [(key, item) for key, item in parse_qsl(parts.query, keep_blank_values=True) if key.lower() != "key"]
    suffix = f"?{urlencode(query)}" if query else ""
    return f"{proxy_base}{parts.path}{suffix}"


def safe_proxy_path(path: str) -> str:
    """Refuse a proxy path that is not a MapTiler style asset.

    Args:
        path: The path after the proxy prefix, as decoded by the router.

    Returns:
        The same path when it is safe to append to ``api.maptiler.com``.

    Raises:
        NotFoundError: If the path is not under a style asset prefix or tries to leave it.
    """
    if (
        not path
        or path.startswith("/")
        or "\\" in path
        or "\x00" in path
        or any(ord(character) < 0x20 for character in path)
        or any(segment == ".." for segment in path.split("/"))
        or not path.startswith(_PROXY_PATH_PREFIXES)
    ):
        raise core_exceptions.NotFoundError("Map asset not found")
    return path


def _upstream_url(path: str, api_key: str | None, params: dict[str, str] | None = None) -> str:
    """Build one upstream MapTiler URL with the key appended.

    Args:
        path: The MapTiler path, without a leading slash.
        api_key: The server-side key, or None when the endpoint needs none.
        params: Extra query parameters to forward, without the key.

    Returns:
        The absolute upstream URL.
    """
    query = dict(params or {})
    if api_key:
        query["key"] = api_key
    url = f"{server_settings_constants.MAPTILER_API_ORIGIN}/{quote(path, safe=_PATH_SAFE_CHARACTERS)}"
    return f"{url}?{urlencode(query)}" if query else url


def _retry_after(value: str | None) -> datetime | None:
    """Return when a Retry-After header says to retry, when it is a delay in seconds.

    Args:
        value: The raw header value.

    Returns:
        The retry time, or None when the header is missing or not a delay in seconds.
    """
    if value is None:
        return None
    try:
        return datetime.now(UTC) + timedelta(seconds=int(value))
    except ValueError:
        return None


def fetch_asset(
    path: str,
    *,
    api_key: str | None,
    params: dict[str, str] | None = None,
    purpose: str = "maptiler_asset",
) -> MaptilerAsset:
    """Fetch one MapTiler path through the SSRF-safe transport.

    Args:
        path: The MapTiler path, already validated by :func:`safe_proxy_path`.
        api_key: The server-side key.
        params: Query parameters to forward, without the key.
        purpose: Audit tag for the outbound call.

    Returns:
        The upstream body, media type and status code.

    Raises:
        ServiceUnavailableError: When MapTiler cannot be reached or answers with a server error.
        TooManyRequestsError: When MapTiler rate limits the request.
    """
    with httpx2.Client(
        transport=core_network.PinnedAddressTransport(purpose=purpose),
        timeout=_REQUEST_TIMEOUT_SECONDS,
        follow_redirects=False,
        headers={
            "User-Agent": f"Endurain/{core_config.API_VERSION} (MapTiler proxy)",
            "Accept": "*/*",
        },
    ) as client:
        try:
            response = client.get(_upstream_url(path, api_key, params))
        except httpx2.TimeoutException as err:
            logger.warning("MapTiler request timed out", extra=core_logger.context(purpose=purpose))
            raise core_exceptions.ServiceUnavailableError("MapTiler did not answer in time") from err
        except httpx2.RequestError as err:
            logger.warning(
                "MapTiler request failed",
                extra=core_logger.context(purpose=purpose, error_type=type(err).__name__),
            )
            raise core_exceptions.ServiceUnavailableError("MapTiler is unavailable") from err
    if response.status_code == 429:
        logger.warning("MapTiler rate limited a request", extra=core_logger.context(purpose=purpose))
        raise core_exceptions.TooManyRequestsError(
            "MapTiler rate limited the request",
            scope=core_exceptions.TooManyRequestsScope.PROVIDER,
            retry_at=_retry_after(response.headers.get("retry-after")),
        )
    if response.status_code in (401, 403):
        # The refused key is the server's, not the caller's, so the refusal is logged here.
        logger.warning(
            "MapTiler refused a request",
            extra=core_logger.context(purpose=purpose, status_code=response.status_code),
        )
    if response.status_code >= 500:
        logger.warning(
            "MapTiler answered with a server error",
            extra=core_logger.context(purpose=purpose, status_code=response.status_code),
        )
        raise core_exceptions.ServiceUnavailableError("MapTiler is unavailable")
    return MaptilerAsset(
        content=response.content,
        content_type=response.headers.get("content-type", "application/octet-stream"),
        status_code=response.status_code,
    )


def fetch_style(style_id: str, api_key: str) -> dict[str, object]:
    """Fetch a MapTiler style document with the server-side key.

    Args:
        style_id: The MapTiler style id, built-in or custom.
        api_key: The plain-text MapTiler key.

    Returns:
        The decoded style document.

    Raises:
        InvalidInputError: When MapTiler refuses the key or the style.
        ServiceUnavailableError: When MapTiler cannot be reached or answers with a server error.
        TooManyRequestsError: When MapTiler rate limits the request.
    """
    asset = fetch_asset(f"maps/{style_id}/style.json", api_key=api_key, purpose="maptiler_style")
    if asset.status_code in (401, 403, 404):
        raise core_exceptions.InvalidInputError("MapTiler rejected the API key or the style")
    if asset.status_code >= 400:
        raise core_exceptions.ServiceUnavailableError("MapTiler is unavailable")
    try:
        document = json.loads(asset.content)
    except ValueError as err:
        logger.warning("MapTiler returned a style that is not JSON")
        raise core_exceptions.ServiceUnavailableError("MapTiler returned an unreadable style") from err
    if not isinstance(document, dict):
        raise core_exceptions.ServiceUnavailableError("MapTiler returned an unreadable style")
    return document


def fetch_style_name(style_id: str, api_key: str) -> str | None:
    """Fetch the human-readable name MapTiler reports for a style.

    Args:
        style_id: The MapTiler style id, built-in or custom.
        api_key: The plain-text MapTiler key.

    Returns:
        The style name, trimmed to the column length, or None when the document carries none.

    Raises:
        InvalidInputError: When MapTiler refuses the key or the style.
        ServiceUnavailableError: When MapTiler cannot be reached or answers with a server error.
        TooManyRequestsError: When MapTiler rate limits the request.
    """
    name = fetch_style(style_id, api_key).get("name")
    if not isinstance(name, str):
        return None
    return name.strip()[:128] or None
