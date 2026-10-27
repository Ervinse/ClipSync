"""clipboard content 改为 MEDIUMTEXT

TEXT 上限 64KB，小于应用层允许的文本长度（见 schemas/clipboard.py），超过 64KB 的文本写库会失败。
改为 MEDIUMTEXT（上限 16MB），列容量大于应用层上限。

Revision ID: 3f1c2a9d7b4e
Revises: 278c88a5f21f
Create Date: 2026-10-01 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


# revision identifiers, used by Alembic.
revision: str = '3f1c2a9d7b4e'
down_revision: Union[str, None] = '278c88a5f21f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        'clipboard', 'content',
        existing_type=sa.Text(),
        type_=mysql.MEDIUMTEXT(),
        existing_nullable=False,
    )
    op.alter_column(
        'clipboard_history', 'content',
        existing_type=sa.Text(),
        type_=mysql.MEDIUMTEXT(),
        existing_nullable=False,
    )


def downgrade() -> None:
    # 注意：已有超过 64KB 的内容时，降级会失败或截断（取决于 sql_mode）
    op.alter_column(
        'clipboard_history', 'content',
        existing_type=mysql.MEDIUMTEXT(),
        type_=sa.Text(),
        existing_nullable=False,
    )
    op.alter_column(
        'clipboard', 'content',
        existing_type=mysql.MEDIUMTEXT(),
        type_=sa.Text(),
        existing_nullable=False,
    )
