"""分片上传：初始化（分片大小、配额、会话数）、分片校验与并发写入、合并与失败处理、取消上传"""
import shutil
from datetime import timedelta

import pytest
from sqlalchemy import delete as sql_delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api import files as files_api
from app.api.files import _save_chunk
from app.config import settings
from app.core.timeutil import utcnow
from app.models import UploadSession

from tests.helpers import init_upload, post_chunk, race_with_row_lock, start_upload, STORAGE_ROOT, ws_connect


async def _count_sessions(session):
    return (await session.execute(select(func.count()).select_from(UploadSession))).scalar()


# ---------- 初始化 ----------

def test_chunk_size_is_capped_by_server(client, make_user):
    user = make_user(quota=10 * settings.CHUNK_SIZE)
    info = init_upload(client, user, 3 * settings.CHUNK_SIZE, chunk_size=100 * settings.CHUNK_SIZE).json()
    assert info["chunk_size"] == settings.CHUNK_SIZE


def test_tiny_chunk_size_is_raised_to_keep_chunk_count_bounded(client, make_user):
    user = make_user()
    resp = client.post(
        "/api/files/upload/init",
        json={"original_name": "a.bin", "total_size": 1024 * 1024, "chunk_size": 1},
        headers=user.headers,
    )
    assert resp.status_code == 200
    info = resp.json()
    assert info["total_chunks"] <= files_api.MAX_TOTAL_CHUNKS
    assert info["chunk_size"] * info["total_chunks"] >= 1024 * 1024


def test_pending_uploads_count_toward_quota(client, make_user):
    user = make_user(quota=2000)
    assert init_upload(client, user, 1500).status_code == 200
    # 第一个会话未完成，但已占用配额
    assert init_upload(client, user, 1000).status_code == 413


def test_upload_session_count_limited(client, make_user):
    user = make_user()
    for _ in range(settings.MAX_UPLOAD_SESSIONS_PER_USER):
        assert init_upload(client, user, 10).status_code == 200
    assert init_upload(client, user, 10).status_code == 429


def test_quota_enforced(client, make_user):
    user = make_user(quota=100)
    assert init_upload(client, user, 101).status_code == 413


def test_upload_init_judges_quota_read_after_taking_the_lock(client, make_user):
    """加锁后才读配额：管理员恰好同时调低配额时，本次 init 按新配额判断"""
    user = make_user()
    resp = race_with_row_lock(
        "SELECT id FROM users WHERE id = %s FOR UPDATE", (user.id,),
        "UPDATE users SET quota_bytes = 5 WHERE id = %s", (user.id,),
        lambda: init_upload(client, user, 100),
    )
    assert resp.status_code == 413


def test_init_mkdir_failure_leaves_no_session_row(client, make_user, db, monkeypatch):
    # 建临时目录失败（磁盘满、权限问题）时，不能留下客户端拿不到 upload_id 的会话行
    user = make_user()

    def boom(_upload_id):
        raise OSError("simulated: no space left on device")

    monkeypatch.setattr("app.api.files.ensure_upload_temp_dir", boom)
    for _ in range(settings.MAX_UPLOAD_SESSIONS_PER_USER + 1):
        with pytest.raises(OSError):
            init_upload(client, user, 100)
    assert db(_count_sessions) == 0

    monkeypatch.undo()
    assert init_upload(client, user, 100).status_code == 200


def test_init_commit_failure_removes_temp_dir(client, make_user, db, monkeypatch):
    # 先建目录、再写会话行之后，提交失败（数据库死锁、连接断开等）时要把刚建的目录删掉，不留孤儿目录
    user = make_user()
    tmp_root = STORAGE_ROOT / "tmp"
    real_commit = AsyncSession.commit
    seen = {"dir_existed_at_failure": False}

    async def commit_fails_once_dir_exists(self):
        # init 里只有最后一次提交发生在临时目录创建之后：让这一次失败
        if tmp_root.exists() and any(tmp_root.iterdir()):
            seen["dir_existed_at_failure"] = True
            raise RuntimeError("simulated: commit failed")
        return await real_commit(self)

    monkeypatch.setattr(AsyncSession, "commit", commit_fails_once_dir_exists)
    with pytest.raises(RuntimeError):
        init_upload(client, user, 100)
    monkeypatch.undo()

    assert seen["dir_existed_at_failure"], "没有走到「目录已建好、提交失败」这一步，测试没有意义"
    assert db(_count_sessions) == 0
    assert list(tmp_root.iterdir()) == []


