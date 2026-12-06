"""Tests for server_settings.map_service.

The service owns MapTiler URL rewriting, the proxy path policy, style fetching
and the thumbnail raster style. The rewrite is pure, and the network calls are
mocked here so the tests state exactly what a browser receives.
"""

import json
from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

import httpx2
import pytest

import core.exceptions as core_exceptions
import modules.server_settings.change_utils as server_settings_change_utils
import modules.server_settings.constants as server_settings_constants
import modules.server_settings.map_service as server_settings_map_service


class TestGetMaptilerStyles:
    """The built-in style catalogue exposed to the settings page."""

    def test_returns_one_template_per_builtin_style_in_order(self):
        styles = server_settings_map_service.get_maptiler_styles()

        assert [style.style_id for style in styles] == list(server_settings_constants.MAPTILER_STYLES)
        assert styles[0].name == server_settings_constants.MAPTILER_STYLES[styles[0].style_id]["name"]
        assert styles[0].map_background_color.startswith("#")


class TestThumbnailStyleId:
    """Picking the raster style the thumbnails render with."""

    def test_an_explicit_builtin_thumbnail_style_wins(self):
        assert server_settings_map_service.thumbnail_style_id("hybrid", "outdoor-v2") == "outdoor-v2"

    def test_a_builtin_selected_style_is_used_when_automatic(self):
        assert server_settings_map_service.thumbnail_style_id("topo-v2", None) == "topo-v2"

    @pytest.mark.parametrize("style_id", [None, "", "01968c80-938c-7f0f-ade6-77c65847d15e"])
    def test_a_custom_or_missing_style_falls_back_to_streets(self, style_id):
        assert (
            server_settings_map_service.thumbnail_style_id(style_id, None)
            == server_settings_constants.DEFAULT_MAPTILER_THUMBNAIL_STYLE
        )


class TestThumbnailTileUrl:
    """The raster tile template handed to the thumbnail renderer."""

    def test_uses_the_selected_builtin_style(self):
        assert server_settings_map_service.thumbnail_tile_url("outdoor-v2", None) == (
            f"{server_settings_constants.MAPTILER_API_ORIGIN}/maps/outdoor-v2/256/{{z}}/{{x}}/{{y}}.png"
        )

    def test_uses_the_explicit_thumbnail_style_for_a_custom_map(self):
        assert server_settings_map_service.thumbnail_tile_url("custom-id", "streets-dark") == (
            f"{server_settings_constants.MAPTILER_API_ORIGIN}/maps/streets-dark/256/{{z}}/{{x}}/{{y}}.png"
        )


class TestRewriteMaptilerUrls:
    """Rewriting a style document so the browser only talks to this proxy."""

    def test_rewrites_nested_urls_and_strips_the_key(self):
        document = {
            "glyphs": "https://api.maptiler.com/fonts/{fontstack}/{range}.pbf?key=secret",
            "sources": {
                "openmaptiles": {
                    "url": "https://api.maptiler.com/tiles/v3/tiles.json?key=secret",
                }
            },
            "layers": [
                {"icon-image": "dot", "source": "openmaptiles"},
                {"type": "raster", "tiles": ["https://api.maptiler.com/tiles/satellite/{z}/{x}/{y}.jpg?key=secret"]},
            ],
        }

        rewritten = server_settings_map_service.rewrite_maptiler_urls(document, "https://enda.example/public/map/proxy")

        assert rewritten["glyphs"] == ("https://enda.example/public/map/proxy/fonts/{fontstack}/{range}.pbf")
        assert rewritten["sources"]["openmaptiles"]["url"] == (
            "https://enda.example/public/map/proxy/tiles/v3/tiles.json"
        )
        assert rewritten["layers"][1]["tiles"] == [
            "https://enda.example/public/map/proxy/tiles/satellite/{z}/{x}/{y}.jpg"
        ]
        # The key never appears in the rewritten document.
        assert "secret" not in json.dumps(rewritten)

    def test_keeps_other_query_parameters_and_other_origins(self):
        document = {
            "a": "https://api.maptiler.com/resources/logo.svg?foo=bar&key=secret&baz=1",
            "b": "https://example.com/tiles/{z}/{x}/{y}.png?key=keep",
            "c": 42,
            "d": None,
        }

        rewritten = server_settings_map_service.rewrite_maptiler_urls(document, "https://enda.example/proxy")

        assert rewritten["a"] == "https://enda.example/proxy/resources/logo.svg?foo=bar&baz=1"
        assert rewritten["b"] == "https://example.com/tiles/{z}/{x}/{y}.png?key=keep"
        assert rewritten["c"] == 42
        assert rewritten["d"] is None


