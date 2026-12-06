"""系统设置读取：数据库 settings 表优先，没配置或是脏值时回落默认值
- 新用户默认配额：回落 .env 的 DEFAULT_QUOTA_BYTES
- 开放注册、显示 GitHub 链接：没配置时视为开启
- 会话超时开关：只有 "false" 才算关闭，没配置或其他值都按启用（异常值落在更严格的一边）
- 会话超时时长：没配置、不是整数或超出范围时为 120 分钟"""
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models import Setting
from ..schemas.admin import MAX_QUOTA_BYTES, SESSION_TIMEOUT_MINUTES_MIN, SESSION_TIMEOUT_MINUTES_MAX

# 会话超时：未配置时的默认值
SESSION_TIMEOUT_ENABLED_DEFAULT = True
SESSION_TIMEOUT_MINUTES_DEFAULT = 120


async def _get_value(db: AsyncSession, key: str) -> str | None:
    result = await db.execute(select(Setting.value).where(Setting.key == key))
    return result.scalar_one_or_none()


async def get_registration_enabled(db: AsyncSession) -> bool:
    """是否开放注册（未配置时默认开放，仍需有效邀请码）"""
    value = await _get_value(db, "registration_enabled")
    return value is None or value.lower() == "true"


async def get_show_github_link(db: AsyncSession) -> bool:
    """登录后侧栏是否显示项目的 GitHub 链接（未配置时默认显示）"""
    value = await _get_value(db, "show_github_link")
    return value is None or value.lower() == "true"


async def get_default_quota_bytes(db: AsyncSession) -> int:
    """新用户默认配额"""
    value = await _get_value(db, "default_quota_bytes")
    if value is None:
        return settings.DEFAULT_QUOTA_BYTES
    try:
        quota = int(value)
    except ValueError:
        return settings.DEFAULT_QUOTA_BYTES
    # 库里的脏值（负数或超过 1TB）回落默认值，避免注册时写入 users.quota_bytes 越界
    if quota < 0 or quota > MAX_QUOTA_BYTES:
        return settings.DEFAULT_QUOTA_BYTES
    return quota


async def get_session_timeout_enabled(db: AsyncSession) -> bool:
    """会话超时开关：只有 "false"（不分大小写）才算关闭；未配置或其他值都按启用"""
    value = await _get_value(db, "session_timeout_enabled")
    if value is None:
        return SESSION_TIMEOUT_ENABLED_DEFAULT
    return value.lower() != "false"


async def get_session_timeout_minutes(db: AsyncSession) -> int:
    """会话超时时长（分钟）；脏数据或超出范围时回落默认值"""
    value = await _get_value(db, "session_timeout_minutes")
    if value is None:
        return SESSION_TIMEOUT_MINUTES_DEFAULT
    try:
        minutes = int(value)
    except ValueError:
        return SESSION_TIMEOUT_MINUTES_DEFAULT
    if minutes < SESSION_TIMEOUT_MINUTES_MIN or minutes > SESSION_TIMEOUT_MINUTES_MAX:
        return SESSION_TIMEOUT_MINUTES_DEFAULT
    return minutes
