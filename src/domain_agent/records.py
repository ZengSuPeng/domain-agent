# -*- coding: utf-8 -*-
"""「我的记录」持久化：Neon / PostgreSQL。

一条记录 = 一次搜索会话（包括多轮补全），保存：
  - 主题、风格描述
  - 最终域名快照（含可注册性、合规风险、历史痕迹结果）
  - 汇总计数、状态（completed / interrupted / failed）、错误信息

数据按飞书 ``open_id`` 隔离：所有读写都必须带 ``user_open_id`` 条件，
前端只拿得到自己的记录。

存储说明：
  - Render 免费实例的本地磁盘是临时的，不能把 JSON 文件当数据库；
  - Render 免费 PostgreSQL 30 天后过期，也不适合长期存；
  - 推荐 Neon 免费 Postgres（1GB，自动挂起/恢复），把连接串配到
    ``DATABASE_URL`` 即可（同时会被不可用域名库复用）。
"""

from __future__ import annotations

import json
import os
import re
import uuid

import psycopg2
from psycopg2.extras import Json

# ============ 常量 ============

MAX_THEME = 200
MAX_DESCRIPTION = 4000
MAX_ERROR_MESSAGE = 2000
MAX_DOMAINS = 100
MAX_PAYLOAD_BYTES = 1_000_000
MAX_CLIENT_ID = 100
MAX_ROUNDS = 20

STATUSES = {"completed", "interrupted", "failed"}

TABLE_SQL = """
CREATE TABLE IF NOT EXISTS search_records (
    id UUID PRIMARY KEY,
    user_open_id TEXT NOT NULL,
    user_name TEXT,
    tenant_key TEXT,
    theme TEXT NOT NULL,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'completed',
    error_message TEXT,
    domains JSONB NOT NULL DEFAULT '[]'::jsonb,
    summary JSONB NOT NULL DEFAULT '{}'::jsonb,
    rounds INTEGER NOT NULL DEFAULT 1,
    client_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_open_id, client_id)
)
"""

INDEX_SQL = """
CREATE INDEX IF NOT EXISTS idx_search_records_user_time
ON search_records (user_open_id, created_at DESC)
"""


class RecordsUnavailable(RuntimeError):
    """数据库未配置或连接失败，接口应返回 503。"""


class RecordValidationError(ValueError):
    """前端传参不合法，接口应返回 400。"""


class RecordNotFound(LookupError):
    """记录不存在或不属于当前用户，接口应返回 404。"""


# 错误信息里如果带出了连接串，把密码打码，避免写进 Render 日志
_CREDENTIAL_RE = re.compile(r"://([^:/@\s]+):([^@/\s]+)@")


def _safe_error(value) -> str:
    text = _CREDENTIAL_RE.sub(r"://\1:***@", str(value))
    return text.strip()[:200]


# ============ 连接 ============


