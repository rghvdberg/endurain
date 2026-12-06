"""Select MapTiler as the map provider

The settings row now names the map provider and keeps the MapTiler selection: the API key (encrypted, like every
other provider key), the style id and the name MapTiler reports for it, and the built-in style the activity
thumbnails render with. The provider defaults to ``tileserver`` so an existing install keeps rendering the tile URL
it already has.

The style name is a cache of what MapTiler returns for the selected style; it is filled when the settings are saved
and is not part of the request body.

Revision ID: 7c4a1e9d2b60
Revises: e95a7c1d4b36
Create Date: 2026-12-05 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "7c4a1e9d2b60"
down_revision: str | None = "e95a7c1d4b36"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade_maptiler_settings() -> None:
    """Add the map-provider and MapTiler columns and the provider check constraint."""
    op.add_column(
        "server_settings",
        sa.Column(
            "map_provider",
            sa.String(length=20),
            server_default="tileserver",
            nullable=False,
            comment="Map provider (tileserver, maptiler)",
        ),
    )
    op.add_column(
        "server_settings",
        sa.Column(
            "maptiler_api_key",
            sa.String(length=512),
            nullable=True,
            comment="API key encrypted for MapTiler",
        ),
    )
    op.add_column(
        "server_settings",
        sa.Column(
            "maptiler_style_id",
            sa.String(length=128),
            nullable=True,
            comment="MapTiler style id (a built-in style or the id of a custom map)",
        ),
    )
    op.add_column(
        "server_settings",
        sa.Column(
            "maptiler_style_name",
            sa.String(length=128),
            nullable=True,
            comment="Name MapTiler reports for the configured style (cached)",
        ),
    )
    op.add_column(
        "server_settings",
        sa.Column(
            "maptiler_thumbnail_style_id",
            sa.String(length=128),
            nullable=True,
            comment="Built-in MapTiler style the activity thumbnails render with (NULL - automatic)",
        ),
    )
    op.create_check_constraint(
        "map_provider_check",
        "server_settings",
        "map_provider IN ('tileserver', 'maptiler')",
    )


def downgrade_maptiler_settings() -> None:
    """Drop the MapTiler columns and the provider check constraint."""
    op.drop_constraint("map_provider_check", "server_settings", type_="check")
    op.drop_column("server_settings", "maptiler_thumbnail_style_id")
    op.drop_column("server_settings", "maptiler_style_name")
    op.drop_column("server_settings", "maptiler_style_id")
    op.drop_column("server_settings", "maptiler_api_key")
    op.drop_column("server_settings", "map_provider")


def upgrade() -> None:
    """Run every step in order."""
    upgrade_maptiler_settings()


def downgrade() -> None:
    """Undo every step, last first."""
    downgrade_maptiler_settings()
