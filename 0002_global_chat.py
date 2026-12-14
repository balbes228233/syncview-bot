"""Add standalone persistent global chat."""
from alembic import op
import sqlalchemy as sa

revision = "0002_global_chat"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

def upgrade():
    op.create_table(
        "global_messages",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("body", sa.String(length=2000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_global_messages_user_id", "global_messages", ["user_id"])
    op.create_index("ix_global_messages_created_at", "global_messages", ["created_at"])

def downgrade():
    op.drop_index("ix_global_messages_created_at", table_name="global_messages")
    op.drop_index("ix_global_messages_user_id", table_name="global_messages")
    op.drop_table("global_messages")
