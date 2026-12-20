"""identity resolution (one golden record per human)

Revision ID: b7c9d0e1f2a3
Revises: a1b2c3d4e5f6
Create Date: 2026-12-20 13:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'b7c9d0e1f2a3'
down_revision: Union[str, None] = 'a1b2c3d4e5f6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('members', sa.Column('is_merged', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('members', sa.Column('merged_into_member_key', sa.String(), nullable=True))
    op.add_column('members', sa.Column('merge_decided_at', sa.DateTime(timezone=True), nullable=True))
    op.alter_column('members', 'is_merged', server_default=None)
    op.create_index('idx_members_is_merged', 'members', ['tenant_id', 'is_merged'], unique=False)

    op.create_table(
        'duplicate_candidates',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('member_key_a', sa.String(), nullable=False),
        sa.Column('member_key_b', sa.String(), nullable=False),
        sa.Column('tier', sa.String(), nullable=False),
        sa.Column('matched_fields', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('status', sa.String(), nullable=False, server_default='pending_review'),
        sa.Column('decided_by', sa.String(), nullable=True),
        sa.Column('decided_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('tenant_id', 'member_key_a', 'member_key_b', name='uq_duplicate_candidates_pair'),
        sa.CheckConstraint("tier IN ('A','B')", name='ck_duplicate_candidates_tier'),
        sa.CheckConstraint(
            "status IN ('pending_review','auto_merged','merged_by_admin','rejected')",
            name='ck_duplicate_candidates_status',
        ),
    )
    op.alter_column('duplicate_candidates', 'status', server_default=None)
    op.create_index(
        'idx_duplicate_candidates_tenant_status', 'duplicate_candidates', ['tenant_id', 'status'], unique=False
    )

    op.create_table(
        'identity_merge_events',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('survivor_member_key', sa.String(), nullable=False),
        sa.Column('merged_member_key', sa.String(), nullable=False),
        sa.Column('tier', sa.String(), nullable=False),
        sa.Column('matched_fields', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('reason', sa.Text(), nullable=False),
        sa.Column('decided_by', sa.String(), nullable=False),
        sa.Column('duplicate_candidate_id', sa.UUID(), nullable=True),
        sa.Column('reversed_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('reversed_by', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['duplicate_candidate_id'], ['duplicate_candidates.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'idx_identity_merge_tenant_survivor', 'identity_merge_events', ['tenant_id', 'survivor_member_key'],
        unique=False,
    )
    op.create_index(
        'idx_identity_merge_tenant_merged', 'identity_merge_events', ['tenant_id', 'merged_member_key'], unique=False
    )


def downgrade() -> None:
    op.drop_index('idx_identity_merge_tenant_merged', table_name='identity_merge_events')
    op.drop_index('idx_identity_merge_tenant_survivor', table_name='identity_merge_events')
    op.drop_table('identity_merge_events')

    op.drop_index('idx_duplicate_candidates_tenant_status', table_name='duplicate_candidates')
    op.drop_table('duplicate_candidates')

    op.drop_index('idx_members_is_merged', table_name='members')
    op.drop_column('members', 'merge_decided_at')
    op.drop_column('members', 'merged_into_member_key')
    op.drop_column('members', 'is_merged')
