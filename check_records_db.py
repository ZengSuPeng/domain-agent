r"""校验 RECORDS_DATABASE_URL 是否可用：连接 + 建表 + 真实查询。

用法（仓库根目录）：
    .\.venv\Scripts\python.exe check_records_db.py
"""
import os
import re
import sys

# 与控制台编码解耦：Windows 下管道输出默认 cp936，中文会变乱码
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "src"))

# 复用 main.py 的 .env 解析规则，但不导入 main（避免顺带挂静态资源/中间件）
_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(.*?)\s*$")
env_path = os.path.join(BASE, ".env")
if os.path.exists(env_path):
    for line in open(env_path, encoding="utf-8-sig").read().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_LINE_RE.match(line)
        if m:
            os.environ.setdefault(m.group(1), m.group(2).strip().strip('"').strip("'"))

from domain_agent import records  # noqa: E402

dsn = records.database_url()
print("configured :", records.is_configured())
print("dsn        :", re.sub(r"://([^:/@]+):[^@]+@", r"://\1:***@", dsn) or "(空)")
if not dsn:
    print("!! .env 里没有 RECORDS_DATABASE_URL / DATABASE_URL")
    sys.exit(1)

try:
    records.init_db()
except records.RecordsUnavailable as exc:
    print("!! 建表失败：", exc)
    sys.exit(1)

try:
    data = records.list_records("__selftest__", limit=1, offset=0)
    print("list_records:", data)
    print("OK：连接、建表、查询三步全通")
except records.RecordsUnavailable as exc:
    print("!! 查询失败：", exc)
    sys.exit(1)
