"""部署配置与代码一致：Nginx 请求体上限、静态页的安全头与 CSP、index.html 不含内联脚本、uvicorn 启动参数"""
import re
from pathlib import Path

import pytest

from app.schemas.clipboard import MAX_CONTENT_BYTES


def _nginx_locations():
    """nginx-common.conf 里每个 location 块：{开头那一行: 块内容}"""
    conf = DOCKER_DIR / "nginx-common.conf"
    if not conf.exists():
        pytest.skip("没有部署目录（如在镜像内运行）")
    text = conf.read_text(encoding="utf-8")
    blocks = re.findall(r"^(location [^\n{]+)\{(.*?)^\}", text, re.M | re.S)
    assert len(blocks) >= 5, "没有解析出 location 块"
    return {head.strip(): body for head, body in blocks}


DOCKER_DIR = Path(__file__).resolve().parents[2] / "deployment" / "docker"


# ---------- Nginx 请求体上限 ----------

def test_clipboard_limit_is_below_nginx_body_limit():
    conf = Path(__file__).resolve().parents[2] / "deployment" / "docker" / "nginx-common.conf"
    if not conf.exists():
        pytest.skip("没有部署目录（如在镜像内运行）")
    match = re.search(r"^client_max_body_size\s+(\d+)m;", conf.read_text(encoding="utf-8"), re.M)
    assert match, "nginx-common.conf 里没找到 client_max_body_size"
    # 超过 Nginx 上限的请求到不了后端（用户只看到 Nginx 的英文 413 页）。请求体是 JSON：
    # 换行、制表符、引号、反斜杠转义后占 2 字节，所以上限的 2 倍加上 JSON 外壳也要小于 Nginx 的上限
    assert MAX_CONTENT_BYTES * 2 + 1024 < int(match.group(1)) * 1024 * 1024


def test_chunk_size_must_fit_under_nginx_body_limit():
    """CHUNK_SIZE 填大了，上传会在 Nginx 被 413 拒绝：启动时就报清楚的错"""
    from pydantic import ValidationError
    from app.config import MAX_CHUNK_SIZE, Settings

    assert Settings(CHUNK_SIZE=MAX_CHUNK_SIZE).CHUNK_SIZE == MAX_CHUNK_SIZE
    for bad in (MAX_CHUNK_SIZE + 1, 10 * 1024 * 1024, 0, -1):
        with pytest.raises(ValidationError, match="CHUNK_SIZE"):
            Settings(CHUNK_SIZE=bad)
    conf = Path(__file__).resolve().parents[2] / "deployment" / "docker" / "nginx-common.conf"
    if conf.exists():
        match = re.search(r"^client_max_body_size\s+(\d+)m;", conf.read_text(encoding="utf-8"), re.M)
        assert MAX_CHUNK_SIZE < int(match.group(1)) * 1024 * 1024


# ---------- 静态页的安全头与内容安全策略 ----------

def test_every_static_location_repeats_all_security_headers():
    """Nginx 的 add_header 在子 location 里会覆盖外层的、不继承：每个自己写了 add_header 的静态 location 都要写全"""
    required = ["X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy", "Content-Security-Policy"]
    checked = 0
    for head, body in _nginx_locations().items():
        if "add_header" not in body:
            continue
        checked += 1
        for header in required:
            assert header in body, f"{head} 缺少 {header}"
    assert checked >= 4  # /、/index.html、/assets/、ACME 验证路径


def test_nginx_csp_blocks_inline_scripts_and_embedding():
    text = (DOCKER_DIR / "nginx-common.conf").read_text(encoding="utf-8") if DOCKER_DIR.exists() else ""
    if not text:
        pytest.skip("没有部署目录（如在镜像内运行）")
    csp = re.search(r'^set \$csp "([^"]+)";', text, re.M)
    assert csp, "没有找到 set $csp"
    policy = csp.group(1)
    assert "default-src 'self'" in policy and "frame-ancestors 'none'" in policy and "object-src 'none'" in policy
    script_src = re.search(r"script-src ([^;]+);", policy).group(1)
    assert script_src.strip() == "'self'", "script-src 不能放行内联脚本"
    assert "ws:" in policy and "wss:" in policy  # 部分浏览器的 'self' 不含同源 WebSocket


