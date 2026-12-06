"""运维脚本：create_superadmin（用户名规则、多个超管、默认配额）、cleanup_expired（过期访问码、孤儿目录）"""
import os
import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select, update

from app.config import settings
from app.core.timeutil import utcnow
from app.models import Setting, Text, User, UserRole
from scripts import cleanup_expired
from scripts.create_superadmin import find_existing_superadmin, username_error

from tests.helpers import new_text, set_code, STORAGE_ROOT, sync_connection, upload


# ---------- create_superadmin ----------

def test_find_existing_superadmin_with_several_superadmins(client, make_user, db):
    async def _find(session):
        user = await find_existing_superadmin(session)
        return user.id if user else None

    assert db(_find) is None
    first = make_user(UserRole.SUPERADMIN)
    make_user(UserRole.SUPERADMIN)
    assert db(_find) == first.id


@pytest.mark.parametrize("name", ["admin", "Admin_01", "a.b-c", "x" * 64])
def test_superadmin_username_accepts_registration_charset(name):
    assert username_error(name) is None


@pytest.mark.parametrize("name", ["ab", "x" * 65, "admin@home", "has space", "中文名字", "a/b"])
def test_superadmin_username_rejects_what_registration_rejects(name):
    """含 @ 的用户名会让「用户名@访问码」无法拆分，超管用户名与注册接口遵守同一条规则"""
    assert username_error(name)


def test_created_superadmin_gets_the_default_quota_setting(client, db, monkeypatch):
    from scripts import create_superadmin as script

    async def _set(s):
        s.add(Setting(key="default_quota_bytes", value="12345"))
    db(_set)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "newroot")
    monkeypatch.setattr(script.getpass, "getpass", lambda _prompt="": "password123")
    client.portal.call(script.create_superadmin)

    async def _quota(s):
        from sqlalchemy import select
        return (await s.execute(select(User.quota_bytes).where(User.username == "newroot"))).scalar_one()
    assert db(_quota) == 12345


# ---------- cleanup_expired ----------

def test_cleanup_clears_expired_codes_but_keeps_content(client, db, make_user):
    from scripts import cleanup_expired
    user = make_user()
    text_id = new_text(client, user, "keep me")["id"]
    file_id = upload(client, user, b"data").json()["id"]
    set_code(client, user, "text", text_id, code="old1")
    set_code(client, user, "file", file_id, code="live")

    async def _expire(s):
        await s.execute(update(Text).where(Text.id == text_id).values(access_expires_at=utcnow() - timedelta(minutes=1)))
    db(_expire)
    client.portal.call(cleanup_expired.cleanup)

    text = client.get(f"/api/texts/{text_id}", headers=user.headers).json()
    assert text["content"] == "keep me" and text["access_code"] is None and text["access_expires_at"] is None
    assert client.get("/api/files", headers=user.headers).json()["items"][0]["access_code"] == "live"


def test_orphan_scan_skips_temp_dir_removed_during_scan(client, monkeypatch):
    # 脚本在后端容器里跑，扫描期间上传的取消 / 完成可能正好删掉某个临时目录：跳过它，接着扫描用户目录
    vanishing = STORAGE_ROOT / "tmp" / str(uuid.uuid4())
    vanishing.mkdir(parents=True)
    gone_dir = STORAGE_ROOT / "999999"
    gone_dir.mkdir(parents=True)

    real_check = cleanup_expired.get_upload_temp_dir

    def check_then_cancel(upload_id):
        path = real_check(upload_id)
        if upload_id == vanishing.name:
            vanishing.rmdir()  # 名字校验之后、读修改时间之前，上传被取消
        return path

    monkeypatch.setattr(cleanup_expired, "get_upload_temp_dir", check_then_cancel)
    cutoff = utcnow() - timedelta(hours=settings.UPLOAD_SESSION_TTL_HOURS)
    client.portal.call(cleanup_expired.scan_orphans, cutoff)

    assert not vanishing.exists()
    assert not gone_dir.exists()  # 后面的用户目录扫描照常进行


def test_orphan_scan_keeps_user_registered_during_scan(client, monkeypatch):
    # 孤儿扫描开头取一份用户名单，清理临时目录期间新注册并上传的用户不在名单里：
    # 删用户目录前必须再确认一次，不能把他的文件当孤儿删掉
    gone_dir = STORAGE_ROOT / "999999"          # 用户已不存在：真正的孤儿
    gone_dir.mkdir(parents=True)
    (gone_dir / "leftover").write_bytes(b"x")

    stale_tmp = STORAGE_ROOT / "tmp" / str(uuid.uuid4())   # 过期且无会话记录的孤儿临时目录
    stale_tmp.mkdir(parents=True)
    old = (utcnow() - timedelta(hours=72)).timestamp()
    os.utime(stale_tmp, (old, old))

    real_cleanup = cleanup_expired.cleanup_upload_temp
    created = {}

    def cleanup_then_register_user(upload_id):
        real_cleanup(upload_id)
        # 此刻（名单已取、临时目录清理中）有新用户注册，并完成了第一次上传
        conn = sync_connection()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO users (username, password_hash, role, quota_bytes, is_active, created_at) "
                    "VALUES (%s, 'x', 'USER', 1048576, 1, NOW())",
                    (f"late-{uuid.uuid4().hex[:8]}",),
                )
                created["id"] = cur.lastrowid
        finally:
            conn.close()
        new_dir = STORAGE_ROOT / str(created["id"])
        new_dir.mkdir(parents=True)
        (new_dir / "first-upload").write_bytes(b"data")

    monkeypatch.setattr(cleanup_expired, "cleanup_upload_temp", cleanup_then_register_user)
    cutoff = utcnow() - timedelta(hours=settings.UPLOAD_SESSION_TTL_HOURS)
    client.portal.call(cleanup_expired.scan_orphans, cutoff)

    assert not stale_tmp.exists()
    assert not gone_dir.exists()
    assert (STORAGE_ROOT / str(created["id"]) / "first-upload").read_bytes() == b"data"
