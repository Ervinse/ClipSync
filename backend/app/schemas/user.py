"""用户相关 Pydantic 模型"""
from datetime import datetime
from pydantic import BaseModel, Field, field_validator

from ..core.security import BCRYPT_MAX_BYTES
from ..models import UserRole

# 用户名只能含字母、数字与 _ . -：快速访问码「用户名@访问码」按 @ 拆分，用户名里不能出现 @。
# 注册接口与 scripts/create_superadmin.py 共用这些规则
USERNAME_MIN_LENGTH = 3
USERNAME_MAX_LENGTH = 64
PASSWORD_MIN_LENGTH = 8
USERNAME_PATTERN = r"^[A-Za-z0-9_.\-]+$"


class UserCreate(BaseModel):
    """注册请求"""
    username: str = Field(..., min_length=USERNAME_MIN_LENGTH, max_length=USERNAME_MAX_LENGTH, pattern=USERNAME_PATTERN, description="用户名")
    password: str = Field(..., min_length=PASSWORD_MIN_LENGTH, max_length=BCRYPT_MAX_BYTES, description="密码")
    invite_code: str = Field(..., min_length=1, max_length=32, description="邀请码")

    @field_validator("password")
    @classmethod
    def _password_bytes(cls, value: str) -> str:
        # bcrypt 只处理前 72 字节，多字节字符需按字节计算
        if len(value.encode("utf-8")) > BCRYPT_MAX_BYTES:
            raise ValueError(f"密码不能超过 {BCRYPT_MAX_BYTES} 字节")
        return value


class UserLogin(BaseModel):
    """登录请求"""
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


class Token(BaseModel):
    """JWT 令牌响应"""
    access_token: str
    token_type: str = "bearer"


class UserWithStats(BaseModel):
    """当前用户信息（不含 password_hash）+ 存储统计 + 站点级显示开关"""
    id: int
    username: str
    role: UserRole
    quota_bytes: int
    is_active: bool
    created_at: datetime
    used_bytes: int  # 已用空间（需要业务层计算）
    reserved_bytes: int  # 进行中上传会话占用的配额
    show_github_link: bool  # 系统设置：侧栏是否显示 GitHub 链接（普通用户读不了后台设置接口，随 /auth/me 下发）
    session_timeout_minutes: int  # 会话超时时长（分钟）；0 表示未启用，前端据此启动/停用超时监控
