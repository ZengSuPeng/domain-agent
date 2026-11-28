r"""把「已收录的风险域名」从旧库 / 本地 JSON 合并迁移到目标库（Neon）。

背景：线上此前用的是 Render 免费 Postgres，创建 30 天后会锁死、再过 14 天连数据删除。
本脚本把「旧库数据 + 本地 unavailable_domains.json」按域名合并去重后写入目标库，
默认只读不写（会先落一份备份文件，确认无误再加 --apply 真正写入）。

用法（仓库根目录）：
    # 1) 预演：只读取 + 生成备份，不写目标库
    .\.venv\Scripts\python.exe migrate_blacklist.py --old "postgresql://..."

    # 2) 确认后真正写入（目标库默认取 .env 的 RECORDS_DATABASE_URL）
    .\.venv\Scripts\python.exe migrate_blacklist.py --old "postgresql://..." --apply

    # 只迁本地 JSON（旧库已过期或不需要时）
    .\.venv\Scripts\python.exe migrate_blacklist.py --apply

参数：
    --old       Render Postgres 的 External Database URL（可省略）
    --new       目标库连接串（省略时读 .env 的 RECORDS_DATABASE_URL / DATABASE_URL）
    --apply     真正写入目标库；不加则只预演
    --no-json   不合并本地 unavailable_domains.json
"""
import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(BASE, "src"))

JSON_PATH = os.path.join(BASE, "src", "domain_agent", "unavailable_domains.json")

_ENV_LINE_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[:=]\s*(.*?)\s*$")


def load_env():
    env_path = os.path.join(BASE, ".env")
    if not os.path.exists(env_path):
        return
    for line in open(env_path, encoding="utf-8-sig").read().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        m = _ENV_LINE_RE.match(line)
        if m:
            os.environ.setdefault(m.group(1), m.group(2).strip().strip('"').strip("'"))


def mask(dsn):
    return re.sub(r"://([^:/@]+):[^@]+@", r"://\1:***@", dsn or "")


def parse_time(value):
    """把 '2026-11-19T08:38:06Z' 之类的字符串转成 datetime；失败返回 None。"""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def read_old_db(dsn):
    """读旧库的 unavailable_domains；连不上或表不存在时返回 ([] , 原因)。"""
    import psycopg2

    try:
        conn = psycopg2.connect(dsn, connect_timeout=15)
    except psycopg2.Error as exc:
        return [], f"连接失败：{str(exc).strip()[:160]}"
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT domain, reason, added_at FROM unavailable_domains ORDER BY added_at"
            )
            rows = cur.fetchall()
    except psycopg2.Error as exc:
        conn.rollback()
        return [], f"查询失败：{str(exc).strip()[:160]}"
    finally:
        conn.close()

    return (
        [
            {"domain": (r[0] or "").strip().lower(), "reason": r[1] or "", "added_at": parse_time(r[2])}
            for r in rows
            if r[0]
        ],
        "",
    )


def read_json_file():
    if not os.path.exists(JSON_PATH):
        return [], "文件不存在"
    try:
        with open(JSON_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        return [], f"读取失败：{exc}"
    if not isinstance(data, list):
        return [], "格式不是数组"
    rows = []
    for item in data:
        if not isinstance(item, dict):
            continue
        domain = str(item.get("domain") or "").strip().lower()
        if not domain:
            continue
        rows.append(
            {"domain": domain, "reason": item.get("reason") or "", "added_at": parse_time(item.get("added_at"))}
        )
    return rows, ""


def merge(old_rows, json_rows):
    """按域名合并：保留 added_at 较新的那条；同时间则以先到的为准。"""
    merged = {}
    conflicts = 0
    for row in list(old_rows) + list(json_rows):
        domain = row["domain"]
        exist = merged.get(domain)
        if exist is None:
            merged[domain] = dict(row)
            continue
        conflicts += 1
        if (row["added_at"] or datetime.min.replace(tzinfo=timezone.utc)) > (
            exist["added_at"] or datetime.min.replace(tzinfo=timezone.utc)
        ):
            merged[domain] = dict(row)
    return merged, conflicts


def write_backup(old_rows, json_rows, merged):
    path = os.path.join(BASE, f"blacklist_backup_{time.strftime('%Y%m%d_%H%M%S')}.json")

    def dump(rows):
        return [
            {
                "domain": r["domain"],
                "reason": r["reason"],
                "added_at": r["added_at"].isoformat() if r["added_at"] else "",
            }
            for r in rows
        ]

    with open(path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "old_db": dump(old_rows),
                "local_json": dump(json_rows),
                "merged": dump(list(merged.values())),
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    return path


def write_new_db(dsn, merged):
    import psycopg2

    conn = psycopg2.connect(dsn, connect_timeout=15)
    inserted = 0
    updated = 0
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS unavailable_domains (
                    domain VARCHAR(255) PRIMARY KEY,
                    reason VARCHAR(255) NOT NULL,
                    added_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
                )
                """
            )
            for row in merged.values():
                added_at = row["added_at"] or datetime.now(timezone.utc)
                cur.execute(
                    """
                    INSERT INTO unavailable_domains (domain, reason, added_at)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (domain) DO UPDATE
                       SET reason = EXCLUDED.reason,
                           added_at = EXCLUDED.added_at
                     WHERE unavailable_domains.added_at < EXCLUDED.added_at
                    """,
                    (row["domain"], (row["reason"] or "")[:255], added_at),
                )
                if cur.rowcount > 0:
                    updated += 1
            cur.execute("SELECT COUNT(*) FROM unavailable_domains")
            total = cur.fetchone()[0]
        conn.commit()
        inserted = total
    finally:
        conn.close()
    return inserted, updated


def main():
    parser = argparse.ArgumentParser(description="合并迁移不可用域名库到 Neon")
    parser.add_argument("--old", default="", help="旧库（Render）External Database URL")
    parser.add_argument("--new", default="", help="目标库连接串，默认取 .env")
    parser.add_argument("--apply", action="store_true", help="真正写入目标库")
    parser.add_argument("--no-json", action="store_true", help="不合并本地 JSON")
    args = parser.parse_args()

    load_env()
    new_dsn = (
        args.new
        or os.environ.get("RECORDS_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or ""
    ).strip()
    if not new_dsn:
        sys.exit("!! 没有目标库连接串：请用 --new 或先在 .env 配置 RECORDS_DATABASE_URL")

    print("旧库（Render）:", mask(args.old) or "（未提供，跳过）")
    print("目标库（Neon）:", mask(new_dsn))
    print()

    old_rows = []
    if args.old:
        old_rows, err = read_old_db(args.old)
        if err:
            print(f"!! 读取旧库失败：{err}")
        else:
            print(f"旧库   : {len(old_rows)} 条")
    else:
        print("旧库   : 跳过")

    json_rows = []
    if not args.no_json:
        json_rows, err = read_json_file()
        if err:
            print(f"!! 读取本地 JSON 失败：{err}")
        else:
            print(f"本地JSON: {len(json_rows)} 条")

    merged, conflicts = merge(old_rows, json_rows)
    print(f"合并后 : {len(merged)} 条（同域名冲突 {conflicts} 条，保留 added_at 较新者）")

    backup = write_backup(old_rows, json_rows, merged)
    print(f"备份   : {backup}")

    if not args.apply:
        print("\n（预演模式，未写入目标库；确认无误后加 --apply）")
        return

    total, upserted = write_new_db(new_dsn, merged)
    print(f"\n写入完成：目标库现有 {total} 条，本次影响 {upserted} 行")


if __name__ == "__main__":
    main()
