"""Real-media provenance: line timing source, character/environment bible fields, imports.

Revision ID: a1b2c3d4e5f6
Revises: eed797005bab
Create Date: 2026-12-01
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a1b2c3d4e5f6"
down_revision = "eed797005bab"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("script_lines", sa.Column("timing", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    # Existing timings came from the development TTS (synthetic) or were absent (estimated at render).
    op.execute("""
        UPDATE script_lines SET timing = CASE
            WHEN word_timings IS NOT NULL THEN '{"source": "dev", "backfilled": true}'::jsonb
            WHEN audio_asset_id IS NOT NULL THEN '{"source": "estimated", "backfilled": true}'::jsonb
        END
    """)


    op.add_column("characters", sa.Column("settings", postgresql.JSONB(astext_type=sa.Text()),
                                          server_default="{}", nullable=False))
    op.add_column("characters", sa.Column("source_character_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_characters_source_character_id_characters", "characters", "characters",
                          ["source_character_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_characters_source_character_id", "characters", ["source_character_id"])
    op.add_column("environments", sa.Column("camera_language", sa.String(300), server_default="", nullable=False))
    op.add_column("environments", sa.Column("source_environment_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_environments_source_environment_id_environments", "environments", "environments",
                          ["source_environment_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_environments_source_environment_id", "environments", ["source_environment_id"])
    # What kind of producer made an output: ai | procedural (deterministic, e.g. image animation) | dev | legacy.
    op.add_column("generation_records", sa.Column("provenance", sa.String(16), server_default="ai", nullable=False))
    op.execute("UPDATE generation_records SET provenance = CASE WHEN legacy THEN 'legacy' "
               "WHEN is_dev THEN 'dev' ELSE 'ai' END")


def downgrade() -> None:
    op.drop_column("generation_records", "provenance")
    op.drop_index("ix_environments_source_environment_id", "environments")
    op.drop_index("ix_characters_source_character_id", "characters")
    op.drop_constraint("fk_environments_source_environment_id_environments", "environments", type_="foreignkey")
    op.drop_column("environments", "source_environment_id")
    op.drop_column("environments", "camera_language")
    op.drop_constraint("fk_characters_source_character_id_characters", "characters", type_="foreignkey")
    op.drop_column("characters", "source_character_id")
    op.drop_column("characters", "settings")
    op.drop_column("script_lines", "timing")