class TestSafeProxyPath:
    """The proxy only forwards MapTiler style-asset paths."""

    @pytest.mark.parametrize(
        "path",
        [
            "tiles/v3/10/1/2.pbf",
            "fonts/Open Sans Regular/0-255.pbf",
            "maps/streets-v2/style.json",
            "sprites/streets-v2/sprite.json",
            "resources/logo.svg",
        ],
    )
    def test_accepts_style_asset_paths(self, path):
        assert server_settings_map_service.safe_proxy_path(path) == path

    @pytest.mark.parametrize(
        "path",
        [
            "",
            "/tiles/v3/1/1/1.pbf",
            "../tiles/v3/1/1/1.pbf",
            "tiles/../../secret",
            "tiles\\v3\\1.pbf",
            "tiles/v3/\x00.pbf",
            "tiles/v3/\n.pbf",
            "geocoding/search",
            "static/logo.png",
        ],
    )
    def test_refuses_anything_else(self, path):
        with pytest.raises(core_exceptions.NotFoundError):
            server_settings_map_service.safe_proxy_path(path)


class TestDecryptMaptilerApiKey:
    """The stored key is decrypted only inside the server."""

    def test_round_trips_a_stored_key(self):
        encrypted = server_settings_change_utils.encrypt_secret("a-key")

        assert server_settings_map_service.decrypt_maptiler_api_key(encrypted) == "a-key"

    @pytest.mark.parametrize("stored", [None, ""])
    def test_returns_none_when_unset(self, stored):
        assert server_settings_map_service.decrypt_maptiler_api_key(stored) is None

    def test_refuses_an_undecryptable_key(self):
        with pytest.raises(core_exceptions.ServiceUnavailableError, match="MapTiler API key"):
            server_settings_map_service.decrypt_maptiler_api_key("not-a-token")


def _asset(content: bytes, status_code: int = 200, content_type: str = "application/json") -> MagicMock:
    """Build the upstream response the mocked client returns."""
    asset = MagicMock()
    asset.content = content
    asset.status_code = status_code
    asset.content_type = content_type
    return asset


def _client_returning(response: httpx2.Response) -> MagicMock:
    """Build a mocked ``httpx2.Client`` whose ``get`` returns ``response``."""
    client = MagicMock()
    client.__enter__.return_value = client
    client.__exit__.return_value = False
    client.get.return_value = response
    return client


