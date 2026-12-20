"""export runs + recipients (outbound vendor files)

Revision ID: c8d1e2f3a4b5
Revises: b7c9d0e1f2a3
Create Date: 2026-12-20 14:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = 'c8d1e2f3a4b5'
down_revision: Union[str, None] = 'b7c9d0e1f2a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'export_runs',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('batch_id', sa.String(), nullable=False),
        sa.Column('file_format', sa.String(), nullable=False),
        sa.Column('dry_run', sa.Boolean(), nullable=False),
        sa.Column('suppress_days', sa.Integer(), nullable=False),
        sa.Column('members_considered', sa.Integer(), nullable=False),
        sa.Column('rows_exported', sa.Integer(), nullable=False),
        sa.Column('excluded_counts', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column('file_sha256', sa.String(), nullable=True),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
    )
    op.create_index('idx_export_runs_tenant_created', 'export_runs', ['tenant_id', 'created_at'])
    op.create_table(
        'export_recipients',
        sa.Column('id', sa.UUID(), nullable=False),
        sa.Column('export_run_id', sa.UUID(), nullable=False),
        sa.Column('tenant_id', sa.UUID(), nullable=False),
        sa.Column('member_key', sa.String(), nullable=False),
        sa.Column('client_ref', sa.String(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=True),
        sa.ForeignKeyConstraint(['export_run_id'], ['export_runs.id'], ondelete='CASCADE'),
        sa.ForeignKeyConstraint(['tenant_id'], ['tenants.id'], ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('export_run_id', 'client_ref', name='uq_export_recipient_run_ref'),
    )
    op.create_index('idx_export_recipients_member', 'export_recipients', ['tenant_id', 'member_key', 'created_at'])
    op.create_index('idx_export_recipients_ref', 'export_recipients', ['tenant_id', 'client_ref'])


def downgrade() -> None:
    op.drop_table('export_recipients')
    op.drop_table('export_runs')
