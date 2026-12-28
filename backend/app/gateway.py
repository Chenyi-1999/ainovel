"""HTTP and CLI model gateway. Public settings never include credentials."""
import asyncio
import json
import os
import stat
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import claude_cli
from .db import Session, Setting, Usage

DEFAULT_URL = "https://agentrouter.org/v1"
DEFAULT_PROVIDER_URLS = frozenset({
    "https://api.deepseek.com/v1",
    "https://api.openai.com/v1",
    "https://ark.cn-beijing.volces.com/api/v3",
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
})
ROLE_FIELDS = ("outline_model", "writing_model", "review_model", "memory_model")
TUNING_DEFAULTS = {"temperature": 0.8, "output_token_cap": 0, "input_price_per_million": 0, "output_price_per_million": 0}
CONFIG_ERROR = "服务器的模型 API 配置不可读或已经失效，请检查专用配置文件"


@dataclass(frozen=True)
class Credential:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    source: str
    revision: str = ""


def provider_path():
    value = os.getenv("LLM_PROVIDER_FILE", "").strip()
    return Path(value) if value else None


def valid_visible_ascii(value, maximum):
    return isinstance(value, str) and 1 <= len(value) <= maximum and all("!" <= c <= "~" for c in value)


def parsed_endpoint(url):
    if not valid_visible_ascii(url, 500) or "\\" in url or "?" in url or "#" in url:
        raise ValueError("接口地址格式不正确")
    try:
        parsed = urlsplit(url)
        parsed.port
    except ValueError:
        raise ValueError("接口地址格式不正确") from None
    if parsed.scheme not in ("http", "https") or not parsed.hostname or "@" in parsed.netloc:
        raise ValueError("接口地址格式不正确")
    return parsed


def https_provider_url(url):
    parsed = parsed_endpoint(url)
    if (parsed.scheme != "https" or "%" in url or "//" in parsed.path or
            {".", ".."} & set(parsed.path.split("/"))):
        raise ValueError("网页配置只接受允许名单中的 HTTPS 接口地址")
    return url.rstrip("/")


def allowed_provider_urls():
    urls = set(DEFAULT_PROVIDER_URLS)
    for value in os.getenv("LLM_PROVIDER_ALLOWED_URLS", "").split(","):
        if value.strip():
            try:
                urls.add(https_provider_url(value.strip()))
            except ValueError:
                # An invalid deployment entry never expands the allowlist.
                continue
    return urls


def web_credential(data, revision):
    url = https_provider_url(data.get("base_url"))
    if url not in allowed_provider_urls():
        raise ValueError("接口地址不在服务器允许名单中")
    model = data.get("model")
    if not valid_visible_ascii(model, 160):
        raise ValueError("模型名称须为 1–160 个有效的 ASCII 字符")
    key = data.get("api_key")
    if not valid_visible_ascii(key, 4096):
        raise ValueError("API 密钥为空、过长或含有空白及无效字符")
    if includes_secret(model, key) or includes_secret(url, key):
        raise ValueError("请只在 API 密钥字段中填写密钥")
    return Credential(url, model, key, "file", revision)


def credential():
    path = provider_path()
    if path is not None and transport() == "http":
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
            with os.fdopen(os.open(path, flags), "rb") as stream:
                mode = os.fstat(stream.fileno()).st_mode
                if not stat.S_ISREG(mode) or (os.name == "posix" and mode & 0o077):
                    raise ValueError()
                raw = stream.read(16_385)
                if len(raw) > 16_384:
                    raise ValueError()
                data = json.loads(raw)
            if not isinstance(data, dict) or set(data) != {"revision", "base_url", "model", "api_key"}:
                raise ValueError()
            revision = data["revision"]
            if not isinstance(revision, str) or len(revision) != 32 or any(c not in "0123456789abcdef" for c in revision):
                raise ValueError()
            return web_credential(data, revision)
        except FileNotFoundError:
            pass
        except (OSError, ValueError, RecursionError):
            raise ValueError(CONFIG_ERROR) from None
    return environment_credential()


def environment_credential():
    key = os.getenv("LLM_API_KEY", "")
    url = os.getenv("LLM_BASE_URL", DEFAULT_URL).rstrip("/")
    model = os.getenv("LLM_MODEL", "deepseek-v4-flash")
    if includes_secret(model, key) or includes_secret(url, key):
        raise ValueError(CONFIG_ERROR)
    return Credential(url, model, key, "environment" if key else "none")


