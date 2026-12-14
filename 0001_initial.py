"""Create initial SyncView PostgreSQL schema."""
from alembic import op
from backend.db import Base

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

# Keep this revision immutable in meaning: later tables belong in later revisions.
_INITIAL_TABLES = [table for table in Base.metadata.sorted_tables if table.name != "global_messages"]

def upgrade():
    Base.metadata.create_all(bind=op.get_bind(), tables=_INITIAL_TABLES)

def downgrade():
    Base.metadata.drop_all(bind=op.get_bind(), tables=list(reversed(_INITIAL_TABLES)))
