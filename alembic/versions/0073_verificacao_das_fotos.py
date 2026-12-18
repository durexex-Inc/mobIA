"""o imovel guarda o estado da verificacao dos links das fotos (TEC-405)

Tres colunas nullable, sem default e sem backfill: NULL significa "nunca
verificado", e e esse o estado correto de todo imovel ja existente. Quem grava
e o job de verificacao; `fotos.sem_foto` le.

Revision ID: 0073
Revises: 0072
"""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ARRAY

from alembic import op

revision = "0073"
down_revision = "0072"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("imoveis", sa.Column("fotos_verificadas", ARRAY(sa.Text()), nullable=True))
    op.add_column("imoveis", sa.Column("fotos_abrem", sa.Boolean(), nullable=True))
    op.add_column(
        "imoveis", sa.Column("fotos_verificadas_em", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("imoveis", "fotos_verificadas_em")
    op.drop_column("imoveis", "fotos_abrem")
    op.drop_column("imoveis", "fotos_verificadas")
