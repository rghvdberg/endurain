"""Tests for server_settings.integration_service map wiring.

The thumbnail renderer consumes one provider-agnostic tile-settings object, so
this is where the MapTiler or raster choice is resolved.
"""

from unittest.mock import MagicMock, patch

import modules.server_settings.constants as server_settings_constants
import modules.server_settings.contracts as server_settings_contracts
import modules.server_settings.integration_service as server_settings_integration_service


def _row(**overrides) -> MagicMock:
    """A stored settings row with raster defaults."""
    settings = MagicMock(
        map_provider=server_settings_contracts.MapProvider.TILESERVER,
        tileserver_url="https://tiles.example.com/{z}/{x}/{y}.png",
        tileserver_api_key="encrypted-tile-key",
        map_background_color="#abcdef",
        maptiler_api_key="encrypted-maptiler-key",
        maptiler_style_id="streets-v2",
        maptiler_thumbnail_style_id=None,
    )
    for name, value in overrides.items():
        setattr(settings, name, value)
    return settings


class TestGetTileServerSettings:
    """Resolving the provider into the renderer's tile settings."""

    @patch("modules.server_settings.integration_service.server_settings_crud.get_server_settings")
    def test_missing_settings_fall_back_to_an_empty_source(self, mock_get_settings):
        mock_get_settings.return_value = None

        settings = server_settings_integration_service.get_tile_server_settings(MagicMock())

        assert settings == server_settings_contracts.TileServerSettings()

    @patch("modules.server_settings.integration_service.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.integration_service.server_settings_crud.get_server_settings")
    def test_maptiler_uses_the_builtin_raster_style_and_key_parameter(self, mock_get_settings, mock_decrypt):
        mock_get_settings.return_value = _row(
            map_provider=server_settings_contracts.MapProvider.MAPTILER,
            maptiler_style_id="outdoor-v2",
        )
        mock_decrypt.return_value = "plain-maptiler-key"

        settings = server_settings_integration_service.get_tile_server_settings(MagicMock())

        assert settings.tile_url == (
            f"{server_settings_constants.MAPTILER_API_ORIGIN}/maps/outdoor-v2/256/{{z}}/{{x}}/{{y}}.png"
        )
        assert settings.api_key == "plain-maptiler-key"
        assert settings.api_key_query_parameter == "key"
        assert settings.background_color == "#abcdef"

    @patch("modules.server_settings.integration_service.server_settings_map_service.decrypt_maptiler_api_key")
    @patch("modules.server_settings.integration_service.server_settings_crud.get_server_settings")
    def test_maptiler_honours_the_explicit_thumbnail_style(self, mock_get_settings, mock_decrypt):
        mock_get_settings.return_value = _row(
            map_provider=server_settings_contracts.MapProvider.MAPTILER,
            maptiler_style_id="custom-map",
            maptiler_thumbnail_style_id="toner-v2",
        )
        mock_decrypt.return_value = "plain-maptiler-key"

        settings = server_settings_integration_service.get_tile_server_settings(MagicMock())

        assert "/maps/toner-v2/" in settings.tile_url

    @patch("modules.server_settings.integration_service.server_settings_tile_service.decrypt_tileserver_api_key")
    @patch("modules.server_settings.integration_service.server_settings_crud.get_server_settings")
    def test_maptiler_without_a_style_falls_back_to_the_raster_source(self, mock_get_settings, mock_decrypt):
        mock_get_settings.return_value = _row(
            map_provider=server_settings_contracts.MapProvider.MAPTILER,
            maptiler_style_id=None,
        )
        mock_decrypt.return_value = "plain-tile-key"

        settings = server_settings_integration_service.get_tile_server_settings(MagicMock())

        assert settings.tile_url == "https://tiles.example.com/{z}/{x}/{y}.png"
        assert settings.api_key == "plain-tile-key"
        assert settings.api_key_query_parameter == "api_key"

    @patch("modules.server_settings.integration_service.server_settings_tile_service.decrypt_tileserver_api_key")
    @patch("modules.server_settings.integration_service.server_settings_crud.get_server_settings")
    def test_raster_keeps_the_existing_tile_source(self, mock_get_settings, mock_decrypt):
        mock_get_settings.return_value = _row()
        mock_decrypt.return_value = "plain-tile-key"

        settings = server_settings_integration_service.get_tile_server_settings(MagicMock())

        assert settings.tile_url == "https://tiles.example.com/{z}/{x}/{y}.png"
        assert settings.api_key == "plain-tile-key"
        assert settings.api_key_query_parameter == "api_key"
        assert settings.background_color == "#abcdef"