# ---------- 分片 ----------

def test_cannot_write_into_other_users_upload(client, make_user):
    alice, bob = make_user(), make_user()
    upload_id = init_upload(client, alice, 100).json()["upload_id"]
    assert post_chunk(client, bob, upload_id, 0, b"x" * 10).status_code == 404
    assert client.post("/api/files/upload/complete", json={"upload_id": upload_id}, headers=bob.headers).status_code == 404


def test_forged_upload_id_rejected(client, make_user):
    user = make_user()
    forged = ("../" * 12)[:36]
    assert post_chunk(client, user, forged, 0, b"x").status_code == 404


def test_chunk_index_out_of_range(client, make_user):
    user = make_user()
    upload_id = init_upload(client, user, 100, chunk_size=100).json()["upload_id"]
    assert post_chunk(client, user, upload_id, 1, b"x").status_code == 400
    assert post_chunk(client, user, upload_id, -1, b"x").status_code == 422


def test_oversized_chunk_rejected(client, make_user):
    user = make_user()
    upload_id = init_upload(client, user, 100, chunk_size=10).json()["upload_id"]
    assert post_chunk(client, user, upload_id, 0, b"x" * 50).status_code == 413
    assert not any((STORAGE_ROOT / "tmp" / upload_id).iterdir())


def test_non_canonical_upload_id_is_404_everywhere(client, make_user):
    # 数据库排序规则不区分大小写，大写写法能查到会话行，必须在入口按「会话不存在」拦下
    user = make_user()
    upload_id = start_upload(client, user, 100)["upload_id"]
    upper = upload_id.upper()
    assert upper != upload_id

    assert post_chunk(client, user, upper, 0, b"x" * 100).status_code == 404
    resp = client.post("/api/files/upload/complete", json={"upload_id": upper}, headers=user.headers)
    assert resp.status_code == 404
    assert client.delete(f"/api/files/upload/{upper}", headers=user.headers).status_code == 404

    # 原会话不受影响
    assert post_chunk(client, user, upload_id, 0, b"x" * 100).status_code == 200
    resp = client.post("/api/files/upload/complete", json={"upload_id": upload_id}, headers=user.headers)
    assert resp.status_code == 200


def test_expired_session_with_out_of_range_chunk_is_404_not_400(client, db, make_user):
    user = make_user()
    uid = client.post(
        "/api/files/upload/init",
        json={"original_name": "a.bin", "total_size": 4, "chunk_size": 4},
        headers=user.headers,
    ).json()["upload_id"]

    async def _age(s):
        await s.execute(update(UploadSession).where(UploadSession.upload_id == uid)
                        .values(created_at=utcnow() - timedelta(days=30)))
    db(_age)
    resp = client.post("/api/files/upload/chunk", data={"upload_id": uid, "chunk_index": "99"},
                       files={"chunk_data": ("blob", b"data")}, headers=user.headers)
    assert resp.status_code == 404 and "过期" in resp.json()["detail"]


def test_retransmit_same_chunk_still_succeeds(client, make_user):
    """重传已落盘的分片：received_chunks 不变，显式 UPDATE 靠 FOUND_ROWS 仍匹配 1 行，返回 200 不误判为 404。"""
    user = make_user()
    info = start_upload(client, user, 2048)
    uid = info["upload_id"]

    r1 = post_chunk(client, user, uid, 0, b"x" * 1024)
    assert r1.status_code == 200 and r1.json()["received_chunks"] == 1

    r2 = post_chunk(client, user, uid, 0, b"x" * 1024)
    assert r2.status_code == 200 and r2.json()["received_chunks"] == 1