def save_credential(selected):
    path = provider_path()
    if path is None:
        raise ValueError("网页 API 配置未启用")
    # Keep the temporary file in the same private directory so os.replace
    # changes the model, endpoint and key together for API and worker readers.
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".provider-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({"base_url": selected.base_url, "model": selected.model,
                       "api_key": selected.api_key, "revision": selected.revision}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def stored_overrides(value, selected):
    if selected.source == "file":
        if value.get("provider_revision") != selected.revision:
            return {}
        fields = (*ROLE_FIELDS, *TUNING_DEFAULTS)
    else:
        if value.get("provider_revision"):
            return {}
        fields = ("base_url", *ROLE_FIELDS, *TUNING_DEFAULTS)
    return {key: value[key] for key in fields if key in value and not contains_key(value[key], selected)}


def includes_secret(value, key):
    # A deliberately short mock key can share characters with ordinary text.
    return isinstance(value, str) and bool(key) and (key == value or (len(key) >= 8 and key in value))


def contains_key(value, selected):
    return includes_secret(value, selected.api_key)


def updated_settings(previous, changes):
    selected = credential()
    if any(contains_key(value, selected) for value in changes.values()):
        raise ValueError("请只在 API 密钥字段中填写密钥")
    value = {**stored_overrides(previous, selected), **stored_overrides(
        {**changes, "provider_revision": selected.revision}, selected)}
    if selected.source == "file":
        value["provider_revision"] = selected.revision
    return value


def settings(selected=None):
    selected = selected if selected is not None else credential()
    config = {"base_url": selected.base_url,
              **{key: selected.model for key in ROLE_FIELDS}, **TUNING_DEFAULTS}
    with Session() as db:
        row = db.get(Setting, 1)
        if row:
            config.update(stored_overrides(row.value, selected))
    config["transport"] = transport()
    return config


def has_api_key():
    try:
        return bool(credential().api_key)
    except ValueError:
        return False


def transport():
    value = os.getenv("LLM_TRANSPORT", "http")
    if value not in ("http", "claude_cli"):
        raise ValueError("模型调用通道配置不支持")
    return value


def origin(url):
    parsed = parsed_endpoint(url)
    return (parsed.scheme, parsed.hostname, parsed.port)


def validate_base_url(url, selected=None):
    selected = selected if selected is not None else credential()
    parsed_endpoint(url)
    url = url.rstrip("/")
    if selected.source == "file" and url != selected.base_url:
        raise ValueError("更换 API 接口时须在连接设置中输入新的 API 密钥")
    if selected.source != "file" and origin(url) != origin(selected.base_url):
        raise ValueError("接口域名须与服务器配置一致，以保护 API 密钥；请在服务器环境变量中修改供应商")
    return url


def headers(config, selected=None):
    selected = selected if selected is not None else credential()
    validate_base_url(config["base_url"], selected)
    if not selected.api_key:
        raise ValueError("尚未配置模型 API 密钥，请先在模型设置中配置连接或由管理员配置服务端环境")
    return {"Authorization": f"Bearer {selected.api_key}", "Content-Type": "application/json"}


MAX_HTTP_RESPONSE = 2 * 1024 * 1024


async def _bounded_request(method, url, *, timeout, headers, follow_redirects, trust_env, **options):
    # Limit the total time as well as individual reads. Slow trickles must not
    # outlive a worker's ownership lease. Stream raw bytes to bound allocations.
    limits = timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(timeout)
    deadline = min((limits.read or 180) + (limits.connect or 15), 240)
    try:
        async with asyncio.timeout(deadline):
            async with httpx.AsyncClient(timeout=limits, follow_redirects=follow_redirects, trust_env=trust_env) as client:
                async with client.stream(method, url, headers={**headers, "Accept-Encoding": "identity"},
                                         **options) as response:
                    if response.headers.get("content-encoding", "identity").lower() not in ("", "identity"):
                        raise httpx.DecodingError("Unexpected encoding")
                    data = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(data) + len(chunk) > MAX_HTTP_RESPONSE:
                            raise httpx.DecodingError("Response too large")
                        data.extend(chunk)
                    return httpx.Response(response.status_code, request=response.request, content=bytes(data))
    except TimeoutError:
        raise httpx.ReadTimeout("Model deadline exceeded") from None


def bounded_get(url, **kwargs):
    return asyncio.run(_bounded_request("GET", url, **kwargs))


def bounded_post(url, **kwargs):
    return asyncio.run(_bounded_request("POST", url, **kwargs))


