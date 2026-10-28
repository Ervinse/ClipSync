"""管理后台：删除用户的完整清理、用户与文件列表、配额的上限与推送、邀请码批次与部署记录的备注"""
import pytest
from sqlalchemy import func, select
from starlette.websockets import WebSocketDisconnect

from app.core.timeutil import utcnow
from app.models import Clipboard, ClipboardHistory, File, InviteBatch, InviteCode, Text, User, UserRole

from tests.helpers import add_invite, new_text, set_code, STORAGE_ROOT, upload, ws_connect


# ---------- 删除用户 ----------

def test_delete_user_removes_all_data(client, db, make_user):
    superadmin = make_user(UserRole.SUPERADMIN)
    victim = make_user()

    add_invite(db, "USEDCODE", superadmin.id, used_by=victim.id, used_at=utcnow())

    upload(client, victim, b"file-data")
    client.put("/api/clipboard", json={"content": "a"}, headers=victim.headers)
    client.put("/api/clipboard", json={"content": "b"}, headers=victim.headers)
    set_code(client, victim, "clipboard")
    set_code(client, victim, "text", new_text(client, victim)["id"])

    resp = client.delete(f"/api/admin/users/{victim.id}", headers=superadmin.headers)
    assert resp.status_code == 204

    async def _counts(s):
        out = {}
        for model, col in [(User, User.id), (File, File.user_id), (Clipboard, Clipboard.user_id),
                           (ClipboardHistory, ClipboardHistory.user_id), (Text, Text.user_id)]:
            out[model.__name__] = (await s.execute(select(func.count()).select_from(model).where(col == victim.id))).scalar()
        return out
    assert all(v == 0 for v in db(_counts).values())
    assert not (STORAGE_ROOT / str(victim.id)).exists()

    # 使用者被删后，这张邀请码不能被重新使用
    reuse = client.post("/api/auth/register",
                        json={"username": "newbie", "password": "password123", "invite_code": "USEDCODE"})
    assert reuse.status_code == 400


def test_deleted_user_loses_token_and_websocket(client, make_user):
    """删除用户后：旧 token 立即 401，已连着的 WebSocket 被服务端关闭（1008），也不能再登录或重连"""
    superadmin, victim = make_user(UserRole.SUPERADMIN), make_user()
    assert client.get("/api/auth/me", headers=victim.headers).status_code == 200
    with ws_connect(client, victim.token) as ws:
        assert client.delete(f"/api/admin/users/{victim.id}", headers=superadmin.headers).status_code == 204
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
        assert exc.value.code == 1008
    assert client.get("/api/auth/me", headers=victim.headers).status_code == 401
    assert client.post("/api/auth/login", json={"username": victim.username, "password": "password123"}).status_code == 401
    with pytest.raises(WebSocketDisconnect):
        with ws_connect(client, victim.token) as ws:
            ws.receive_text()


def test_delete_admin_handles_their_invite_batches(client, db, make_user):
    """被删管理员的批次：码全未使用的批次整批删除；含已使用码的批次转记到执行删除的超管名下，备注保留"""
    superadmin, admin, member = make_user(UserRole.SUPERADMIN), make_user(UserRole.ADMIN), make_user()
    _, unused_batch = add_invite(db, "UNUSED01", admin.id, note="没用过")
    _, mixed_batch = add_invite(db, "USED0001", admin.id, note="用过一个", used_by=member.id, used_at=utcnow())
    add_invite(db, "UNUSED02", admin.id, batch_id=mixed_batch)

    assert client.delete(f"/api/admin/users/{admin.id}", headers=superadmin.headers).status_code == 204

    async def _rows(s):
        batches = (await s.execute(select(InviteBatch))).scalars().all()
        codes = (await s.execute(select(InviteCode))).scalars().all()
        return [(b.id, b.created_by, b.note) for b in batches], [(c.code, c.batch_id, c.created_by) for c in codes]
    batches, codes = db(_rows)
    assert batches == [(mixed_batch, superadmin.id, "用过一个")]
    assert codes == [("USED0001", mixed_batch, superadmin.id)]
    assert unused_batch != mixed_batch


# ---------- 用户与文件列表 ----------

def test_user_list_file_stats(client, make_user):
    admin = make_user(UserRole.ADMIN)
    owner, empty = make_user(), make_user()
    assert upload(client, owner, b"a" * 10).status_code == 200
    assert upload(client, owner, b"b" * 5).status_code == 200

    users = {u["id"]: u for u in client.get("/api/admin/users", headers=admin.headers).json()["items"]}
    assert (users[owner.id]["used_bytes"], users[owner.id]["file_count"]) == (15, 2)
    assert (users[empty.id]["used_bytes"], users[empty.id]["file_count"]) == (0, 0)

    detail = client.get(f"/api/admin/users/{owner.id}", headers=admin.headers).json()
    assert (detail["used_bytes"], detail["file_count"]) == (15, 2)


def test_admin_files_order_stable_within_same_second(client, make_user):
    admin, user = make_user(UserRole.ADMIN), make_user()
    ids = [upload(client, user, b"x", name=f"f{i}.txt").json()["id"] for i in range(3)]
    # created_at 精度只到秒，多条可能相同；按 id 兜底后最新在前
    resp = client.get("/api/admin/files", headers=admin.headers)
    assert resp.status_code == 200
    assert [f["id"] for f in resp.json()["items"]] == sorted(ids, reverse=True)


# ---------- 配额 ----------

def test_quota_has_upper_bound(client, make_user):
    superadmin, user = make_user(UserRole.SUPERADMIN), make_user()
    resp = client.patch(f"/api/admin/users/{user.id}/quota", json={"quota_bytes": 2 ** 62}, headers=superadmin.headers)
    assert resp.status_code == 422
    resp = client.patch("/api/admin/settings", json={"default_quota_bytes": 2 ** 62}, headers=superadmin.headers)
    assert resp.status_code == 422


def test_quota_update_broadcasts_to_target_user(client, make_user):
    superadmin, user = make_user(UserRole.SUPERADMIN), make_user()
    with ws_connect(client, user.token) as ws:
        resp = client.patch(f"/api/admin/users/{user.id}/quota",
                            json={"quota_bytes": 1024 * 1024}, headers=superadmin.headers)
        assert resp.status_code == 200
        msg = ws.receive_json()
        assert msg == {"type": "quota_updated", "data": {"quota_bytes": 1024 * 1024}}


# ---------- 备注：先去首尾空格再校验长度 ----------

def test_notes_with_surrounding_spaces_at_the_limit_are_accepted(client, db, make_user):
    from app.models import Deployment

    admin, superadmin = make_user(UserRole.ADMIN), make_user(UserRole.SUPERADMIN)
    batch = client.post("/api/admin/invite-batches", json={"note": f" {'字' * 100} "}, headers=admin.headers)
    assert batch.status_code == 200 and batch.json()["note"] == "字" * 100
    patched = client.patch(f"/api/admin/invite-batches/{batch.json()['id']}", json={"note": f"  {'字' * 100}  "},
                           headers=admin.headers)
    assert patched.status_code == 200

    async def _add(s):
        record = Deployment(app_version="1.0.0", commit_sha="a" * 12, branch="master", deployed_at=utcnow(), note="")
        s.add(record)
        await s.flush()
        return record.id
    record_id = db(_add)
    resp = client.patch(f"/api/admin/deployments/{record_id}", json={"note": f" {'字' * 200} "}, headers=superadmin.headers)
    assert resp.status_code == 200 and resp.json()["note"] == "字" * 200