def test_chunk_404_when_session_deleted_during_write(client, db, make_user, monkeypatch):
    """模拟写盘后、UPDATE 前会话被并发删除：rowcount==0 时返回 404 并清理临时目录。"""
    user = make_user()
    info = start_upload(client, user, 10)
    uid = info["upload_id"]

    orig = files_api._count_chunks

    def spy(temp_dir):
        n = orig(temp_dir)

        async def _del(s):
            await s.execute(sql_delete(UploadSession).where(UploadSession.upload_id == uid))

        db(_del)  # 在线程池里借 portal 回主循环删除会话行，制造 UPDATE 命中 0 行的竞态
        return n

    monkeypatch.setattr(files_api, "_count_chunks", spy)

    resp = post_chunk(client, user, uid, 0, b"x" * 10)
    assert resp.status_code == 404
    assert not files_api.get_upload_temp_dir(uid).exists()  # 临时目录已被清理，不留孤儿


def test_chunk_404_when_write_hits_missing_dir(client, make_user, monkeypatch):
    """写盘时临时目录已不存在：_save_chunk 抛 FileNotFoundError，按会话已结束返回 404。"""
    user = make_user()
    info = start_upload(client, user, 10)
    uid = info["upload_id"]

    def boom(*args, **kwargs):
        raise FileNotFoundError()

    monkeypatch.setattr(files_api, "_save_chunk", boom)

    resp = post_chunk(client, user, uid, 0, b"x" * 10)
    assert resp.status_code == 404


def test_chunk_404_when_tempdir_removed_before_replace(client, make_user, monkeypatch):
    """写完分片、原子替换前临时目录被 rmtree：partial_path.replace 抛 FileNotFoundError，返回 404。"""
    user = make_user()
    info = start_upload(client, user, 10)
    uid = info["upload_id"]

    orig = files_api._save_chunk

    def wrapper(src, partial_path, limit):
        written = orig(src, partial_path, limit)
        shutil.rmtree(files_api.get_upload_temp_dir(uid), ignore_errors=True)  # 并发清理
        return written

    monkeypatch.setattr(files_api, "_save_chunk", wrapper)

    resp = post_chunk(client, user, uid, 0, b"x" * 10)
    assert resp.status_code == 404


def test_chunk_is_404_when_temp_dir_vanishes_after_write(client, make_user, monkeypatch):
    user = make_user()
    upload_id = start_upload(client, user, 100)["upload_id"]

    def vanished(_temp_dir):
        raise FileNotFoundError

    monkeypatch.setattr("app.api.files._count_chunks", vanished)
    assert post_chunk(client, user, upload_id, 0, b"x" * 100).status_code == 404


def test_complete_is_404_when_chunks_vanish_during_merge(client, make_user, db, monkeypatch):
    # 合并途中分片目录被定时清理或取消删掉：返回 404（不是 500），不入库、不留合并到一半的文件
    user = make_user()
    upload_id = start_upload(client, user, 100, chunk_size=50)["upload_id"]
    for index in range(2):
        assert post_chunk(client, user, upload_id, index, b"x" * 50).status_code == 200
    real_merge = files_api._merge_chunks

    def merge_after_cleanup(temp_dir, *args, **kwargs):
        shutil.rmtree(temp_dir)
        return real_merge(temp_dir, *args, **kwargs)

    monkeypatch.setattr(files_api, "_merge_chunks", merge_after_cleanup)
    resp = client.post("/api/files/upload/complete", json={"upload_id": upload_id}, headers=user.headers)
    assert resp.status_code == 404, resp.text
    assert client.get("/api/files", headers=user.headers).json()["total"] == 0
    assert db(_count_sessions) == 0
    user_dir = STORAGE_ROOT / str(user.id)
    assert not user_dir.exists() or list(user_dir.iterdir()) == []


