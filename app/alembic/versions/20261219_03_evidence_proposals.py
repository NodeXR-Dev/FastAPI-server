"""검색 제안별 승인과 일회성 소비 상태를 공유한다."""

import sqlalchemy as sa
from alembic import op

revision = "20261219_03"
down_revision = "20260917_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "evidence_proposals",
        sa.Column("proposal_id", sa.UUID(), primary_key=True),
        sa.Column("room_id", sa.UUID(), sa.ForeignKey("rooms.room_id"), nullable=False),
        sa.Column(
            "requester_id", sa.UUID(), sa.ForeignKey("users.user_id"), nullable=False
        ),
        sa.Column("leader_id", sa.UUID(), sa.ForeignKey("users.user_id")),
        sa.Column("scope_digest", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("evidence_proposals")
