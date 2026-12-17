"""Free-text parts requests on workshop diagnoses."""
from alembic import op
import sqlalchemy as sa

revision = "0041_diagnosis_parts_request"
down_revision = "0040_inventory"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("diagnoses", sa.Column("parts_request", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("diagnoses", "parts_request")