def database_url() -> str:
    """记录库连接串。

    优先 ``RECORDS_DATABASE_URL``，方便先把「我的记录」切到 Neon 而不动现有的
    ``DATABASE_URL``（不可用域名库还在用旧库时不会被连带切走）；没配时回退到
    ``DATABASE_URL``，两者共用同一个库也完全没问题。
    """
    return (
        (os.environ.get("RECORDS_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").strip()
    )


def is_configured() -> bool:
    return bool(database_url())


def _connect():
    dsn = database_url()
    if not dsn:
        raise RecordsUnavailable("未配置 DATABASE_URL（Neon/PostgreSQL），「我的记录」暂不可用")
    try:
        # Neon 的免费实例会自动挂起，connect_timeout 防止请求一直挂着
        return psycopg2.connect(dsn, connect_timeout=10)
    except psycopg2.Error as exc:
        raise RecordsUnavailable(f"数据库连接失败：{_safe_error(exc)}") from exc


def _run(fn):
    """执行一次数据库操作；Neon 休眠后首个连接可能失败，自动重试一次。"""
    last_error = None
    for _ in range(2):
        try:
            conn = _connect()
        except RecordsUnavailable as exc:
            last_error = exc
            continue
        try:
            result = fn(conn)
            conn.commit()
            return result
        except psycopg2.OperationalError as exc:
            # 连接断开（Neon 挂起/网络抖动）：回滚后换新连接重试一次
            last_error = exc
            try:
                conn.rollback()
            except Exception:
                pass
            continue
        except psycopg2.Error as exc:
            try:
                conn.rollback()
            except Exception:
                pass
            raise RecordsUnavailable(f"数据库操作失败：{_safe_error(exc)}") from exc
        except Exception:
            # 业务异常（记录不存在、参数问题）原样抛出，只保证回滚
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                conn.close()
            except Exception:
                pass
    raise RecordsUnavailable(
        f"数据库连接失败：{_safe_error(last_error) if last_error else '未知错误'}"
    )


def init_db():
    """启动时建表/建索引（失败只打印日志，不阻塞服务启动）。"""
    if not is_configured():
        print("[records] 未配置 DATABASE_URL，「我的记录」功能不可用（本地开发可忽略）")
        return

    def work(conn):
        with conn.cursor() as cur:
            cur.execute(TABLE_SQL)
            cur.execute(INDEX_SQL)

    try:
        _run(work)
        print("[records] 表 search_records 已就绪")
    except RecordsUnavailable as exc:
        print(f"[records] 初始化失败：{exc}")


# ============ 数据清洗 ============


def _text(value, limit: int) -> str:
    if value is None:
        return ""
    return str(value)[:limit]


def _bool_or_none(value):
    return value if isinstance(value, bool) else None


def _int_or_none(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _sanitize_sources(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    fields = {
        "source": 40,
        "label": 80,
        "status": 20,
        "message": 500,
        "detail": 1000,
        "url": 500,
        "earliest": 40,
        "latest": 40,
    }
    result = {}
    for key, source in list(raw.items())[:10]:
        if not isinstance(source, dict):
            continue
        entry = {}
        for field, limit in fields.items():
            if field in source:
                entry[field] = _text(source[field], limit)
        if "hit" in source:
            entry["hit"] = _bool_or_none(source.get("hit"))
        if "count" in source:
            entry["count"] = _int_or_none(source.get("count"))
        result[_text(key, 40)] = entry
    return result


def _sanitize_domains(raw) -> list[dict]:
    if not isinstance(raw, list):
        raise RecordValidationError("domains 必须是数组")
    if len(raw) > MAX_DOMAINS:
        raise RecordValidationError(f"domains 最多 {MAX_DOMAINS} 个")

    domains = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        domain = _text(item.get("domain"), 253).strip()
        if not domain:
            continue
        domains.append(
            {
                "domain": domain,
                "reason": _text(item.get("reason"), 1000),
                "registrable": _bool_or_none(item.get("registrable")),
                "checkReason": _text(item.get("checkReason"), 500),
                "pricing": item.get("pricing") if isinstance(item.get("pricing"), (dict, list)) else None,
                "risk_level": _text(item.get("risk_level"), 20),
                "target_brand": _text(item.get("target_brand"), 200),
                "risk_reason": _text(item.get("risk_reason"), 5000),
                "negative_review": _text(item.get("negative_review"), 3000),
                "ever_used": _bool_or_none(item.get("ever_used")),
                "history_status": _text(item.get("history_status"), 20),
                "source_count": _int_or_none(item.get("source_count")),
                "ok_count": _int_or_none(item.get("ok_count")),
                "sources": _sanitize_sources(item.get("sources")),
            }
        )
    return domains


def _summarize(domains: list[dict]) -> dict:
    return {
        "total": len(domains),
        "registrable": sum(1 for d in domains if d.get("registrable") is True),
        "registered": sum(1 for d in domains if d.get("registrable") is False),
        "high_risk": sum(1 for d in domains if d.get("risk_level") == "高"),
        "medium_risk": sum(1 for d in domains if d.get("risk_level") == "中"),
        "ever_used": sum(1 for d in domains if d.get("ever_used") is True),
    }


def _iso(value) -> str:
    return value.isoformat() if value else ""


# ============ 对外接口 ============


def save_record(user: dict, payload: dict) -> dict:
    """保存一条搜索记录；同一用户 + client_id 幂等，不会重复插入。"""
    open_id = _text(user.get("sub") or user.get("open_id"), 200).strip()
    if not open_id:
        raise RecordValidationError("无法识别当前登录用户")

    theme = _text(payload.get("theme"), MAX_THEME).strip()
    if not theme:
        raise RecordValidationError("theme 不能为空")
    description = _text(payload.get("description"), MAX_DESCRIPTION).strip()

    status = _text(payload.get("status"), 20).strip() or "completed"
    if status not in STATUSES:
        raise RecordValidationError(f"status 只能是 {', '.join(sorted(STATUSES))}")
    error_message = _text(payload.get("error_message"), MAX_ERROR_MESSAGE).strip()

    try:
        rounds = int(payload.get("rounds") or 1)
    except (TypeError, ValueError):
        rounds = 1
    rounds = max(1, min(rounds, MAX_ROUNDS))

    domains = _sanitize_domains(payload.get("domains") or [])
    # 兜底：把 datetime 等非 JSON 类型转成字符串，避免保存时 500
    domains = json.loads(json.dumps(domains, ensure_ascii=False, default=str))
    summary = _summarize(domains)
    if len(json.dumps(domains, ensure_ascii=False).encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise RecordValidationError("记录内容过大")

    client_id = _text(payload.get("client_id"), MAX_CLIENT_ID).strip() or None
    record_id = str(uuid.uuid4())
    user_name = _text(user.get("name"), 100)
    tenant_key = _text(user.get("tenant"), 100)

    def work(conn):
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO search_records
                    (id, user_open_id, user_name, tenant_key, theme, description,
                     status, error_message, domains, summary, rounds, client_id)
                VALUES (%s::uuid, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_open_id, client_id) DO NOTHING
                RETURNING id, created_at
                """,
                (
                    record_id,
                    open_id,
                    user_name,
                    tenant_key,
                    theme,
                    description,
                    status,
                    error_message,
                    Json(domains),
                    Json(summary),
                    rounds,
                    client_id,
                ),
            )
            row = cur.fetchone()
            duplicate = False
            if row is None:
                # client_id 已存在：返回已有记录，保证重复保存是幂等的
                if client_id is None:
                    raise RecordsUnavailable("保存记录失败：数据库未返回记录")
                cur.execute(
                    """
                    SELECT id, created_at FROM search_records
                    WHERE user_open_id = %s AND client_id = %s
                    """,
                    (open_id, client_id),
                )
                row = cur.fetchone()
                duplicate = True
        if row is None:
            raise RecordsUnavailable("保存记录失败：数据库未返回记录")
        return {
            "id": str(row[0]),
            "created_at": _iso(row[1]),
            "duplicate": duplicate,
        }

    return _run(work)


def list_records(open_id: str, limit: int = 20, offset: int = 0) -> dict:
    open_id = _text(open_id, 200).strip()
    if not open_id:
        raise RecordValidationError("无法识别当前登录用户")

    def work(conn):
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM search_records WHERE user_open_id = %s",
                (open_id,),
            )
            total = cur.fetchone()[0]
            cur.execute(
                """
                SELECT id, theme, description, status, error_message,
                       summary, rounds, created_at
                FROM search_records
                WHERE user_open_id = %s
                ORDER BY created_at DESC, id DESC
                LIMIT %s OFFSET %s
                """,
                (open_id, limit, offset),
            )
            rows = cur.fetchall()
        return {
            "items": [
                {
                    "id": str(row[0]),
                    "theme": row[1],
                    "description": row[2] or "",
                    "status": row[3],
                    "error_message": row[4] or "",
                    "summary": row[5] or {},
                    "rounds": row[6],
                    "created_at": _iso(row[7]),
                }
                for row in rows
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
        }

    return _run(work)


def _parse_id(record_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(record_id))
    except (ValueError, TypeError, AttributeError):
        raise RecordNotFound("记录不存在")


def get_record(open_id: str, record_id: str) -> dict:
    open_id = _text(open_id, 200).strip()
    record_uuid = _parse_id(record_id)

    def work(conn):
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, theme, description, status, error_message,
                       domains, summary, rounds, created_at
                FROM search_records
                WHERE id = %s::uuid AND user_open_id = %s
                """,
                (str(record_uuid), open_id),
            )
            row = cur.fetchone()
        if row is None:
            raise RecordNotFound("记录不存在")
        return {
            "id": str(row[0]),
            "theme": row[1],
            "description": row[2] or "",
            "status": row[3],
            "error_message": row[4] or "",
            "domains": row[5] or [],
            "summary": row[6] or {},
            "rounds": row[7],
            "created_at": _iso(row[8]),
        }

    return _run(work)


def delete_record(open_id: str, record_id: str) -> bool:
    open_id = _text(open_id, 200).strip()
    record_uuid = _parse_id(record_id)

    def work(conn):
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM search_records WHERE id = %s::uuid AND user_open_id = %s",
                (str(record_uuid), open_id),
            )
            return cur.rowcount > 0

    return _run(work)
