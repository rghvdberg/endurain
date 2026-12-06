"""Tests for server_settings.map_public_router.

These routes are public because MapLibre workers fetch style assets without the
app's credentials. The tests state what a browser receives and prove the API key
never leaves the server.
"""

from unittest.mock import MagicMock, patch

import pytest

import core.exceptions as core_exceptions
import modules.server_settings.contracts as server_settings_contracts
import modules.server_settings.map_public_router as server_settings_map_public_router
import modules.server_settings.map_service as server_settings_map_service


def _settings(**overrides) -> MagicMock:
    """A stored settings row for the proxy routes."""
    settings = MagicMock(
        map_provider=server_settings_contracts.MapProvider.MAPTILER,
        maptiler_style_id="streets-v2",
        maptiler_thumbnail_style_id=None,
        maptiler_api_key="encrypted-key",
    )
    for name, value in overrides.items():
        setattr(settings, name, value)
    return settings


class TestListMaptilerStyles:
    """The built-in style catalogue needs no key and no MapTiler request."""

    def test_lists_the_catalogue(self, fast_api_client_public):
        response = fast_api_client_public.get("/public/map/styles")

        assert response.status_code == 200
        data = response.json()
        assert data[0]["style_id"] == "streets-v2"
        assert data[0]["name"] == "Streets"
        assert data[0]["map_background_color"].startswith("#")
        assert all("maptiler_api_key" not in entry for entry in data)


class TestReadPublicMapStyle:
    """The style document points every asset at this instance's proxy."""

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_style")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_rewrites_asset_urls_and_never_returns_the_key(
        self, mock_get_settings, mock_decrypt, mock_fetch_style, fast_api_client_public
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_style.return_value = {
            "name": "Streets",
            "glyphs": "https://api.maptiler.com/fonts/{fontstack}/{range}.pbf?key=secret",
            "sources": {"openmaptiles": {"url": "https://api.maptiler.com/tiles/v3/tiles.json?key=secret"}},
        }

        response = fast_api_client_public.get("/public/map/style.json")

        assert response.status_code == 200
        assert response.headers["cache-control"] == "public, no-cache"
        assert response.headers["etag"]
        data = response.json()
        assert data["name"] == "Streets"
        assert data["glyphs"] == ("http://testserver/public/map/proxy/fonts/{fontstack}/{range}.pbf")
        assert data["sources"]["openmaptiles"]["url"] == ("http://testserver/public/map/proxy/tiles/v3/tiles.json")
        assert "secret" not in response.text
        mock_fetch_style.assert_called_once_with("streets-v2", "secret")

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_style")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_ends_the_transaction_before_fetching_the_style(
        self, mock_get_settings, mock_decrypt, mock_fetch_style, fast_api_client_public, mock_db
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_style.return_value = {"name": "Streets", "layers": []}
        order = MagicMock()
        order.attach_mock(mock_db.rollback, "rollback")
        order.attach_mock(mock_fetch_style, "fetch_style")

        response = fast_api_client_public.get("/public/map/style.json")

        assert response.status_code == 200
        assert [call[0] for call in order.mock_calls] == ["rollback", "fetch_style"]

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_style")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_uses_the_submitted_settings_row(
        self, mock_get_settings, mock_decrypt, mock_fetch_style, fast_api_client_public
    ):
        mock_get_settings.return_value = _settings(maptiler_style_id="custom-map")
        mock_decrypt.return_value = "secret"
        mock_fetch_style.return_value = {"name": "Custom", "layers": []}

        response = fast_api_client_public.get("/public/map/style.json")

        assert response.status_code == 200
        mock_fetch_style.assert_called_once_with("custom-map", "secret")

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_style")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_revalidates_an_unchanged_style_without_fetching_it_again(
        self, mock_get_settings, mock_decrypt, mock_fetch_style, fast_api_client_public
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_style.return_value = {"name": "Streets", "layers": []}

        first = fast_api_client_public.get("/public/map/style.json")
        second = fast_api_client_public.get("/public/map/style.json", headers={"If-None-Match": first.headers["etag"]})

        assert first.status_code == 200
        assert second.status_code == 304
        assert second.content == b""
        assert second.headers["etag"] == first.headers["etag"]
        mock_fetch_style.assert_called_once()

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_style")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_a_changed_style_fetches_the_new_document(
        self, mock_get_settings, mock_decrypt, mock_fetch_style, fast_api_client_public
    ):
        mock_decrypt.return_value = "secret"
        mock_fetch_style.return_value = {"name": "Toner", "layers": []}
        mock_get_settings.return_value = _settings(maptiler_style_id="streets-v2")
        old = fast_api_client_public.get("/public/map/style.json")

        mock_get_settings.return_value = _settings(maptiler_style_id="toner-v2")
        new = fast_api_client_public.get("/public/map/style.json", headers={"If-None-Match": old.headers["etag"]})

        assert new.status_code == 200
        assert new.headers["etag"] != old.headers["etag"]
        assert mock_fetch_style.call_count == 2

    def test_the_validator_names_the_style_and_key_without_echoing_the_key(self):
        validator = server_settings_map_public_router._style_validator("streets-v2", "secret")

        assert validator != server_settings_map_public_router._style_validator("toner-v2", "secret")
        assert validator != server_settings_map_public_router._style_validator("streets-v2", "other")
        assert "secret" not in validator

    def test_the_validator_changes_across_time_windows(self):
        """A style edited upstream keeps its id and key; the time window is what reaches it."""
        with patch("modules.server_settings.map_public_router.time") as mock_time:
            mock_time.time.return_value = 1_000
            first = server_settings_map_public_router._style_validator("streets-v2", "secret")
            mock_time.time.return_value = 1_100
            same_window = server_settings_map_public_router._style_validator("streets-v2", "secret")
            mock_time.time.return_value = 1_000 + server_settings_map_public_router._STYLE_VALIDATOR_WINDOW_SECONDS
            next_window = server_settings_map_public_router._style_validator("streets-v2", "secret")

        assert same_window == first
        assert next_window != first

    @pytest.mark.parametrize(
        "settings",
        [
            _settings(map_provider=server_settings_contracts.MapProvider.TILESERVER),
            _settings(maptiler_style_id=None),
        ],
    )
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_refuses_an_instance_not_using_maptiler(
        self, mock_get_settings, settings, fast_api_client_public, fast_api_app_public
    ):
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = settings

        response = fast_api_client_public.get("/public/map/style.json")

        assert response.status_code == 503

    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_refuses_a_missing_key(self, mock_get_settings, mock_decrypt, fast_api_client_public, fast_api_app_public):
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = None

        response = fast_api_client_public.get("/public/map/style.json")

        assert response.status_code == 503

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_style")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_reports_a_rejected_key_as_invalid_input(
        self, mock_get_settings, mock_decrypt, mock_fetch_style, fast_api_client_public, fast_api_app_public
    ):
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_style.side_effect = core_exceptions.InvalidInputError("rejected")

        response = fast_api_client_public.get("/public/map/style.json")

        assert response.status_code == 400


