"""认证路由：注册 / 登录 / 当前用户信息 / token 刷新"""
import time
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, status, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..models import User, InviteCode, UserRole, File
from ..schemas import UserCreate, UserLogin, Token, UserWithStats
from ..core.security import (
    hash_password,
    verify_password,
    burn_password_check,
    create_access_token,
    decode_access_token,
)
from ..core.deps import get_current_user, security
from ..core.app_settings import (
    get_registration_enabled,
    get_default_quota_bytes,
    get_show_github_link,
    get_session_timeout_enabled,
    get_session_timeout_minutes,
)
from ..core.timeutil import utcnow
from ..core.invite_code import normalize_invite_code
from ..rate_limit import limiter
from .files import upload_reserved_bytes

router = APIRouter()

# 从输入密码登录起算，最多能续期这么久；超过后 /auth/refresh 拒绝，必须重新登录
MAX_SESSION_AGE_SECONDS = 30 * 24 * 3600


async def _issue_token(db: AsyncSession, user: User, auth_time: Optional[int] = None) -> str:
    """
    按系统设置签发 JWT：会话超时启用时 exp = 配置时长，否则用 JWT_EXPIRE_MINUTES（长期）。
    token_version 写入 ver：管理员踢人或禁用账号（递增版本号）后旧 token 立即失效。
    auth_time 是输入密码登录的时间（Unix 秒）：登录、注册时取当前时间，续期时沿用原值。
    """
    timeout_enabled = await get_session_timeout_enabled(db)
    if timeout_enabled:
        minutes = await get_session_timeout_minutes(db)
        expires_delta = timedelta(minutes=minutes)
    else:
        expires_delta = None  # 落到 create_access_token 的默认 JWT_EXPIRE_MINUTES
    if auth_time is None:
        auth_time = int(time.time())
    return create_access_token(
        data={"sub": str(user.id), "ver": user.token_version, "auth_time": auth_time},
        expires_delta=expires_delta,
    )


@router.post("/register", response_model=Token, status_code=status.HTTP_201_CREATED)
@limiter.limit("5/minute")  # 注册限流：每分钟 5 次
async def register(
    request: Request,
    user_in: UserCreate,
    db: AsyncSession = Depends(get_db),
):
    """
    用户注册：校验注册开关与邀请码，创建用户，返回 JWT。

    安全红线：
    - 注册开关关闭时一律拒绝（即便持有有效邀请码）
    - 邀请码必须有效（未使用、未过期），加行锁防止并发重复使用
    - 先验邀请码再查用户名：没有有效邀请码的人无法借注册接口探测用户名是否存在
    - 密码仅存哈希
    """
    # 1. 注册开关（安全红线：后台关闭注册后必须真正生效）
    if not await get_registration_enabled(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="系统已关闭注册",
        )

    # 2. 校验邀请码（FOR UPDATE：同一邀请码并发注册时只有一个能成功）
    #    输入不区分大小写、可不带短横线或夹空格，规范化成标准格式再查
    result = await db.execute(
        select(InviteCode)
        .where(
            InviteCode.code == normalize_invite_code(user_in.invite_code),
            InviteCode.used_by.is_(None),
            # used_at 非空即已用过（使用者被删除后 used_by 会置空，不能据此复用）
            InviteCode.used_at.is_(None),
        )
        .with_for_update()
    )
    invite = result.scalar_one_or_none()

    if not invite:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="邀请码无效或已被使用",
        )

    if invite.expires_at and invite.expires_at <= utcnow():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="邀请码已过期",
        )

    # 3. 校验用户名是否已存在（到这一步说明邀请码有效；用户名被占用时直接返回，邀请码不会被消耗）
    result = await db.execute(select(User).where(User.username == user_in.username))
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="用户名已被注册",
        )

    # 4. 创建用户（bcrypt 为 CPU 密集操作，放入线程池避免阻塞事件循环）
    password_hash = await run_in_threadpool(hash_password, user_in.password)
    new_user = User(
        username=user_in.username,
        password_hash=password_hash,
        role=UserRole.USER,  # 安全红线：注册只能得到普通用户
        quota_bytes=await get_default_quota_bytes(db),
        is_active=True,
    )
    db.add(new_user)
    try:
        await db.flush()
    except IntegrityError:
        # 用户名唯一约束：并发注册同名时兜底
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="用户名已被注册",
        )

    # 5. 标记邀请码已使用
    invite.used_by = new_user.id
    invite.used_at = utcnow()

    await db.commit()

    access_token = await _issue_token(db, new_user)
    return Token(access_token=access_token)


@router.post("/login", response_model=Token)
@limiter.limit("10/minute")  # 登录限流：每分钟 10 次
async def login(
    request: Request,
    credentials: UserLogin,
    db: AsyncSession = Depends(get_db),
):
    """
    用户登录：校验用户名密码，返回 JWT。

    安全红线：
    - 限流防爆破
    - 不泄露用户是否存在（错误信息一致，耗时一致）
    """
    result = await db.execute(select(User).where(User.username == credentials.username))
    user = result.scalar_one_or_none()

    if user is None:
        # 用户不存在也跑一次 bcrypt，避免按响应时间枚举用户名
        await run_in_threadpool(burn_password_check, credentials.password)
        password_ok = False
    else:
        password_ok = await run_in_threadpool(
            verify_password, credentials.password, user.password_hash
        )

    if not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="用户已被禁用",
        )

    access_token = await _issue_token(db, user)
    return Token(access_token=access_token)


@router.get("/me", response_model=UserWithStats)
async def get_current_user_info(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    获取当前用户信息 + 存储统计。

    安全红线：必须通过 get_current_user 依赖校验 JWT。
    """
    result = await db.execute(
        select(func.coalesce(func.sum(File.size), 0)).where(File.user_id == current_user.id)
    )
    used_bytes = result.scalar()

    return UserWithStats(
        id=current_user.id,
        username=current_user.username,
        role=current_user.role,
        quota_bytes=current_user.quota_bytes,
        is_active=current_user.is_active,
        created_at=current_user.created_at,
        used_bytes=used_bytes,
        reserved_bytes=await upload_reserved_bytes(db, current_user.id),
        show_github_link=await get_show_github_link(db),
        session_timeout_minutes=(
            await get_session_timeout_minutes(db)
            if await get_session_timeout_enabled(db)
            else 0
        ),
    )


@router.post("/refresh", response_model=Token)
@limiter.limit("30/minute")
async def refresh_token(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(security),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """
    刷新 JWT：在 token 仍有效期内调用，返回新 token（exp 顺延，ver 与 auth_time 不变）。
    前端在 token 快到期前调用，实现"有活动则自动续期"的会话超时逻辑。

    安全红线：必须持有有效 token 才能刷新（已过期或已被踢出的不能刷）；
    从输入密码登录起超过 MAX_SESSION_AGE_SECONDS（30 天）后拒绝刷新，泄露的 token 不能靠续期无限期使用。
    没有 auth_time 的 token（会话总时长上限上线前签发）以签发时间 iat 起算。
    限流 30 次/分钟，防止客户端 bug 造成洪泛。
    """
    # get_current_user 已校验过这个 token，这里只取登录时间
    payload = decode_access_token(credentials.credentials)
    auth_time = payload.get("auth_time", payload.get("iat"))
    if not isinstance(auth_time, int) or time.time() - auth_time > MAX_SESSION_AGE_SECONDS:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="登录已超过 30 天，请重新登录",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token = await _issue_token(db, current_user, auth_time=auth_time)
    return Token(access_token=access_token)