class TestFetchAsset:
    """Fetching one MapTiler path through the pinned transport."""

    @patch("modules.server_settings.map_service.httpx2.Client")
    @patch("modules.server_settings.map_service.core_network.PinnedAddressTransport")
    def test_appends_the_key_and_forwards_query_parameters(self, mock_transport, mock_client_class):
        response = httpx2.Response(
            200,
            content=b"tile",
            headers={"content-type": "image/png"},
            request=httpx2.Request("GET", "https://api.maptiler.com/tiles/v3/1/1.pbf"),
        )
        mock_client_class.return_value = _client_returning(response)

        asset = server_settings_map_service.fetch_asset("tiles/v3/1/1.pbf", api_key="secret", params={"foo": "bar"})

        assert asset.content == b"tile"
        assert asset.content_type == "image/png"
        url = mock_client_class.return_value.get.call_args.args[0]
        assert url.startswith(f"{server_settings_constants.MAPTILER_API_ORIGIN}/tiles/v3/1/1.pbf?")
        assert "foo=bar" in url
        assert "key=secret" in url

    @patch("modules.server_settings.map_service.httpx2.Client")
    @patch("modules.server_settings.map_service.core_network.PinnedAddressTransport")
    def test_omits_the_key_when_unset(self, mock_transport, mock_client_class):
        response = httpx2.Response(
            200,
            content=b"{}",
            request=httpx2.Request("GET", "https://api.maptiler.com/tiles/v3/tiles.json"),
        )
        mock_client_class.return_value = _client_returning(response)

        server_settings_map_service.fetch_asset("tiles/v3/tiles.json", api_key=None)

        url = mock_client_class.return_value.get.call_args.args[0]
        assert "key=" not in url

    @patch("modules.server_settings.map_service.httpx2.Client")
    @patch("modules.server_settings.map_service.core_network.PinnedAddressTransport")
    def test_reports_a_timeout_as_unavailable(self, mock_transport, mock_client_class):
        client = MagicMock()
        client.__enter__.return_value = client
        client.__exit__.return_value = False
        client.get.side_effect = httpx2.TimeoutException("slow")
        mock_client_class.return_value = client

        with pytest.raises(core_exceptions.ServiceUnavailableError, match="in time"):
            server_settings_map_service.fetch_asset("tiles/v3/1/1.pbf", api_key="secret")

    @patch("modules.server_settings.map_service.httpx2.Client")
    @patch("modules.server_settings.map_service.core_network.PinnedAddressTransport")
    def test_reports_a_connection_error_as_unavailable(self, mock_transport, mock_client_class):
        client = MagicMock()
        client.__enter__.return_value = client
        client.__exit__.return_value = False
        client.get.side_effect = httpx2.ConnectError("nope")
        mock_client_class.return_value = client

        with pytest.raises(core_exceptions.ServiceUnavailableError, match="unavailable"):
            server_settings_map_service.fetch_asset("tiles/v3/1/1.pbf", api_key="secret")

    @patch("modules.server_settings.map_service.httpx2.Client")
    @patch("modules.server_settings.map_service.core_network.PinnedAddressTransport")
    def test_turns_a_server_error_into_unavailable(self, mock_transport, mock_client_class):
        response = httpx2.Response(
            503,
            content=b"down",
            request=httpx2.Request("GET", "https://api.maptiler.com/tiles/v3/1/1.pbf"),
        )
        mock_client_class.return_value = _client_returning(response)

        with pytest.raises(core_exceptions.ServiceUnavailableError, match="unavailable"):
            server_settings_map_service.fetch_asset("tiles/v3/1/1.pbf", api_key="secret")

    @patch("modules.server_settings.map_service.httpx2.Client")
    @patch("modules.server_settings.map_service.core_network.PinnedAddressTransport")
    def test_turns_a_rate_limit_into_too_many_requests_with_the_retry_time(self, mock_transport, mock_client_class):
        response = httpx2.Response(
            429,
            content=b"slow down",
            headers={"retry-after": "30"},
            request=httpx2.Request("GET", "https://api.maptiler.com/tiles/v3/1/1.pbf"),
        )
        mock_client_class.return_value = _client_returning(response)

        with pytest.raises(core_exceptions.TooManyRequestsError) as exc_info:
            server_settings_map_service.fetch_asset("tiles/v3/1/1.pbf", api_key="secret")

        assert exc_info.value.scope == core_exceptions.TooManyRequestsScope.PROVIDER
        assert exc_info.value.retry_at is not None
        assert 25 < (exc_info.value.retry_at - datetime.now(UTC)).total_seconds() <= 30

    @patch("modules.server_settings.map_service.httpx2.Client")
    @patch("modules.server_settings.map_service.core_network.PinnedAddressTransport")
    def test_a_rate_limit_without_a_retry_time_has_no_retry_at(self, mock_transport, mock_client_class):
        response = httpx2.Response(
            429,
            content=b"slow down",
            request=httpx2.Request("GET", "https://api.maptiler.com/tiles/v3/1/1.pbf"),
        )
        mock_client_class.return_value = _client_returning(response)

        with pytest.raises(core_exceptions.TooManyRequestsError) as exc_info:
            server_settings_map_service.fetch_asset("tiles/v3/1/1.pbf", api_key="secret")

        assert exc_info.value.retry_at is None


