"""云剪切板：版本号与冲突检测、没有变化的保存、文本长度上限、历史的归档 / 排序 / 保留条数 / 恢复与删除"""
import pytest
from pydantic import ValidationError

from app.config import settings
from app.schemas.clipboard import ClipboardUpdate, MAX_CONTENT_BYTES

from tests.helpers import set_clipboard, set_code, ws_connect


def _history(client, user):
    return client.get("/api/clipboard/history", headers=user.headers).json()["items"]


# ---------- 版本号与冲突检测 ----------

def test_clipboard_version_and_conflict(client, make_user):
    user = make_user()
    assert client.get("/api/clipboard", headers=user.headers).json()["version"] == 0
    first = client.put("/api/clipboard", json={"content": "a", "base_version": 0}, headers=user.headers)
    assert first.status_code == 200 and first.json()["version"] == 1
    stale = client.put("/api/clipboard", json={"content": "b", "base_version": 0}, headers=user.headers)
    assert stale.status_code == 409
    assert client.get("/api/clipboard", headers=user.headers).json()["content"] == "a"


@pytest.mark.parametrize("with_code_first", [True, False])
def test_clipboard_code_before_any_content(client, make_user, with_code_first):
    # 还没有剪切板记录时也能先设访问码；随后第一次保存仍从版本 0 开始
    from tests.helpers import set_code
    user = make_user()
    if with_code_first:
        set_code(client, user, "clipboard")
    resp = client.put("/api/clipboard", json={"content": "first", "base_version": 0}, headers=user.headers)
    assert resp.status_code == 200 and resp.json()["version"] == 1
    assert resp.json()["access_code"] == ("mycode" if with_code_first else None)


# ---------- 没有变化的保存：不加版本号、不广播 ----------

def test_saving_unchanged_clipboard_keeps_version_and_does_not_broadcast(client, make_user):
    """云剪切板保存相同内容：不加版本号、不归档、不广播，别处带当前版本号保存不会被误报冲突"""
    user = make_user()
    first = client.put("/api/clipboard", json={"content": "same"}, headers=user.headers).json()
    assert first["version"] == 1
    with ws_connect(client, user.token) as ws:
        for body in ({"content": "same"}, {"content": "same", "base_version": 1}):
            resp = client.put("/api/clipboard", json=body, headers=user.headers)
            assert resp.status_code == 200 and resp.json()["version"] == 1 and resp.json()["content"] == "same"
            assert resp.json()["updated_at"] == first["updated_at"]
        changed = client.put("/api/clipboard", json={"content": "other", "base_version": 1}, headers=user.headers)
        assert changed.json()["version"] == 2
        # 前面两次没有广播：第一条收到的就是真正修改的那次
        assert ws.receive_json()["type"] == "clipboard_updated"
    history = client.get("/api/clipboard/history", headers=user.headers).json()["items"]
    assert [h["content"] for h in history] == ["same"]


def test_saving_empty_before_any_content_is_unchanged(client, make_user):
    """从没保存过时保存空内容：按「没变」处理，版本仍为 0，持有 version 0 的其他设备保存不会被误报冲突"""
    user = make_user()
    with ws_connect(client, user.token) as ws:
        resp = client.put("/api/clipboard", json={"content": "", "base_version": 0}, headers=user.headers)
        assert resp.status_code == 200 and resp.json()["version"] == 0 and resp.json()["content"] == ""
        ws.send_text('{"type":"ping"}')
        assert ws.receive_json() == {"type": "pong"}  # 没有 clipboard_updated 推送
    other = client.put("/api/clipboard", json={"content": "x", "base_version": 0}, headers=user.headers)
    assert other.status_code == 200 and other.json()["version"] == 1
    assert client.get("/api/clipboard/history", headers=user.headers).json()["items"] == []


def test_unchanged_clipboard_save_still_checks_version(client, make_user):
    user = make_user()
    client.put("/api/clipboard", json={"content": "a"}, headers=user.headers)
    client.put("/api/clipboard", json={"content": "b"}, headers=user.headers)
    stale = client.put("/api/clipboard", json={"content": "b", "base_version": 1}, headers=user.headers)
    assert stale.status_code == 409


# ---------- 文本长度上限（按 UTF-8 字节数） ----------

def test_clipboard_accepts_text_larger_than_64kb(client, make_user):
    # content 列为 MEDIUMTEXT：超过 TEXT 上限（64KB）的文本也要能完整存取，归档到历史时同样不截断
    user = make_user()
    big = "x" * (70 * 1024)
    set_clipboard(client, user, big)
    assert client.get("/api/clipboard", headers=user.headers).json()["content"] == big
    set_clipboard(client, user, "next")
    # 归档后完整保存：列表里超过 64KB 的内容只给开头，全文按 id 取
    [item] = client.get("/api/clipboard/history", headers=user.headers).json()["items"]
    assert item["content"] is None and item["size"] == len(big) and item["preview"] == "x" * 200
    assert client.get(f"/api/clipboard/history/{item['id']}", headers=user.headers).json()["content"] == big


