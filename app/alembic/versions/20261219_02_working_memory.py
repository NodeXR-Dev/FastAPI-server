"""Working Memory, batch snapshots and durable requests on the #78 branch."""

import sqlalchemy as sa
from alembic import op

revision = "20261219_02"
down_revision = "20260917_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for label in ("CONTRADICTS", "CHALLENGES", "SUPERSEDES"):
        op.execute(f"ALTER TYPE design_fact_link_type ADD VALUE IF NOT EXISTS '{label}'")
    op.create_table(
        "memory_events",
        sa.Column("room_id", sa.Uuid(), sa.ForeignKey("rooms.room_id"), primary_key=True),
        sa.Column("event_id", sa.Uuid(), primary_key=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("until", sa.Integer()),
        sa.Column("proposal_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), sa.ForeignKey("users.user_id")),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("action", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("fact_id", sa.Uuid(), sa.ForeignKey("design_facts.design_fact_id")),
        sa.Column("topic_id", sa.Uuid(), sa.ForeignKey("topics.topic_id")),
        sa.Column("source_ids", sa.JSON(), nullable=False),
        sa.Column("claim", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_memory_room_order", "memory_events", ["room_id", "seq"])
    op.create_index("ix_memory_room_proposal", "memory_events", ["room_id", "proposal_id"])
    op.create_table(
        "reflection_requests",
        sa.Column("room_id", sa.Uuid(), sa.ForeignKey("rooms.room_id"), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
        sa.Column("topic_id", sa.Uuid(), sa.ForeignKey("topics.topic_id")),
        sa.Column("reason", sa.String(32), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_reflection_pending", "reflection_requests", ["processed_at", "room_id"])
    # 기존 ACTIVE를 방장 승인으로 승격하지 않는다. 재적용 시 백업을 우선한다.
    if sa.inspect(op.get_bind()).has_table("nx83_events_backup"):
        op.execute("INSERT INTO memory_events SELECT * FROM nx83_events_backup")
        op.execute("INSERT INTO reflection_requests SELECT * FROM nx83_requests_backup")
        op.execute("INSERT INTO design_fact_links SELECT * FROM nx83_links_backup")
        for table in ("nx83_events_backup", "nx83_requests_backup", "nx83_links_backup"):
            op.drop_table(table)
    op.execute("""
        INSERT INTO memory_events
        (room_id,event_id,seq,proposal_id,version,action,status,fact_id,topic_id,source_ids,claim,created_at)
        SELECT f.room_id, gen_random_uuid(), 0, f.design_fact_id, 0, 'batch', f.status::text,
               f.design_fact_id, f.topic_id,
               COALESCE((SELECT json_agg(u.utterance_id ORDER BY u.created_at,u.utterance_id)
                          FROM design_fact_utterance_links l JOIN utterances u USING(utterance_id)
                          WHERE u.room_id=f.room_id AND l.design_fact_id=f.design_fact_id
                            AND l.link_role='SOURCE'), '[]'::json),
               json_build_object('target',coalesce(f.target_scope,''),'dimension',coalesce(f.design_dimension,''),
                                 'condition','','kind',f.fact_type,'value',f.content,'unit',''), f.created_at
          FROM design_facts f
         WHERE NOT EXISTS (SELECT 1 FROM memory_events m WHERE m.fact_id=f.design_fact_id)
    """)


def downgrade() -> None:
    # PostgreSQL enum 값은 남겨 두되 구버전 ORM이 해석하지 못하는 행은 별도 보관한다.
    op.execute("CREATE TABLE nx83_events_backup AS TABLE memory_events")
    op.execute("CREATE TABLE nx83_requests_backup AS TABLE reflection_requests")
    op.execute("""CREATE TABLE nx83_links_backup AS SELECT * FROM design_fact_links
                  WHERE link_type::text IN ('CONTRADICTS','CHALLENGES','SUPERSEDES')""")
    op.execute("""DELETE FROM design_fact_links WHERE link_type::text IN
                  ('CONTRADICTS','CHALLENGES','SUPERSEDES')""")
    op.drop_table("reflection_requests")
    op.drop_table("memory_events")
