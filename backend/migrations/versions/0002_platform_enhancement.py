"""platform enhancement: auth, simulations, adjustments, AI evaluations, event log

Revision ID: 0002
Revises: 0001
Create Date: 2027-01-05 00:00:00

Adds new tables and nullable columns only; existing rows are left untouched.
Column additions use ``batch_alter_table`` so SQLite gets plain
``ALTER TABLE ... ADD COLUMN`` (no table rebuild, rows preserved).
"""
import warnings
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import app.database.models


revision: str = '0002'
down_revision: Union[str, None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UTC = app.database.models.UTCDateTime

# Existing tables that gain a nullable simulation_id -> simulations.id column.
_SIM_LINKED = ('telemetry', 'predictions', 'control_proposals', 'actuator_events', 'alerts')


def _sim_fk_column() -> sa.Column:
    return sa.Column(
        'simulation_id', sa.String(length=32),
        sa.ForeignKey('simulations.id', name='fk_simulation_id_simulations'),
        nullable=True,
    )


def upgrade() -> None:
    # --- users / auth -------------------------------------------------------
    op.create_table('users',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('username', sa.String(length=64), nullable=False),
    sa.Column('email', sa.String(length=254), nullable=False),
    sa.Column('role', sa.String(length=16), nullable=False),
    sa.Column('password_hash', sa.String(length=255), nullable=False),
    sa.Column('active', sa.Boolean(), nullable=False),
    sa.Column('must_change_password', sa.Boolean(), nullable=False),
    sa.Column('created_at', UTC(), nullable=False),
    sa.Column('last_login_at', UTC(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ux_users_username_lower', 'users', [sa.text('lower(username)')], unique=True)
    op.create_index('ux_users_email_lower', 'users', [sa.text('lower(email)')], unique=True)

    op.create_table('user_preferences',
    sa.Column('user_id', sa.String(length=32), nullable=False),
    sa.Column('language', sa.String(length=8), nullable=False),
    sa.Column('updated_at', UTC(), nullable=False),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('user_id')
    )

    op.create_table('sessions',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('user_id', sa.String(length=32), nullable=False),
    sa.Column('token_sha256', sa.String(length=64), nullable=False),
    sa.Column('csrf_token', sa.String(length=128), nullable=False),
    sa.Column('created_at', UTC(), nullable=False),
    sa.Column('last_seen_at', UTC(), nullable=False),
    sa.Column('expires_at', UTC(), nullable=False),
    sa.Column('revoked_at', UTC(), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('token_sha256')
    )
    op.create_index('ix_sessions_user_id', 'sessions', ['user_id'], unique=False)

    op.create_table('auth_events',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('timestamp', UTC(), nullable=False),
    sa.Column('identifier', sa.String(length=254), nullable=False),
    sa.Column('user_id', sa.String(length=32), nullable=True),
    sa.Column('client_ip', sa.String(length=64), nullable=True),
    sa.Column('result', sa.String(length=24), nullable=False),
    sa.Column('reason', sa.String(length=64), nullable=True),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_auth_events_timestamp', 'auth_events', ['timestamp'], unique=False)
    op.create_index('ix_auth_events_user_id', 'auth_events', ['user_id'], unique=False)

    # --- simulations ----------------------------------------------------------
    op.create_table('simulations',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('display_id', sa.String(length=24), nullable=False),
    sa.Column('owner_id', sa.String(length=32), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('feedback_mode', sa.String(length=16), nullable=False),
    sa.Column('planned_duration_s', sa.Integer(), nullable=True),
    sa.Column('started_at', UTC(), nullable=False),
    sa.Column('ended_at', UTC(), nullable=True),
    sa.Column('termination_reason', sa.Text(), nullable=True),
    sa.Column('final_values_json', sa.JSON(), nullable=True),
    sa.ForeignKeyConstraint(['owner_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('display_id')
    )
    op.create_index('ix_simulations_owner_id', 'simulations', ['owner_id'], unique=False)
    op.create_index('ix_simulations_started_at', 'simulations', ['started_at'], unique=False)
    op.create_index('ix_simulations_status', 'simulations', ['status'], unique=False)

    op.create_table('simulation_parameters',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('simulation_id', sa.String(length=32), nullable=False),
    sa.Column('parameter', sa.String(length=64), nullable=False),
    sa.Column('unit', sa.String(length=32), nullable=False),
    sa.Column('initial', sa.Float(), nullable=False),
    sa.Column('target', sa.Float(), nullable=False),
    sa.Column('min', sa.Float(), nullable=False),
    sa.Column('max', sa.Float(), nullable=False),
    sa.Column('warn_low', sa.Float(), nullable=False),
    sa.Column('warn_high', sa.Float(), nullable=False),
    sa.Column('crit_low', sa.Float(), nullable=False),
    sa.Column('crit_high', sa.Float(), nullable=False),
    sa.Column('significant_change', sa.Float(), nullable=True),
    sa.Column('validated', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['simulation_id'], ['simulations.id'], ),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('simulation_id', 'parameter', name='uq_simulation_parameter')
    )
    op.create_index('ix_simulation_parameters_simulation_id', 'simulation_parameters', ['simulation_id'], unique=False)

    op.create_table('presets',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('name', sa.String(length=120), nullable=False),
    sa.Column('settings_json', sa.JSON(), nullable=False),
    sa.Column('created_by', sa.String(length=32), nullable=True),
    sa.Column('created_at', UTC(), nullable=False),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_presets_created_by', 'presets', ['created_by'], unique=False)
    op.create_index('ix_presets_created_at', 'presets', ['created_at'], unique=False)

    op.create_table('parameter_adjustments',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('simulation_id', sa.String(length=32), nullable=False),
    sa.Column('parameter', sa.String(length=64), nullable=False),
    sa.Column('origin', sa.String(length=16), nullable=False),
    sa.Column('actor_id', sa.String(length=32), nullable=True),
    sa.Column('previous_value', sa.Float(), nullable=True),
    sa.Column('requested_value', sa.Float(), nullable=False),
    sa.Column('applied_value', sa.Float(), nullable=True),
    sa.Column('outcome', sa.String(length=24), nullable=False),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('safety_codes_json', sa.JSON(), nullable=True),
    sa.Column('created_at', UTC(), nullable=False),
    sa.ForeignKeyConstraint(['actor_id'], ['users.id'], ),
    sa.ForeignKeyConstraint(['simulation_id'], ['simulations.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_parameter_adjustments_simulation_id', 'parameter_adjustments', ['simulation_id'], unique=False)
    op.create_index('ix_parameter_adjustments_actor_id', 'parameter_adjustments', ['actor_id'], unique=False)
    op.create_index('ix_parameter_adjustments_created_at', 'parameter_adjustments', ['created_at'], unique=False)

    # --- AI evaluations ---------------------------------------------------------
    op.create_table('ai_evaluations',
    sa.Column('id', sa.String(length=32), nullable=False),
    sa.Column('candidate_model_id', sa.String(length=32), nullable=False),
    sa.Column('active_model_id', sa.String(length=32), nullable=True),
    sa.Column('split_hash', sa.String(length=64), nullable=False),
    sa.Column('sample_count', sa.Integer(), nullable=False),
    sa.Column('metrics_json', sa.JSON(), nullable=False),
    sa.Column('primary_metric', sa.String(length=32), nullable=False),
    sa.Column('percent_diff', sa.Float(), nullable=True),
    sa.Column('tolerance', sa.Float(), nullable=False),
    sa.Column('verdict', sa.String(length=16), nullable=False),
    sa.Column('reason', sa.Text(), nullable=True),
    sa.Column('created_by', sa.String(length=32), nullable=True),
    sa.Column('created_at', UTC(), nullable=False),
    sa.ForeignKeyConstraint(['active_model_id'], ['ml_models.id'], ),
    sa.ForeignKeyConstraint(['candidate_model_id'], ['ml_models.id'], ),
    sa.ForeignKeyConstraint(['created_by'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_ai_evaluations_candidate_model_id', 'ai_evaluations', ['candidate_model_id'], unique=False)
    op.create_index('ix_ai_evaluations_created_by', 'ai_evaluations', ['created_by'], unique=False)
    op.create_index('ix_ai_evaluations_created_at', 'ai_evaluations', ['created_at'], unique=False)

    # --- event log (append-only) ------------------------------------------------
    op.create_table('event_logs',
    sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
    sa.Column('timestamp', UTC(), nullable=False),
    sa.Column('actor_type', sa.String(length=8), nullable=False),
    sa.Column('user_id', sa.String(length=32), nullable=True),
    sa.Column('simulation_id', sa.String(length=32), nullable=True),
    sa.Column('category', sa.String(length=32), nullable=False),
    sa.Column('severity', sa.String(length=16), nullable=False),
    sa.Column('description_key', sa.String(length=120), nullable=False),
    sa.Column('params_json', sa.JSON(), nullable=True),
    sa.Column('previous_value', sa.Text(), nullable=True),
    sa.Column('new_value', sa.Text(), nullable=True),
    sa.Column('result', sa.String(length=64), nullable=True),
    sa.ForeignKeyConstraint(['simulation_id'], ['simulations.id'], ),
    sa.ForeignKeyConstraint(['user_id'], ['users.id'], ),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_event_logs_timestamp', 'event_logs', ['timestamp'], unique=False)
    op.create_index('ix_event_logs_user_id', 'event_logs', ['user_id'], unique=False)
    op.create_index('ix_event_logs_simulation_id', 'event_logs', ['simulation_id'], unique=False)
    op.create_index('ix_event_logs_category', 'event_logs', ['category'], unique=False)

    if op.get_bind().dialect.name == 'sqlite':
        op.execute(
            "CREATE TRIGGER event_logs_no_update BEFORE UPDATE ON event_logs "
            "BEGIN SELECT RAISE(ABORT, 'event_logs is append-only'); END"
        )
        op.execute(
            "CREATE TRIGGER event_logs_no_delete BEFORE DELETE ON event_logs "
            "BEGIN SELECT RAISE(ABORT, 'event_logs is append-only'); END"
        )

    # --- extend existing tables (nullable columns; rows preserved) ----------------
    # Batch mode reflects referenced tables; SQLite cannot reflect the lower() indexes on
    # users, which is harmless here, so that one warning is silenced.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Skipped unsupported reflection of expression-based index")
        _extend_existing_tables()


def _extend_existing_tables() -> None:
    for table in _SIM_LINKED:
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.add_column(_sim_fk_column())
            batch_op.create_index(f'ix_{table}_simulation_id', ['simulation_id'], unique=False)

    with op.batch_alter_table('predictions', schema=None) as batch_op:
        batch_op.add_column(sa.Column('parameter', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('horizon_s', sa.Float(), nullable=True))
        batch_op.add_column(sa.Column('source', sa.String(length=16), nullable=True))

    with op.batch_alter_table('ml_models', schema=None) as batch_op:
        batch_op.add_column(sa.Column('deployment_status', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column(
            'previous_model_id', sa.String(length=32),
            sa.ForeignKey('ml_models.id', name='fk_ml_models_previous_model_id'), nullable=True,
        ))
        batch_op.add_column(sa.Column(
            'trained_by', sa.String(length=32),
            sa.ForeignKey('users.id', name='fk_ml_models_trained_by_users'), nullable=True,
        ))
        batch_op.create_index('ix_ml_models_deployment_status', ['deployment_status'], unique=False)
        batch_op.create_index('ix_ml_models_trained_by', ['trained_by'], unique=False)

    with op.batch_alter_table('training_jobs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('simulation_dataset', sa.Boolean(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('training_jobs', schema=None) as batch_op:
        batch_op.drop_column('simulation_dataset')

    with op.batch_alter_table('ml_models', schema=None) as batch_op:
        batch_op.drop_index('ix_ml_models_trained_by')
        batch_op.drop_index('ix_ml_models_deployment_status')
        batch_op.drop_column('trained_by')
        batch_op.drop_column('previous_model_id')
        batch_op.drop_column('deployment_status')

    with op.batch_alter_table('predictions', schema=None) as batch_op:
        batch_op.drop_column('source')
        batch_op.drop_column('horizon_s')
        batch_op.drop_column('parameter')

    for table in reversed(_SIM_LINKED):
        with op.batch_alter_table(table, schema=None) as batch_op:
            batch_op.drop_index(f'ix_{table}_simulation_id')
            batch_op.drop_column('simulation_id')

    if op.get_bind().dialect.name == 'sqlite':
        op.execute("DROP TRIGGER IF EXISTS event_logs_no_delete")
        op.execute("DROP TRIGGER IF EXISTS event_logs_no_update")

    for table in ('event_logs', 'ai_evaluations', 'parameter_adjustments', 'presets',
                  'simulation_parameters', 'simulations', 'auth_events', 'sessions',
                  'user_preferences', 'users'):
        op.drop_table(table)
