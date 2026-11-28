import json
import os
import time

import requests
import yaml

# ============ DMXAPI 余额（平台管理接口） ============
# 文档：https://doc.dmxapi.cn/yuer.html
#   GET https://www.dmxapi.cn/api/user/self
#   Authorization: Bearer <系统访问令牌>    ← 不是调模型用的 sk-... key
#   Dmx-Api-User: <用户ID>
#   人民币余额 = data.quota / 500000
DMX_BASE = "https://www.dmxapi.cn"
DMX_SELF_URL = f"{DMX_BASE}/api/user/self"
DMX_QUOTA_PER_CNY = 500000
DMX_TIMEOUT = 20
DMX_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.yaml")

# 本地凭据文件候选：项目根目录优先，其次包目录（gpt.py 在 src/domain_agent/，上三层是仓库根）
_PROJECT_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)
DMX_CREDENTIAL_FILES = (
    os.path.join(_PROJECT_ROOT, "DMXAPI.txt"),
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "DMXAPI.txt"),
)


def main(args, domain_data):
    api_key = get_api_key()
    risk_data = inspect(api_key, domain_data)
    return risk_data


def get_api_key():
    """调用大模型用的 sk-... key（合规检测）。

    优先级：GPT_API_KEY / OPENAI_API_KEY 环境变量 → config.yaml 的 keys.dmxapi
    → 项目根 DMXAPI.txt 的 MODEL_API_KEY → 兼容旧的 D:\\API CONFIG.txt。
    """
    env_key = (
        os.environ.get("GPT_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
    ).strip()
    if env_key:
        return env_key

    try:
        with open(DMX_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (FileNotFoundError, OSError):
        data = {}
    keys = data.get("keys") if isinstance(data, dict) else None
    if isinstance(keys, dict):
        key = str(keys.get("dmxapi") or "").strip()
        if key:
            return key

    model_key = _read_credential_file()["model_key"]
    if model_key:
        return model_key

    api_key_file = r"D:\API CONFIG.txt"
    try:
        with open(api_key_file, "r", encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        raise RuntimeError(
            "未找到大模型 API Key：请设置环境变量 GPT_API_KEY，"
            "或在项目根目录 DMXAPI.txt 写一行 MODEL_API_KEY = sk-..."
            "（旧位置 D:\\API CONFIG.txt 也兼容）"
        )


# DMXAPI.txt 里能识别的键名（大小写、下划线/空格差异都能容忍）
_SYSTEM_KEY_ALIASES = (
    "system_api_key",
    "dmxapi_system_token",
    "system_token",
    "access_token",
)
_MODEL_KEY_ALIASES = (
    "model_api_key",
    "dmxapi_model_key",
    "dmxapi_key",
    "api_key",
)
_USER_ID_ALIASES = ("user_id", "userid", "dmxapi_user_id")

# 同一个文件只打印一次读取日志，避免每个域名检测都刷屏
_logged_sources = set()

_EMPTY_CREDS = {"system_token": "", "model_key": "", "user_id": ""}


def _classify_positional(value):
    """没有 KEY= 前缀的行：按内容猜类型（nap_ 系统令牌 / sk- 模型 key / 纯数字 用户ID）。"""
    text = str(value).strip()
    if text.startswith("nap_"):
        return "system_token"
    if text.startswith("sk-"):
        return "model_key"
    if text.isdigit():
        return "user_id"
    return ""


def _read_credential_file():
    """从仓库根目录的 DMXAPI.txt 读取凭据，返回 dict。

    键：system_token（查余额用）、model_key（调大模型用）、user_id（可选）。
    兼容写法（大小写与空格不敏感）：
        SYSTEM_API_KEY = nap_...     # 平台管理令牌，查余额/用量
        MODEL_API_KEY  = sk-...      # 调模型的 key，合规检测用
        DMXAPI_USER_ID = 47229       # 可选，实测只校验令牌
    也兼容旧格式：一行系统令牌，或两行（令牌 / 用户ID）。
    """
    for path in DMX_CREDENTIAL_FILES:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                lines = [line.strip() for line in f.read().splitlines()]
        except OSError:
            continue

        found = dict(_EMPTY_CREDS)
        leftovers = []
        for line in lines:
            if not line or line.startswith("#"):
                continue
            key = ""
            value = ""
            if "=" in line:
                key, _, value = line.partition("=")
            elif ":" in line:
                key, _, value = line.partition(":")

            if key:
                key = key.strip().lower().replace(" ", "_")
                value = value.strip().strip('"').strip("'")
                if key in _SYSTEM_KEY_ALIASES:
                    found["system_token"] = found["system_token"] or value
                    continue
                if key in _MODEL_KEY_ALIASES:
                    found["model_key"] = found["model_key"] or value
                    continue
                if key in _USER_ID_ALIASES:
                    found["user_id"] = found["user_id"] or value
                    continue
            leftovers.append(line)

        # 没有键名的行按内容识别（兼容旧的「一行令牌」写法）
        for line in leftovers:
            slot = _classify_positional(line)
            if slot and not found[slot]:
                found[slot] = line.strip().strip('"').strip("'")

        if found["system_token"] or found["model_key"]:
            if path not in _logged_sources:
                _logged_sources.add(path)
                kinds = []
                if found["system_token"]:
                    kinds.append("系统访问令牌（查余额）")
                if found["model_key"]:
                    kinds.append("模型 API Key（合规检测）")
                print(f"[DMXAPI] 从 {path} 读取到" + "、".join(kinds))
            return found
    return dict(_EMPTY_CREDS)


def get_balance_credentials():
    """查询余额/用量用的「系统访问令牌」(nap_...)，与调模型的 sk- key 不同。

    优先级：DMXAPI_SYSTEM_TOKEN 环境变量 → config.yaml 的 keys.dmxapi_system_token
    → 项目根 DMXAPI.txt 的 SYSTEM_API_KEY。用户ID 可选（实测只校验令牌）。
    获取方式：https://www.dmxapi.cn/profile（安全与访问 → 访问令牌）
    """
    token = (os.environ.get("DMXAPI_SYSTEM_TOKEN") or "").strip()
    user_id = (os.environ.get("DMXAPI_USER_ID") or "").strip()
    if token:
        return token, user_id

    try:
        with open(DMX_CONFIG_PATH, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except (FileNotFoundError, OSError):
        data = {}

    keys = data.get("keys") if isinstance(data, dict) else None
    if isinstance(keys, dict):
        token = str(keys.get("dmxapi_system_token") or "").strip()
        user_id = user_id or str(keys.get("dmxapi_user_id") or "").strip()
    if token:
        return token, user_id

    creds = _read_credential_file()
    return creds["system_token"], user_id or creds["user_id"]


def get_balance():
    """查询 DMXAPI 账户余额与用量（平台管理接口 /api/user/self）。

    :return: dict —— {"quota": int, "balance_cny": float, "used_cny": float|None,
                      "request_count": int|None, "username": str, "fetched_at": str}
    :raises RuntimeError: 未配置系统令牌 / 令牌无效 / 接口异常
    """
    token, user_id = get_balance_credentials()
    if not token:
        raise RuntimeError(
            "未配置 DMXAPI 系统访问令牌（可用 DMXAPI_SYSTEM_TOKEN 环境变量、"
            "config.yaml 的 keys.dmxapi_system_token，或项目根目录的 DMXAPI.txt；"
            "到 https://www.dmxapi.cn/profile 获取，不是调模型的 sk-... key）"
        )

    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    # 实测只校验令牌即可；配了用户ID 就一并带上，兼容老接口
    if user_id:
        headers["Dmx-Api-User"] = user_id

    try:
        resp = requests.get(
            DMX_SELF_URL,
            headers=headers,
            timeout=DMX_TIMEOUT,
        )
    except requests.exceptions.Timeout:
        raise RuntimeError(f"DMXAPI 余额查询超时（{DMX_TIMEOUT}s）")
    except requests.exceptions.RequestException as e:
        raise RuntimeError(f"DMXAPI 余额查询失败: {type(e).__name__}")

    if resp.status_code == 401:
        raise RuntimeError("DMXAPI 系统令牌无效或已过期（401）")
    if resp.status_code != 200:
        raise RuntimeError(f"DMXAPI 返回 HTTP {resp.status_code}：{resp.text[:120]}")

    try:
        payload = resp.json()
    except ValueError:
        raise RuntimeError("DMXAPI 返回内容不是有效 JSON")

    if not isinstance(payload, dict) or not payload.get("success"):
        msg = payload.get("message") if isinstance(payload, dict) else ""
        raise RuntimeError(f"DMXAPI 获取用户信息失败：{msg or '未知原因'}")

    data = payload.get("data") or {}
    quota = data.get("quota")
    used = data.get("used_quota")
    request_count = data.get("request_count")

    def to_cny(value):
        try:
            return round(float(value) / DMX_QUOTA_PER_CNY, 4)
        except (TypeError, ValueError):
            return None

    return {
        "quota": quota,
        "balance_cny": to_cny(quota),
        "used_cny": to_cny(used),
        "request_count": request_count if isinstance(request_count, int) else None,
        "user_id": data.get("id"),
        "username": data.get("username") or data.get("display_name") or "",
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def _do_request(url, headers, payload, timeout=60, max_retries=2):
    """执行单次请求，带重试。"""
    last_error = None
    for attempt in range(max_retries + 1):
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=timeout)
            return response
        except requests.exceptions.Timeout as e:
            last_error = e
            if attempt < max_retries:
                wait = 3 * (attempt + 1)
                print(f"[GPT] 超时 ({attempt + 1}/{max_retries + 1})，{wait}s 后重试")
                time.sleep(wait)
            else:
                break
        except requests.exceptions.ConnectionError as e:
            last_error = e
            if attempt < max_retries:
                wait = 2 * (attempt + 1)
                print(f"[GPT] 连接失败 ({attempt + 1}/{max_retries + 1})，{wait}s 后重试")
                time.sleep(wait)
            else:
                break
        except requests.exceptions.RequestException as e:
            # 其他请求异常不重试
            last_error = e
            break
    raise last_error if last_error else RuntimeError("未知请求错误")


def inspect(api_key, domain_data):
    """
    检测域名风险，支持传入域名信息字典
    """
    if isinstance(domain_data, dict):
        domain_name = domain_data.get("domain", "")
        domain_reason = domain_data.get("reason", "未提供命名理由")
    else:
        domain_name = str(domain_data)
        domain_reason = "未提供命名理由"

    url = "https://www.dmxapi.cn/v1/chat/completions"

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }

    prompt = f"""你是一个精通全球知识产权和商标法的专家。请帮我分析以下域名是否存在严重的商标侵权、傍名牌或Typosquatting风险：
待测域名：{domain_name}

请从以下几个维度进行判断：
1. 是否与全球知名品牌（如 Nike, Apple, Google 等）在拼写、谐音或视觉上高度相似？
2. 是否容易对普通消费者造成混淆？
3. 该域名以往是否存在负面评价

请严格按照以下 JSON 格式回复（不要包含多余文本，不要 markdown）：
{{"risk_level":"高/中/低","target_brand":"关联品牌，若无填无","risk_reason":"简短分析","negative_review":"负面评价，无则填无"}}
"""

    payload = {
        "model": "gpt-4o-mini",
        "messages": [
            {"role": "system", "content": "你是一个严谨的知识产权风险评估助手。只输出 JSON，不要其他内容。"},
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.1
    }

    try:
        response = _do_request(url, headers, payload, timeout=60, max_retries=2)

        # 非 200 时平台会返回 {"error": {"message": "用户额度不足, 剩余额度: ¥-18.84"}}；
        # 不先拦截的话，下面取 choices 会是空串，被误报成「AI 返回格式异常」。
        if response.status_code != 200:
            detail = ""
            try:
                err = response.json()
                detail = (
                    ((err.get("error") or {}).get("message"))
                    or err.get("message")
                    or ((err.get("error") or {}).get("code"))
                    or ""
                )
            except ValueError:
                detail = (response.text or "")[:200]
            print(f"[GPT][ERROR] [{domain_name}] HTTP {response.status_code}: {detail}")
            return {
                "reason": domain_reason,
                "risk_level": "未知",
                "risk_reason": f"检测失败 - DMXAPI HTTP {response.status_code}：{detail or '未知错误'}",
                "target_brand": "无",
                "negative_review": "暂无"
            }

        result = response.json()
        content = result.get("choices", [{}])[0].get("message", {}).get("content", "")

        try:
            cleaned_content = content.replace("```json", "").replace("```", "").strip()
            # 有时模型会在 JSON 前后加废话，尝试提取第一个 { 到最后一个 }
            start = cleaned_content.find("{")
            end = cleaned_content.rfind("}") + 1
            if start >= 0 and end > start:
                cleaned_content = cleaned_content[start:end]

            risk_data = json.loads(cleaned_content)
            risk_data["reason"] = domain_reason

            print(f"[GPT] [{domain_name}] 风险={risk_data.get('risk_level')}, 品牌={risk_data.get('target_brand')}")
            return risk_data

        except (json.JSONDecodeError, ValueError):
            print(f"[GPT][WARN] [{domain_name}] JSON 解析失败，原始内容: {content[:200]}")
            return {
                "reason": domain_reason,
                "risk_level": "未知",
                "risk_reason": (
                    f"AI 返回格式异常：{content[:100]}"
                    if (content or "").strip()
                    else "AI 返回空内容（可能被内容策略或额度限制拦截）"
                ),
                "target_brand": "无",
                "negative_review": "暂无"
            }

    except requests.exceptions.RequestException as e:
        print(f"[GPT][ERROR] [{domain_name}] 请求失败（已重试）: {e}")
        return {
            "reason": domain_reason,
            "risk_level": "未知",
            "risk_reason": f"检测失败 - {type(e).__name__}: {str(e)[:80]}",
            "target_brand": "无",
            "negative_review": "暂无"
        }