def test_clipboard_limit_counts_utf8_bytes():
    # 字符数远低于上限，但 UTF-8 字节数超限（每个汉字 3 字节）
    too_long = "中" * (MAX_CONTENT_BYTES // 3 + 1)
    assert len(too_long) < MAX_CONTENT_BYTES
    with pytest.raises(ValidationError):
        ClipboardUpdate(content=too_long)


def test_clipboard_limit_allows_exact_bytes():
    ClipboardUpdate(content="a" * MAX_CONTENT_BYTES)


def test_escape_heavy_text_at_the_limit_fits_in_one_request(client, make_user):
    """全是换行的文本在上限处：JSON 里每个换行占 2 字节，请求体约 8MB，仍低于 Nginx 的 10MB"""
    user = make_user()
    body = "\n" * MAX_CONTENT_BYTES
    resp = client.put("/api/clipboard", json={"content": body}, headers=user.headers)
    assert resp.status_code == 200
    assert len(resp.request.content) < 10 * 1024 * 1024
    too_big = client.put("/api/clipboard", json={"content": body + "x"}, headers=user.headers)
    assert too_big.status_code == 422 and "4MB" in too_big.text


# ---------- 历史 ----------

def test_saving_same_content_does_not_duplicate_history(client, make_user):
    user = make_user()
    set_clipboard(client, user, "a")
    set_clipboard(client, user, "a")
    set_clipboard(client, user, "a")
    assert _history(client, user) == []


def test_restore_consumes_restored_history_entry(client, make_user):
    user = make_user()
    set_clipboard(client, user, "a")
    set_clipboard(client, user, "b")
    [entry] = _history(client, user)
    assert entry["content"] == "a"

    resp = client.post(f"/api/clipboard/history/{entry['id']}/restore", headers=user.headers)
    assert resp.status_code == 200 and resp.json()["content"] == "a"
    # "a" 被恢复后不再留在历史里，"b" 被归档
    assert [h["content"] for h in _history(client, user)] == ["b"]


def test_restore_of_same_content_still_consumes_the_history_entry(client, make_user):
    """恢复历史时内容与当前相同：历史条目照常被消耗，不能因为「内容没变」而留着"""
    user = make_user()
    client.put("/api/clipboard", json={"content": "a"}, headers=user.headers)
    client.put("/api/clipboard", json={"content": "b"}, headers=user.headers)
    client.put("/api/clipboard", json={"content": "a"}, headers=user.headers)
    [newest, oldest] = client.get("/api/clipboard/history", headers=user.headers).json()["items"]
    assert (newest["content"], oldest["content"]) == ("b", "a")
    resp = client.post(f"/api/clipboard/history/{oldest['id']}/restore", headers=user.headers)
    assert resp.status_code == 200 and resp.json()["content"] == "a"
    remaining = client.get("/api/clipboard/history", headers=user.headers).json()["items"]
    assert [h["content"] for h in remaining] == ["b"]


def test_history_order_is_stable_within_same_second(client, make_user):
    user = make_user()
    for text in ["v1", "v2", "v3", "v4"]:
        set_clipboard(client, user, text)
    # created_at 精度只到秒，多条可能相同，按 id 兜底后顺序固定为最新在前
    assert [h["content"] for h in _history(client, user)] == ["v3", "v2", "v1"]


def test_history_list_inlines_short_content_and_previews_long_content(client, make_user):
    """列表里不超过 64KB 的内容带全文，更长的只给开头与字节数；全文按 id 取，与列表顺序无关"""
    user = make_user()
    short, long_text = "短文本", "长" * 30000  # 90000 字节，超过 64KB
    for text in (short, long_text, "current"):
        set_clipboard(client, user, text)
    long_item, short_item = _history(client, user)  # 最新在前
    assert short_item["content"] == short and short_item["size"] == len(short.encode("utf-8"))
    assert long_item["content"] is None
    assert long_item["size"] == 90000 and long_item["preview"] == "长" * 200

    full = client.get(f"/api/clipboard/history/{long_item['id']}", headers=user.headers)
    assert full.status_code == 200
    assert full.json()["content"] == long_text and full.json()["size"] == 90000
    assert client.get("/api/clipboard/history/999999", headers=user.headers).status_code == 404


def test_history_keep_removes_oldest(client, make_user, monkeypatch):
    monkeypatch.setattr(settings, "HISTORY_KEEP", 2)
    user = make_user()
    for text in ["v1", "v2", "v3", "v4", "v5"]:
        set_clipboard(client, user, text)
    assert [h["content"] for h in _history(client, user)] == ["v4", "v3"]


def test_delete_history_broadcasts_clipboard_updated(client, make_user):
    user = make_user()
    client.put("/api/clipboard", json={"content": "a"}, headers=user.headers)
    client.put("/api/clipboard", json={"content": "b"}, headers=user.headers)
    [entry] = client.get("/api/clipboard/history", headers=user.headers).json()["items"]

    with ws_connect(client, user.token) as ws:
        resp = client.delete(f"/api/clipboard/history/{entry['id']}", headers=user.headers)
        assert resp.status_code == 204
        msg = ws.receive_json()
        assert msg["type"] == "clipboard_updated"
        assert "a" not in str(msg["data"])  # 只发信号，不带正文