def test_chunk_write_does_not_hold_db_connection(client, make_user, monkeypatch):
    # 写分片期间不占着数据库连接：大量并发上传时连接池不会被写盘耗尽
    from app.database import engine

    user = make_user()
    upload_id = start_upload(client, user, 100)["upload_id"]
    orig = files_api._save_chunk
    seen = {}

    def wrapper(src, partial_path, limit):
        seen["checked_out"] = engine.sync_engine.pool.checkedout()
        return orig(src, partial_path, limit)

    monkeypatch.setattr(files_api, "_save_chunk", wrapper)
    resp = post_chunk(client, user, upload_id, 0, b"x" * 100)
    assert resp.status_code == 200 and resp.json()["received_chunks"] == 1
    assert seen["checked_out"] == 0


def test_save_chunk_removes_partial_file_on_io_error(tmp_path):
    class _Source:
        calls = 0

        def read(self, _size):
            self.calls += 1
            if self.calls == 1:
                return b"x" * 10
            raise OSError(28, "No space left on device")

    partial = tmp_path / "0.part"
    with pytest.raises(OSError):
        _save_chunk(_Source(), partial, 1000)
    assert not partial.exists()


# ---------- 合并 ----------

def test_declared_size_mismatch_rejected(client, make_user):
    user = make_user()
    upload_id = init_upload(client, user, 20, chunk_size=10).json()["upload_id"]
    assert post_chunk(client, user, upload_id, 0, b"x" * 10).status_code == 200
    # 分片大小按索引校验：最后一片应为 10 字节，5 字节当场拒绝，不落盘
    assert post_chunk(client, user, upload_id, 1, b"x" * 5).status_code == 400
    resp = client.post("/api/files/upload/complete", json={"upload_id": upload_id}, headers=user.headers)
    assert resp.status_code == 400
    assert client.get("/api/files", headers=user.headers).json()["total"] == 0
    # 重传正确大小的分片后可以正常完成
    assert post_chunk(client, user, upload_id, 1, b"x" * 10).status_code == 200
    resp = client.post("/api/files/upload/complete", json={"upload_id": upload_id}, headers=user.headers)
    assert resp.status_code == 200
    assert resp.json()["size"] == 20


def test_concurrent_complete_same_upload_is_rejected(client, make_user):
    user = make_user()
    init = client.post(
        "/api/files/upload/init",
        json={"original_name": "a.txt", "total_size": 3, "chunk_size": 1024},
        headers=user.headers,
    ).json()
    files_api._completing.add(init["upload_id"])  # 模拟另一个 complete 正在合并
    try:
        resp = client.post("/api/files/upload/complete", json={"upload_id": init["upload_id"]}, headers=user.headers)
        assert resp.status_code == 409
    finally:
        files_api._completing.discard(init["upload_id"])


def test_complete_releases_lock_after_failure(client, make_user):
    user = make_user()
    init = client.post(
        "/api/files/upload/init",
        json={"original_name": "a.txt", "total_size": 3, "chunk_size": 1024},
        headers=user.headers,
    ).json()
    # 分片未上传，complete 返回 400，锁必须被释放
    resp = client.post("/api/files/upload/complete", json={"upload_id": init["upload_id"]}, headers=user.headers)
    assert resp.status_code == 400
    assert init["upload_id"] not in files_api._completing


def test_complete_db_error_after_merge_removes_merged_file_and_allows_retry(client, make_user, db, monkeypatch):
    user = make_user()
    upload_id = init_upload(client, user, 100).json()["upload_id"]
    assert post_chunk(client, user, upload_id, 0, b"x" * 100).status_code == 200

    async def boom(*args, **kwargs):
        raise RuntimeError("simulated: deadlock / lost connection")

    monkeypatch.setattr("app.api.files._reserved_bytes", boom)
    with pytest.raises(RuntimeError):
        client.post("/api/files/upload/complete", json={"upload_id": upload_id}, headers=user.headers)

    # 合并出的文件已删除，会话行和分片还在
    user_dir = STORAGE_ROOT / str(user.id)
    assert not user_dir.exists() or list(user_dir.iterdir()) == []
    assert db(_count_sessions) == 1
    assert (STORAGE_ROOT / "tmp" / upload_id / "0").exists()

    # 数据库恢复后重试 complete 成功，磁盘上只有一份文件
    monkeypatch.undo()
    resp = client.post("/api/files/upload/complete", json={"upload_id": upload_id}, headers=user.headers)
    assert resp.status_code == 200
    assert len(list(user_dir.iterdir())) == 1