def discover_models(selected=None):
    # Preview never inherits overrides for a saved supplier or writes the credential.
    if selected is None:
        selected = credential()
        config = settings(selected)
    else:
        config = {"base_url": selected.base_url, "transport": "http"}
    if config["transport"] == "claude_cli":
        configured = [config[role] for role in ROLE_FIELDS]
        declared = os.getenv("CLAUDE_AVAILABLE_MODELS", "").split(",")
        return sorted({value.strip()[:160] for value in configured + declared if value.strip()})
    try:
        response = bounded_get(config["base_url"] + "/models", headers=headers(config, selected), timeout=25,
                             follow_redirects=False, trust_env=selected.source != "file")
        response.raise_for_status()
        data = response.json()
        return sorted({row["id"] for row in data.get("data", [])
                       if isinstance(row, dict) and valid_visible_ascii(row.get("id"), 160)
                       and not contains_key(row["id"], selected)
                       and row.get("status") not in ("Shutdown", "Retiring")
                       and (urlsplit(config["base_url"]).hostname != "ark.cn-beijing.volces.com"
                            or "TextGeneration" in (row.get("task_type") or []))})
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, AttributeError, TypeError, RecursionError):
        raise ValueError("无法读取模型列表，请检查服务器的接口地址和密钥配置") from None


def completion_request(config, selected, model, prompt, system, max_tokens, timeout):
    body = {"model": model, "messages": [{"role": "system", "content": system},
                                         {"role": "user", "content": prompt}], "max_tokens": max_tokens}
    hostname = urlsplit(config["base_url"]).hostname
    if hostname in ("api.openai.com", "ark.cn-beijing.volces.com"):
        body["max_completion_tokens"] = body.pop("max_tokens")
        if hostname == "ark.cn-beijing.volces.com" and model.startswith("doubao-seed-"):
            body["thinking"] = {"type": "disabled"}
    if not model.startswith(("gpt-5", "o1", "o3", "o4")):
        body["temperature"] = config["temperature"]

    # Keep all provider diagnostics private. Only controlled errors cross this boundary.
    try:
        response = bounded_post(config["base_url"] + "/chat/completions", headers=headers(config, selected),
                              json=body, timeout=timeout, follow_redirects=False, trust_env=selected.source != "file")
        if response.status_code in (402, 429):
            try:
                code = response.json().get("error", {}).get("code")
            except (ValueError, AttributeError, RecursionError):
                code = None
            if response.status_code == 402 or code in ("insufficient_quota", "billing_hard_limit_reached"):
                raise ValueError("模型账户余额或可用额度不足，请核对供应商账单后继续")
            raise ValueError("模型接口限流，请稍后重试")
        if response.status_code in (400, 413, 422):
            raise ValueError("模型拒绝请求参数，请核对文本模型名称、上下文容量和模型设置中的单次输出上限")
        if response.status_code in (401, 403):
            raise ValueError("模型接口认证失败，请检查密钥或模型权限")
        if response.status_code == 404:
            try:
                error_code = response.json().get("error", {}).get("code")
            except (ValueError, AttributeError, RecursionError):
                error_code = None
            if error_code == "ModelNotOpen":
                raise ValueError("模型尚未开通，请在火山方舟控制台开通模型，或填写已开通的 Model ID / Endpoint ID")
            raise ValueError("接口地址或模型不存在，请核对配置")
        response.raise_for_status()
        try:
            data = response.json()
            choice = data["choices"][0]
            content = choice["message"].get("content")
            usage = data.get("usage")
            return content, usage if isinstance(usage, dict) else {}, choice.get("finish_reason")
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
            raise ValueError("模型接口返回异常，已保留原文；请检查模型配置后重试") from None
    except httpx.TimeoutException:
        raise ValueError("模型接口响应超时，已保留原文；请重试") from None
    except httpx.ConnectError:
        raise ValueError("服务器无法连接模型网关，已保留原文；请检查服务器网络和接口地址") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise ValueError("模型接口返回异常，已保留原文；请检查模型配置后重试") from None


def verify_completion(content, finish_reason, selected):
    if finish_reason in ("length", "max_tokens"):
        raise ValueError("模型输出达到长度上限，未保存截断内容。请核对单次输出上限或缩短篇幅后重试")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("模型没有返回可用正文，请重试")
    if contains_key(content, selected):
        raise ValueError("模型返回了不安全的内容，已丢弃本次响应")
    return content.strip()


def probe(config, selected):
    result, _, reason = completion_request(config, selected, config["writing_model"], "只回复 OK。",
                                           "你正在回应一次连通性测试。", 128, httpx.Timeout(20, connect=8))
    verify_completion(result, reason, selected)


_step_provider = ContextVar("step_provider", default=None)
_reserved_usage = ContextVar("reserved_usage", default=None)


def bind_usage(job_id, usage_id):
    """Associate only this worker step with the exact pre-reserved request."""
    if _step_provider.get() is not None:
        _reserved_usage.set((job_id, usage_id))


