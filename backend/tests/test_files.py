"""文件：按 UUID 存储与路径穿越防护、下载的响应头与类型、文件名清洗、下载时磁盘文件丢失、文件列表排序"""
import uuid

import pytest
from sqlalchemy import update

from app.core import storage
from app.core.timeutil import utcnow
from app.models import File

from tests.helpers import quick_headers, set_code, STORAGE_ROOT, upload


def _upload_and_lose_disk_file(client, user):
    file_id = upload(client, user, b"hello").json()["id"]
    for path in (STORAGE_ROOT / str(user.id)).iterdir():
        path.unlink()
    return file_id


def test_upload_roundtrip_stores_under_uuid(client, make_user):
    user = make_user()
    resp = upload(client, user, b"x" * 3000, name="../../evil.txt")
    assert resp.status_code == 200
    stored = list((STORAGE_ROOT / str(user.id)).iterdir())
    assert len(stored) == 1
    uuid.UUID(stored[0].name)  # 磁盘名是 UUID，而不是用户给的名字
    assert not any(p.name == "evil.txt" for p in STORAGE_ROOT.rglob("*"))


@pytest.mark.parametrize("bad", ["../../etc/passwd", "..", "a/b", "not-a-uuid"])
def test_storage_rejects_non_uuid_names(bad):
    with pytest.raises(ValueError):
        storage.get_file_path(1, bad)
    with pytest.raises(ValueError):
        storage.get_upload_temp_dir(bad)


def test_content_disposition_header_injection(client, make_user):
    user = make_user()
    name = 'a".txt\r\nX-Evil: 1'
    file_id = upload(client, user, b"data", name=name).json()["id"]
    resp = client.get(f"/api/files/{file_id}/download", headers=user.headers)
    assert resp.status_code == 200
    assert "x-evil" not in {k.lower() for k in resp.headers.keys()}
    disposition = resp.headers["content-disposition"]
    assert "\r" not in disposition and "\n" not in disposition
    assert "filename*=UTF-8''" in disposition
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_unicode_filename_download(client, make_user):
    user = make_user()
    file_id = upload(client, user, b"data", name="报告 2024.pdf").json()["id"]
    disposition = client.get(f"/api/files/{file_id}/download", headers=user.headers).headers["content-disposition"]
    assert disposition.isascii()


@pytest.mark.parametrize("name", ["page.html", "image.svg", "note.txt", "noext"])
def test_download_is_always_an_octet_stream(client, make_user, name):
    """用户能上传 .html / .svg：下载一律按二进制流下发，浏览器不会把它当页面解析；列表里的 mime_type 照常显示"""
    user = make_user()
    uploaded = upload(client, user, b"<script>alert(1)</script>", name=name).json()
    resp = client.get(f"/api/files/{uploaded['id']}/download", headers=user.headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "application/octet-stream"
    assert resp.headers["content-disposition"].startswith("attachment;")
    assert resp.headers["x-content-type-options"] == "nosniff"
    listed = client.get("/api/files", headers=user.headers).json()["items"][0]
    assert listed["mime_type"] == uploaded["mime_type"]


def test_filename_drops_direction_and_zero_width_characters(client, make_user):
    """方向控制符能把 invoice<U+202E>fdp.exe 显示成 invoiceexe.pdf，零宽字符能让两个文件名看起来一样：入库前删掉"""
    user = make_user()
    assert upload(client, user, b"data", name="invoice‮fdp.exe").json()["original_name"] == "invoicefdp.exe"
    assert upload(client, user, b"data", name="re​port﻿.pdf").json()["original_name"] == "report.pdf"


def test_sanitize_filename_keeps_legitimate_characters():
    from app.core.http_utils import sanitize_filename
    assert sanitize_filename("报告 2024.pdf") == "报告 2024.pdf"
    assert sanitize_filename("👨‍👩‍👧.png") == "👨‍👩‍👧.png"  # emoji 组合序列用的零宽连接符保留
    assert sanitize_filename("می‌خواهم.txt") == "می‌خواهم.txt"            # 波斯语用的零宽非连接符保留
    assert sanitize_filename("a\x85b c d.txt") == "a_b_c_d.txt"
    assert sanitize_filename("‮​") == "file"
    assert "/" not in sanitize_filename("../../evil.txt") and "\\" not in sanitize_filename("..\\evil.txt")


def test_sanitize_filename_strips_c1_controls_and_hangul_fillers():
    """C1 控制字符替换成下划线；Hangul 填充符显示为空白、能让两个文件名看起来一样，删除"""
    from app.core.http_utils import sanitize_filename
    assert sanitize_filename("a\x80b\x9bc.txt") == "a_b_c.txt"
    fillers = "".join(chr(c) for c in (0x115F, 0x1160, 0x3164, 0xFFA0))
    assert sanitize_filename(f"re{fillers}port.pdf") == "report.pdf"
    assert sanitize_filename(fillers) == "file"


# ---------- 下载时磁盘文件丢失 ----------

def test_owner_download_missing_file_returns_404(client, make_user):
    user = make_user()
    file_id = _upload_and_lose_disk_file(client, user)
    resp = client.get(f"/api/files/{file_id}/download", headers=user.headers)
    assert resp.status_code == 404
    assert resp.json()["detail"] == "文件已丢失"


def test_quick_download_missing_file_looks_like_deleted(client, make_user):
    from tests.helpers import set_code, quick_headers
    user = make_user()
    file_id = _upload_and_lose_disk_file(client, user)
    set_code(client, user, "file", file_id)
    headers = quick_headers(client, f"{user.username}@mycode")
    resp = client.get(f"/api/access/files/{file_id}/download", headers=headers)
    assert resp.status_code == 404
    assert resp.json()["detail"] == "内容不存在或访问码已失效"


def test_download_still_works(client, make_user):
    user = make_user()
    file_id = upload(client, user, b"x" * 3000).json()["id"]
    resp = client.get(f"/api/files/{file_id}/download", headers=user.headers)
    assert resp.status_code == 200
    assert resp.content == b"x" * 3000
    assert resp.headers["content-length"] == "3000"


# ---------- 文件列表：同一秒上传的文件顺序稳定 ----------

def test_file_list_is_newest_first_within_the_same_second(client, db, make_user):
    user = make_user()
    ids = [upload(client, user, b"x", name=f"f{i}.txt").json()["id"] for i in range(4)]
    same_second = utcnow().replace(microsecond=0)

    async def _flatten(s):
        await s.execute(update(File).where(File.user_id == user.id).values(created_at=same_second))
    db(_flatten)
    listed = [f["id"] for f in client.get("/api/files", headers=user.headers).json()["items"]]
    assert listed == sorted(ids, reverse=True)
