"""会话超时设置 + users 表加 token_version 列

- users 表新增 token_version INT NOT NULL DEFAULT 1：管理员强制踢出用户时递增，旧 token 瞬间失效
- 新增两条 settings 记录（INSERT IGNORE，不覆盖已有配置）：
    session_timeout_enabled = 'true'
    session_timeout_minutes = '120'

Revision ID: c5e9a3f7d2b1
Revises: b4d8f2a6c1e3
Create Date: 2026-12-03 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'c5e9a3f7d2b1'
down_revision: Union[str, None] = 'b4d8f2a6c1e3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # users 表加 token_version 列；存量用户默认值 1，与新注册用户一致
    op.add_column(
        'users',
        sa.Column('token_version', sa.Integer(), nullable=False, server_default='1'),
    )

    # 写入默认系统设置（INSERT IGNORE：已有记录时不覆盖）
    # 注意：`key` 是 MySQL 保留字，必须用反引号转义
    op.execute(
        "INSERT IGNORE INTO settings (`key`, value, updated_at) VALUES "
        "('session_timeout_enabled', 'true', NOW()), "
        "('session_timeout_minutes', '120', NOW())"
    )


def downgrade() -> None:
    # 先删数据再删列：MySQL 的 DDL 不能回滚，DELETE 出错时列还在，库不会停在半截状态
    op.execute(
        "DELETE FROM settings WHERE `key` IN "
        "('session_timeout_enabled', 'session_timeout_minutes')"
    )
    op.drop_column('users', 'token_version')
