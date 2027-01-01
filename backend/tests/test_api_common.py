"""接口的通用行为：安全响应头与 CSP、CORS 白名单、HSTS 开关、未捕获异常 500、校验错误的响应、报错文案统一、同一条内容被并发删除"""
import pytest

from app.api import files as files_api
from app.config import settings
from app.models import UserRole

from tests.helpers import new_text, race_with_row_lock, upload


# ---------- 安全响应头 ----------

def test_security_headers_present(client):
    resp = client.get("/")
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.headers["x-frame-options"] == "DENY"


def test_api_responses_carry_a_restrictive_csp(client, make_user):
    """接口响应不是页面：不允许加载任何资源、不允许被嵌入（成功与失败的响应都带）"""
    user = make_user()
    expected = "default-src 'none'; frame-ancestors 'none'"
    assert client.get("/api/auth/me", headers=user.headers).headers["content-security-policy"] == expected
    assert client.get("/api/auth/me").headers["content-security-policy"] == expected


def test_cors_allows_only_whitelisted_origin(client):
    """安全红线：只有 CORS_ORIGINS 白名单里的来源拿得到跨域许可，其他来源（含预检请求）都拿不到"""
    allowed = settings.CORS_ORIGINS_LIST[0]
    evil = "https://evil.example.com"
    assert client.get("/", headers={"Origin": allowed}).headers["access-control-allow-origin"] == allowed
    assert "access-control-allow-origin" not in client.get("/", headers={"Origin": evil}).headers
    preflight = client.options(
        "/api/auth/me",
        headers={"Origin": evil, "Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "Authorization"},
    )
    assert "access-control-allow-origin" not in preflight.headers


def test_hsts_follows_setting(client, monkeypatch):
    """HSTS 只在 HSTS_ENABLED 开启时下发：HTTP 部署时发了会让浏览器之后拒绝访问"""
    monkeypatch.setattr(settings, "HSTS_ENABLED", False)
    assert "strict-transport-security" not in client.get("/").headers
    monkeypatch.setattr(settings, "HSTS_ENABLED", True)
    assert client.get("/").headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"


def test_unhandled_error_returns_chinese_500_with_security_headers(client, make_user, monkeypatch):
    """接口里抛出未捕获的异常：返回 500 + 中文 detail，安全头照常带上"""
    from app.api import auth as auth_api

    user = make_user()

    async def _boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr(auth_api, "get_session_timeout_minutes", _boom)
    # 共用的 client 默认把服务端异常抛回测试；这里要看真实返回给浏览器的响应。
    # 不另开 TestClient：另开的事件循环会拿到属于原循环的数据库连接
    monkeypatch.setattr(client._transport, "raise_server_exceptions", False)
    resp = client.get("/api/auth/me", headers=user.headers)
    assert resp.status_code == 500
    assert resp.json() == {"detail": "服务器内部错误"}
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in resp.headers["Content-Security-Policy"]


# ---------- 校验错误的响应 ----------

def test_lone_surrogate_in_body_is_422_not_500(client, make_user):
    """JSON 里的孤立代理字符（"\\ud800"）无法编码成 UTF-8：校验错误的响应不能回传原始输入，否则变 500"""
    user = make_user()
    headers = {**user.headers, "Content-Type": "application/json"}
    for path, body in (
        ("/api/texts", '{"title":"\\ud800","content":"x"}'),
        ("/api/clipboard", '{"content":"\\ud800"}'),
        ("/api/files/upload/init", '{"original_name":"\\ud800.txt","total_size":5,"chunk_size":5}'),
    ):
        method = client.put if path == "/api/clipboard" else client.post
        resp = method(path, content=body, headers=headers)
        assert resp.status_code == 422, (path, resp.status_code)

    # 免登录入口同样不能 500
    resp = client.post(
        "/api/access/login", content='{"full_code":"\\ud800@abcd"}', headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422


def test_validation_error_does_not_echo_input(client):
    """422 详情只含 type / loc / msg，不把客户端提交的内容（如密码）原样返回"""
    bad = client.post("/api/auth/register", json={"username": "ab", "password": "pw-secret-123", "invite_code": "x"})
    assert bad.status_code == 422
    for item in bad.json()["detail"]:
        assert set(item) == {"type", "loc", "msg"}
    assert "pw-secret-123" not in bad.text


# ---------- 报错文案：不存在与无权统一 ----------

def test_not_found_messages_are_consistent(client, make_user):
    owner, other = make_user(), make_user()
    superadmin = make_user(UserRole.SUPERADMIN)
    file_id = upload(client, owner, b"data").json()["id"]
    assert client.get(f"/api/files/{file_id}/download", headers=other.headers).json()["detail"] == "文件不存在或无权访问"
    assert client.delete(f"/api/files/{file_id}", headers=other.headers).json()["detail"] == "文件不存在或无权访问"
    # 超管只读接口：不存在就是不存在，不带「无权访问」
    assert client.get(f"/api/admin/users/{owner.id}/texts/999999", headers=superadmin.headers).json()["detail"] == "文本不存在"
    assert client.get(f"/api/admin/users/{owner.id}/clipboard/history/999999",
                      headers=superadmin.headers).json()["detail"] == "历史记录不存在"
    # 上传会话：几处 404 用同一句
    messages = {
        client.delete("/api/files/upload/" + "0" * 8 + "-0000-0000-0000-" + "0" * 12, headers=owner.headers).json()["detail"],
        client.post("/api/files/upload/complete", json={"upload_id": "1" * 8 + "-1111-1111-1111-" + "1" * 12},
                    headers=owner.headers).json()["detail"],
    }
    assert messages == {files_api.SESSION_GONE_DETAIL}


# ---------- 并发：同一条内容被同时删除 ----------

@pytest.mark.parametrize("kind", ["history", "text", "file"])
def test_second_of_two_concurrent_deletes_gets_404(client, make_user, kind):
    """同一条历史 / 文本 / 文件被同时删除：先提交的成功，后到的返回 404（不是 204，也不重复广播）"""
    user = make_user()
    if kind == "history":
        client.put("/api/clipboard", json={"content": "a"}, headers=user.headers)
        client.put("/api/clipboard", json={"content": "b"}, headers=user.headers)
        row_id = client.get("/api/clipboard/history", headers=user.headers).json()["items"][0]["id"]
        url, table = f"/api/clipboard/history/{row_id}", "clipboard_history"
    elif kind == "text":
        row_id = new_text(client, user)["id"]
        url, table = f"/api/texts/{row_id}", "texts"
    else:
        row_id = upload(client, user, b"data").json()["id"]
        url, table = f"/api/files/{row_id}", "files"
    resp = race_with_row_lock(
        f"SELECT id FROM {table} WHERE id = %s FOR UPDATE", (row_id,),
        f"DELETE FROM {table} WHERE id = %s", (row_id,),
        lambda: client.delete(url, headers=user.headers),
    )
    assert resp.status_code == 404