def test_index_html_has_no_inline_script():
    """CSP 的 script-src 'self' 会挡掉内联脚本：index.html 里只能有带 src 的脚本"""
    index = Path(__file__).resolve().parents[2] / "frontend" / "index.html"
    if not index.exists():
        pytest.skip("没有前端目录（如在镜像内运行）")
    for tag in re.findall(r"<script\b([^>]*)>(.*?)</script>", index.read_text(encoding="utf-8"), re.S):
        attrs, body = tag
        assert "src=" in attrs and not body.strip(), f"index.html 有内联脚本：{attrs} {body[:40]}"
    assert (index.parent / "public" / "theme-init.js").exists()


# ---------- uvicorn 启动参数 ----------

def test_backend_uvicorn_commands_agree_and_limit_ws_frame_size():
    """Dockerfile 的默认 CMD 与 compose 的 command 对代理头、WebSocket 帧大小的设置一致"""
    dockerfile = DOCKER_DIR / "Dockerfile.backend"
    compose = DOCKER_DIR / "docker-compose.yml"
    if not dockerfile.exists():
        pytest.skip("没有部署目录（如在镜像内运行）")
    for name, text in (("Dockerfile.backend", dockerfile.read_text(encoding="utf-8")),
                       ("docker-compose.yml", compose.read_text(encoding="utf-8"))):
        assert "--forwarded-allow-ips" in text and "172.28.0.0/16" in text, name
        assert "--ws-max-size 4096" in text or '"--ws-max-size", "4096"' in text, name

# ---------- 数据存放位置 ----------

def test_data_dirs_default_to_named_volumes():
    """.env 的 CLIPSYNC_MYSQL_DIR / CLIPSYNC_STORAGE_DIR 留空时用数据卷，填了用宿主机目录"""
    compose = DOCKER_DIR / "docker-compose.yml"
    if not compose.exists():
        pytest.skip("没有部署目录（如在镜像内运行）")
    text = compose.read_text(encoding="utf-8")
    assert "- ${CLIPSYNC_MYSQL_DIR:-mysql_data}:/var/lib/mysql" in text
    assert "- ${CLIPSYNC_STORAGE_DIR:-storage_data}:/app/storage" in text
    # 留空时引用的数据卷必须在顶层 volumes 里声明，否则 compose 报错
    top = text.split("\nvolumes:", 1)
    assert len(top) == 2, "docker-compose.yml 缺少顶层 volumes"
    assert re.search(r"^  mysql_data:", top[1], re.M)
    assert re.search(r"^  storage_data:", top[1], re.M)


def test_env_example_leaves_data_dirs_empty():
    """模板里两项留空：不填就是默认数据卷"""
    env = DOCKER_DIR / ".env.example"
    if not env.exists():
        pytest.skip("没有部署目录（如在镜像内运行）")
    lines = env.read_text(encoding="utf-8").splitlines()
    assert "CLIPSYNC_MYSQL_DIR=" in lines
    assert "CLIPSYNC_STORAGE_DIR=" in lines


def test_backend_user_id_is_fixed_for_host_storage_dir():
    """上传目录放宿主机时按 999 设属主：镜像里的用户编号要固定"""
    dockerfile = DOCKER_DIR / "Dockerfile.backend"
    if not dockerfile.exists():
        pytest.skip("没有部署目录（如在镜像内运行）")
    text = dockerfile.read_text(encoding="utf-8")
    assert "--uid 999" in text and "--gid 999" in text


def test_health_check_covers_data_dirs():
    script = DOCKER_DIR / "health_check.sh"
    if not script.exists():
        pytest.skip("没有部署目录（如在镜像内运行）")
    text = script.read_text(encoding="utf-8")
    assert "env_value CLIPSYNC_MYSQL_DIR" in text
    assert "env_value CLIPSYNC_STORAGE_DIR" in text

