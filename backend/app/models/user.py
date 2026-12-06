"""用户表模型"""
from datetime import datetime
import enum
from sqlalchemy import BigInteger, Integer, String, Boolean, DateTime, Enum
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func

from ..database import Base


class UserRole(str, enum.Enum):
    """用户角色枚举"""
    USER = "user"
    ADMIN = "admin"
    SUPERADMIN = "superadmin"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[UserRole] = mapped_column(Enum(UserRole), default=UserRole.USER, nullable=False)
    quota_bytes: Mapped[int] = mapped_column(BigInteger, default=104857600, nullable=False)  # 默认 100MB
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # 踢人机制：登录时写入 JWT；每次请求比对，不一致则 401。管理员调用 kick 接口时 +1
    token_version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), nullable=False)