def test_complete_gives_up_when_upload_is_cancelled_during_merge(client, db, make_user, monkeypatch):
    user = make_user()
    info = client.post(
        "/api/files/upload/init",
        json={"original_name": "a.bin", "total_size": 4, "chunk_size": 4},
        headers=user.headers,
    ).json()
    uid = info["upload_id"]
    assert client.post("/api/files/upload/chunk", data={"upload_id": uid, "chunk_index": "0"},
                       files={"chunk_data": ("blob", b"data")}, headers=user.headers).status_code == 200

    real_merge = files_api._merge_chunks

    def merge_then_session_vanishes(*args, **kwargs):
        size = real_merge(*args, **kwargs)

        async def _cancel(s):
            await s.execute(sql_delete(UploadSession).where(UploadSession.upload_id == uid))
        db(_cancel)  # 合并途中另一个请求取消了上传 / 定时清理删掉了会话
        return size
    monkeypatch.setattr(files_api, "_merge_chunks", merge_then_session_vanishes)

    with ws_connect(client, user.token) as ws:
        resp = client.post("/api/files/upload/complete", json={"upload_id": uid}, headers=user.headers)
        assert resp.status_code == 404
        ws.send_text('{"type":"ping"}')
        assert ws.receive_json() == {"type": "pong"}  # 没有 file_added 推送
    assert client.get("/api/files", headers=user.headers).json()["total"] == 0
    assert not files_api.get_upload_temp_dir(uid).exists()
    from tests.helpers import STORAGE_ROOT
    user_dir = STORAGE_ROOT / str(user.id)
    assert not user_dir.exists() or list(user_dir.iterdir()) == []  # 合并出的文件已删除


# ---------- 取消上传与 reserved_bytes ----------

def test_cancel_other_users_upload_returns_404(client, make_user):
    alice, bob = make_user(), make_user()
    uid = init_upload(client, alice, 2048).json()["upload_id"]
    assert client.delete(f"/api/files/upload/{uid}", headers=bob.headers).status_code == 404
    # alice 的会话不受影响，仍可取消
    assert client.delete(f"/api/files/upload/{uid}", headers=alice.headers).status_code == 204


def test_cancel_releases_quota_and_allows_init(client, make_user):
    user = make_user(quota=3000)
    resp = init_upload(client, user, 2500)
    assert resp.status_code == 200
    uid = resp.json()["upload_id"]

    # 会话占着 2500 字节，再开一个会超配
    assert init_upload(client, user, 2500).status_code == 413
    assert client.get("/api/auth/me", headers=user.headers).json()["reserved_bytes"] == 2500
    assert client.get("/api/files", headers=user.headers).json()["reserved_bytes"] == 2500

    assert client.delete(f"/api/files/upload/{uid}", headers=user.headers).status_code == 204
    assert client.get("/api/auth/me", headers=user.headers).json()["reserved_bytes"] == 0
    assert init_upload(client, user, 2500).status_code == 200


def test_cancel_removes_temp_dir(client, make_user):
    user = make_user()
    uid = init_upload(client, user, 2048).json()["upload_id"]
    assert (STORAGE_ROOT / "tmp" / uid).is_dir()
    client.delete(f"/api/files/upload/{uid}", headers=user.headers)
    assert not (STORAGE_ROOT / "tmp" / uid).exists()


def test_cancel_unknown_upload_returns_404(client, make_user):
    user = make_user()
    fake = "00000000-0000-4000-8000-000000000000"
    assert client.delete(f"/api/files/upload/{fake}", headers=user.headers).status_code == 404