class TestFetchStyle:
    """Fetching a style document, the save-time validation call."""

    @patch("modules.server_settings.map_service.fetch_asset")
    def test_returns_the_decoded_document(self, mock_fetch_asset):
        mock_fetch_asset.return_value = _asset(b'{"name": "Streets", "layers": []}')

        document = server_settings_map_service.fetch_style("streets-v2", "secret")

        assert document == {"name": "Streets", "layers": []}
        mock_fetch_asset.assert_called_once_with(
            "maps/streets-v2/style.json", api_key="secret", purpose="maptiler_style"
        )

    @pytest.mark.parametrize("status_code", [401, 403, 404])
    @patch("modules.server_settings.map_service.fetch_asset")
    def test_refuses_a_rejected_key_or_style(self, mock_fetch_asset, status_code):
        mock_fetch_asset.return_value = _asset(b"{}", status_code=status_code)

        with pytest.raises(core_exceptions.InvalidInputError, match="rejected"):
            server_settings_map_service.fetch_style("streets-v2", "secret")

    @patch("modules.server_settings.map_service.fetch_asset")
    def test_turns_another_client_error_into_unavailable(self, mock_fetch_asset):
        mock_fetch_asset.return_value = _asset(b"{}", status_code=400)

        with pytest.raises(core_exceptions.ServiceUnavailableError, match="unavailable"):
            server_settings_map_service.fetch_style("streets-v2", "secret")

    @patch("modules.server_settings.map_service.fetch_asset")
    def test_passes_a_rate_limit_through(self, mock_fetch_asset):
        mock_fetch_asset.side_effect = core_exceptions.TooManyRequestsError(
            "slow down", scope=core_exceptions.TooManyRequestsScope.PROVIDER
        )

        with pytest.raises(core_exceptions.TooManyRequestsError):
            server_settings_map_service.fetch_style("streets-v2", "secret")

    @patch("modules.server_settings.map_service.fetch_asset")
    def test_refuses_a_non_json_body(self, mock_fetch_asset):
        mock_fetch_asset.return_value = _asset(b"<html>oops</html>")

        with pytest.raises(core_exceptions.ServiceUnavailableError, match="unreadable"):
            server_settings_map_service.fetch_style("streets-v2", "secret")

    @patch("modules.server_settings.map_service.fetch_asset")
    def test_refuses_a_json_body_that_is_not_an_object(self, mock_fetch_asset):
        mock_fetch_asset.return_value = _asset(b"[]")

        with pytest.raises(core_exceptions.ServiceUnavailableError, match="unreadable"):
            server_settings_map_service.fetch_style("streets-v2", "secret")


class TestFetchStyleName:
    """Caching the name MapTiler reports for a style."""

    @patch("modules.server_settings.map_service.fetch_style")
    def test_returns_the_trimmed_name(self, mock_fetch_style):
        mock_fetch_style.return_value = {"name": "  My custom map  "}

        assert server_settings_map_service.fetch_style_name("custom", "secret") == "My custom map"

    @patch("modules.server_settings.map_service.fetch_style")
    def test_caps_the_name_to_the_column_length(self, mock_fetch_style):
        mock_fetch_style.return_value = {"name": "x" * 200}

        assert server_settings_map_service.fetch_style_name("custom", "secret") == "x" * 128

    @pytest.mark.parametrize("document", [{"name": ""}, {"name": None}, {}, {"name": 3}])
    @patch("modules.server_settings.map_service.fetch_style")
    def test_returns_none_without_a_usable_name(self, mock_fetch_style, document):
        mock_fetch_style.return_value = document

        assert server_settings_map_service.fetch_style_name("custom", "secret") is None