@contextmanager
def fixed_provider():
    """Read before the worker's ownership check. Never persist or log this value."""
    selected = credential()
    marker = _step_provider.set((selected, settings(selected)))
    usage_marker = _reserved_usage.set(None)
    try:
        yield
    finally:
        _reserved_usage.reset(usage_marker)
        _step_provider.reset(marker)


def complete(novel_id, job_id, purpose, prompt, system, max_tokens=6500):
    if len(prompt) + len(system) > 48000:
        raise ValueError("本章与上下文超过单次处理上限，请将过长章节拆分后重试")
    fixed = _step_provider.get()
    if fixed is None:
        selected = credential()
        config = settings(selected)
    else:
        selected, config = fixed
    role = {"outline": "outline", "write": "writing", "rewrite": "writing", "audit": "review", "confirm": "memory"}[purpose]
    model = config[role + "_model"]
    if config["transport"] == "claude_cli":
        return complete_cli(novel_id, job_id, purpose, prompt, system, max_tokens, config, model, selected)
    # A compatible endpoint can reject even a short request if its requested
    # budget exceeds the model's allowed maximum. The probe uses only 128.
    max_tokens = min(max_tokens, config.get("output_token_cap") or max_tokens)
    content, usage, reason = completion_request(config, selected, model, prompt, system, max_tokens,
                                                 httpx.Timeout(180, connect=15))
    record_usage(novel_id, job_id, purpose, model, config,
                 usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))
    completion_metadata(purpose, max_tokens, reason, usage.get("completion_tokens"))
    return verify_completion(content, reason, selected)


def complete_cli(novel_id, job_id, purpose, prompt, system, max_tokens, config, model, selected):
    headers(config, selected)
    data, code = claude_cli.invoke(config["base_url"], selected.api_key, model, prompt, system, max_tokens)
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    # Anthropic separates cached input from uncached input; all are input tokens.
    input_tokens = sum(token_count(usage.get(name)) for name in
                       ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    record_usage(novel_id, job_id, purpose, model, config, input_tokens, usage.get("output_tokens", 0))
    completion_metadata(purpose, max_tokens, data.get("stop_reason"), usage.get("output_tokens"))
    if (code != 0 or data.get("is_error") is not False or data.get("subtype") != "success"):
        raise claude_cli.failure(data.get("result", ""))
    if data.get("stop_reason") == "max_tokens" or token_count(usage.get("output_tokens")) >= max_tokens:
        raise ValueError("模型输出达到长度上限，未保存截断内容；请缩短目标篇幅后重试")
    return verify_completion(data.get("result"), data.get("stop_reason"), selected)


def record_usage(novel_id, job_id, purpose, model, config, input_tokens, output_tokens):
    # Malformed provider counters must never leak response data in errors.
    input_tokens, output_tokens = token_count(input_tokens), token_count(output_tokens)
    reserved = _reserved_usage.get()
    usage_id = reserved[1] if reserved and reserved[0] == job_id else None
    with Session() as db:
        db.add(Usage(id=usage_id, novel_id=novel_id, job_id=job_id, model=model, purpose=purpose,
                     input_tokens=input_tokens, output_tokens=output_tokens,
                     estimated_cost=(input_tokens * config["input_price_per_million"] +
                                     output_tokens * config["output_price_per_million"]) / 1_000_000))
        db.commit()


def parse_json(value):
    value = value.strip()
    if value.startswith("```"):
        value = value.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        result = json.loads(value)
    except (ValueError, RecursionError):
        raise ValueError("模型返回的结构化内容格式不正确，请重试") from None
    if not isinstance(result, dict):
        raise ValueError("模型返回的结构化内容必须是对象，请重试")
    return result


def token_count(value):
    # Values outside a PostgreSQL integer cannot be recorded as valid usage.
    if type(value) is not int and not (isinstance(value, str) and value.isascii() and value.isdecimal()):
        return 0
    try:
        count = int(value)
    except (ValueError, TypeError, OverflowError):
        return 0
    return count if 0 <= count <= 2_147_483_647 else 0


def completion_metadata(purpose, max_tokens, finish_reason, output_tokens):
    # Never log provider strings, model bodies, prompts, URLs or credentials.
    allowed_reasons = ("stop", "length", "end_turn", "max_tokens", "tool_calls", "content_filter")
    print("LLM completion metadata: " + json.dumps({
        "purpose": purpose, "max_tokens": token_count(max_tokens),
        "finish_reason": finish_reason if finish_reason in allowed_reasons else "unknown",
        "output_tokens": token_count(output_tokens)}), flush=True)
