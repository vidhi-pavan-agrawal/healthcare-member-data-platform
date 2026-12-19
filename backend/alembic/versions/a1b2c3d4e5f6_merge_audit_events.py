"""merge audit events

Revision ID: a1b2c3d4e5f6
Revises: e4788aea2e22
Create Date: 2026-12-19 18:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = 'a1b2c3d4e5f6'
down_revision: Union[str, None] = 'e4788aea2e22'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'merge_audit_events',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('member_key', sa.String(), nullable=False),
        sa.Column('ingestion_run_id', sa.UUID(), nullable=True),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('field_name', sa.String(), nullable=False),
        sa.Column('event_time', sa.String(), nullable=True),
        sa.Column('previous_value', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('new_value', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column('applied', sa.Boolean(), nullable=False),
        sa.Column('reason', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['ingestion_run_id'], ['ingestion_runs.id'], ondelete='SET NULL'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index(
        'idx_merge_audit_tenant_member', 'merge_audit_events', ['tenant_id', 'member_key', 'created_at'], unique=False
    )
    op.create_index('idx_merge_audit_run', 'merge_audit_events', ['ingestion_run_id'], unique=False)


def downgrade() -> None:
    op.drop_index('idx_merge_audit_run', table_name='merge_audit_events')
    op.drop_index('idx_merge_audit_tenant_member', table_name='merge_audit_events')
    op.drop_table('merge_audit_events')
