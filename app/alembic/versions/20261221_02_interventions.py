"""Per-recipient alert scheduling and delivery attempts."""

import sqlalchemy as sa
from alembic import op

revision = "20261221_02"
down_revision = "20261221_01"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "interventions",
        sa.Column("id", sa.UUID(), primary_key=True),
        *(
            sa.Column(
                key,
                sa.UUID(),
                sa.ForeignKey(
                    f"{table}.{key if key != 'fact_id' else 'design_fact_id'}"
                ),
                nullable=False,
            )
            for key, table in [
                ("room_id", "rooms"),
                ("user_id", "users"),
                ("fact_id", "design_facts"),
                ("utterance_id", "utterances"),
            ]
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        *(
            sa.Column(key, sa.String(size), nullable=False)
            for key, size in [
                ("kind", 32),
                ("action", 16),
                ("reason", 40),
                ("state", 16),
            ]
        ),
        *(
            sa.Column(key, sa.DateTime(timezone=True), nullable=key == "sent")
            for key in ["due", "deadline", "created", "sent"]
        ),
        sa.Column("guide_id", sa.UUID(), nullable=False),
        sa.Column("attempts", sa.JSON(), nullable=False),
        sa.Column("feedback", sa.JSON(), nullable=False),
        sa.UniqueConstraint(
            "room_id",
            "user_id",
            "utterance_id",
            "fact_id",
            "version",
            "kind",
            name="uq_intervention_event",
        ),
    )
    op.create_index("ix_intervention_due", "interventions", ["state", "due"])


def downgrade():
    op.drop_table("interventions")
