"""reflection_engine -- Guided Entry conversations and their turn log

The Reflection Engine (``reflection_engine_docs/REFLECTION_ENGINE_BUILD_SPEC.md``,
wave 1, 2026-12-07) keeps its state on the server:

* ``reflection_sessions`` -- one row per conversation. ``state`` is the whole
  state document (spec 6.1) as JSONB, replaced on every turn. ``entry_id`` is
  one of the five Guided Entry labels or ``other``, NULL when the person typed
  without picking.
* ``reflection_turns`` -- one APPEND-ONLY row per message: the person's text,
  the reply sent, the state snapshot after the turn, and the turn log spec 15
  asks for (moves, question intent, validator results, safety level, categories
  and basis, the model, latency, ``consecutive_asks``, whether the fallback
  reply was used), plus every model call with its token usage and estimated
  cost (``calls``, ``cost_usd`` -- decision D3).

``(session_id, turn_number)`` is unique: it is the concurrency control that
makes a racing second turn on one session lose instead of overwriting state.

Both foreign keys cascade. The text in these tables is the person's own account
of their job and is destroyed on account deletion (spec 15, ruling D-7b); the
tombstone path is wired separately in ``account_repository``.

The vocabularies in the CHECKs are spelled out rather than imported: a
migration must keep meaning what it meant at its revision.

BACKFILL
--------
None. New tables.

REVERSIBILITY
-------------
``downgrade`` drops both tables and with them every conversation. Downgrade the
code with it: ``reflection_repository`` reads both.

Revision ID: 20261207_reflection_engine
Revises: 20261124_profile_onboarding
Create Date: 2026-12-07
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261207_reflection_engine"
down_revision = "20261124_profile_onboarding"
branch_labels = None
depends_on = None

SESSIONS = "reflection_sessions"
TURNS = "reflection_turns"
ENTRY_IDS = ("ge1", "ge2", "ge3", "ge4", "ge5", "other")
SAFETY_LEVELS = ("S0", "S1", "S2", "S3")

_EMPTY_OBJECT = sa.text("'{}'::jsonb")
_EMPTY_ARRAY = sa.text("'[]'::jsonb")


def _in(values):
    return ", ".join("'%s'" % value for value in values)


def upgrade():
    op.create_table(
        SESSIONS,
        sa.Column(
            "id", postgresql.UUID(as_uuid=True),
            server_default=sa.text("uuidv7()"), nullable=False,
        ),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("entry_id", sa.Text(), nullable=True),
        sa.Column(
            "state", postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_OBJECT, nullable=False,
        ),
        sa.Column("stop_reason", sa.Text(), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            server_default=sa.func.now(), nullable=False,
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True),
            server_default=sa.func.now(), nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "entry_id IS NULL OR entry_id IN (%s)" % _in(ENTRY_IDS),
            name="ck_reflection_sessions_entry",
        ),
    )
    op.create_index(
        "ix_reflection_sessions_user", SESSIONS, ["user_id", sa.text("created_at DESC")],
        unique=False,
    )
    # `updated_at` is the database's job (Part 4.1 rule 5). The function is
    # created by 20260827_decompose_profile_data; CREATE OR REPLACE keeps this
    # revision runnable on its own.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION solverah_set_updated_at() RETURNS trigger AS $BODY$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $BODY$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_%(t)s_updated_at BEFORE UPDATE ON %(t)s "
        "FOR EACH ROW EXECUTE FUNCTION solverah_set_updated_at()" % {"t": SESSIONS}
    )

    op.create_table(
        TURNS,
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("turn_number", sa.Integer(), nullable=False),
        sa.Column("user_text", sa.Text(), nullable=True),
        sa.Column("reply", sa.Text(), nullable=False),
        sa.Column("state_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "moves", postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_ARRAY, nullable=False,
        ),
        sa.Column("question_intent", sa.Text(), nullable=True),
        sa.Column(
            "validator_results", postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_ARRAY, nullable=False,
        ),
        sa.Column("safety_level", sa.Text(), nullable=True),
        sa.Column(
            "safety_categories", postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_ARRAY, nullable=False,
        ),
        sa.Column("safety_basis", sa.Text(), nullable=True),
        sa.Column("safety_check_failed", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("model_name", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("consecutive_asks", sa.SmallInteger(), server_default=sa.text("0"), nullable=False),
        sa.Column("fallback_used", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "calls", postgresql.JSONB(astext_type=sa.Text()),
            server_default=_EMPTY_ARRAY, nullable=False,
        ),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True),
            server_default=sa.func.now(), nullable=False,
        ),
        sa.ForeignKeyConstraint(["session_id"], [SESSIONS + ".id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("session_id", "turn_number", name="uq_reflection_turns_session_turn"),
        sa.CheckConstraint("turn_number >= 0", name="ck_reflection_turns_turn_number"),
        sa.CheckConstraint(
            "(turn_number = 0) = (user_text IS NULL)", name="ck_reflection_turns_user_text"
        ),
        sa.CheckConstraint(
            "safety_level IS NULL OR safety_level IN (%s)" % _in(SAFETY_LEVELS),
            name="ck_reflection_turns_safety_level",
        ),
    )


def downgrade():
    op.drop_table(TURNS)
    op.execute("DROP TRIGGER IF EXISTS trg_%(t)s_updated_at ON %(t)s" % {"t": SESSIONS})
    op.drop_index("ix_reflection_sessions_user", table_name=SESSIONS)
    op.drop_table(SESSIONS)
