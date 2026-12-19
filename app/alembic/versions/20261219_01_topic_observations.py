"""Keep immutable online topic decisions, ordered per room."""

import sqlalchemy as sa
from alembic import op

revision = "20261219_01"
down_revision = "20260917_01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "topic_observations",
        sa.Column("seq", sa.Integer(), primary_key=True),
        sa.Column("room_id", sa.Uuid(), sa.ForeignKey("rooms.room_id"), nullable=False),
        sa.Column(
            "utterance_id",
            sa.Uuid(),
            sa.ForeignKey("utterances.utterance_id"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "primary_id", sa.Uuid(), sa.ForeignKey("topics.topic_id"), nullable=False
        ),
        sa.Column(
            "active_id", sa.Uuid(), sa.ForeignKey("topics.topic_id"), nullable=False
        ),
        sa.Column("reply_to", sa.Uuid(), sa.ForeignKey("utterances.utterance_id")),
        sa.Column("related_ids", sa.JSON(), nullable=False),
        sa.Column("context", sa.JSON(), nullable=False),
        sa.Column("reflection_topic_id", sa.Uuid(), sa.ForeignKey("topics.topic_id")),
        sa.Column("transition", sa.String(16), nullable=False),
        sa.Column("similarity", sa.Float(), nullable=False),
        sa.Column(
            "observed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_topic_observations_room_seq", "topic_observations", ["room_id", "seq"]
    )


def downgrade():
    op.drop_table("topic_observations")