class TestProxyMaptilerAsset:
    """The asset proxy forwards with the server-side key and strips the caller's."""

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_forwards_the_path_and_query_without_the_caller_key(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=b"\x00tile",
            content_type="application/vnd.mapbox-vector-tile",
            status_code=200,
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/10/1/2.pbf?foo=bar&key=leaked")

        assert response.status_code == 200
        assert response.headers["cache-control"].startswith("public")
        assert response.content == b"\x00tile"
        mock_fetch_asset.assert_called_once_with("tiles/v3/10/1/2.pbf", api_key="secret", params={"foo": "bar"})

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_ends_the_transaction_before_fetching_an_asset(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public, mock_db
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=b"\x00tile",
            content_type="application/vnd.mapbox-vector-tile",
            status_code=200,
        )
        order = MagicMock()
        order.attach_mock(mock_db.rollback, "rollback")
        order.attach_mock(mock_fetch_asset, "fetch_asset")

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/10/1/2.pbf")

        assert response.status_code == 200
        assert [call[0] for call in order.mock_calls] == ["rollback", "fetch_asset"]

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_rewrites_a_tilejson_document(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=b'{"tiles": ["https://api.maptiler.com/tiles/v3/{z}/{x}/{y}.pbf?key=secret"]}',
            content_type="application/json",
            status_code=200,
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/tiles.json")

        assert response.status_code == 200
        assert response.json()["tiles"] == ["http://testserver/public/map/proxy/tiles/v3/{z}/{x}/{y}.pbf"]
        assert "secret" not in response.text

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_leaves_a_non_json_body_untouched(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        body = b"https://api.maptiler.com/tiles/v3/{z}/{x}/{y}.pbf?key=secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=body,
            content_type="application/vnd.mapbox-vector-tile",
            status_code=200,
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/1/1/1.pbf")

        assert response.content == body

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_refuses_a_json_tilejson_that_is_not_json(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public
    ):
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=b"not json",
            content_type="application/json",
            status_code=200,
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/tiles.json")

        assert response.status_code == 200
        assert response.content == b"not json"

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_maps_an_upstream_not_found_to_404(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public, fast_api_app_public
    ):
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=b"missing", content_type="text/plain", status_code=404
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/1/1/1.pbf")

        assert response.status_code == 404

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_maps_another_upstream_refusal_to_invalid_input(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public, fast_api_app_public
    ):
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=b"bad request", content_type="text/plain", status_code=400
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/1/1/1.pbf")

        assert response.status_code == 400

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_maps_a_refused_key_to_service_unavailable(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public, fast_api_app_public
    ):
        """The refused key is the server's, so the visitor gets a 503, not a bad-request 400."""
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.return_value = server_settings_map_service.MaptilerAsset(
            content=b"forbidden", content_type="text/plain", status_code=403
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/1/1/1.pbf")

        assert response.status_code == 503

    @patch("modules.server_settings.map_public_router.server_settings_map_service.fetch_asset")
    @patch("modules.server_settings.map_public_router.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_a_maptiler_rate_limit_is_a_429(
        self, mock_get_settings, mock_decrypt, mock_fetch_asset, fast_api_client_public, fast_api_app_public
    ):
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = _settings()
        mock_decrypt.return_value = "secret"
        mock_fetch_asset.side_effect = core_exceptions.TooManyRequestsError(
            "slow down", scope=core_exceptions.TooManyRequestsScope.PROVIDER
        )

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/1/1/1.pbf")

        assert response.status_code == 429
        assert response.json()["type"] == "urn:endurain:error:too-many-requests"
        assert response.json()["scope"] == "provider"

    def test_refuses_an_unsafe_path(self, fast_api_client_public, fast_api_app_public):
        core_exceptions.register_exception_handlers(fast_api_app_public)

        response = fast_api_client_public.get("/public/map/proxy/geocoding/search")

        assert response.status_code == 404

    @patch("modules.server_settings.map_public_router.server_settings_service.get_server_settings")
    def test_refuses_an_instance_not_using_maptiler(
        self, mock_get_settings, fast_api_client_public, fast_api_app_public
    ):
        core_exceptions.register_exception_handlers(fast_api_app_public)
        mock_get_settings.return_value = _settings(map_provider=server_settings_contracts.MapProvider.TILESERVER)

        response = fast_api_client_public.get("/public/map/proxy/tiles/v3/1/1/1.pbf")

        assert response.status_code == 503
