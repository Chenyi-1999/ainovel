"""Manage credentials through the single-user workspace's trusted entry point."""
import json
import os
import secrets
from threading import Lock
from time import monotonic

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import select, text

from . import gateway
from .auth import require_auth
from .db import Job
from .dependencies import database

router = APIRouter(prefix="/api/provider", dependencies=[Depends(require_auth)])
MAX_PROVIDER_BODY = 16_384
_probe_lock = Lock()
_next_probe = 0.0


def secure_entry(request):
    if os.getenv("LLM_PROVIDER_TRUST_PROXY", "").lower() == "true":
        # The trusted proxy must always discard the caller's version of this
        # header and supply its own. The API should not be reachable directly.
        return request.headers.getlist("x-ainovel-client-secure") == ["1"]
    # Uvicorn can derive the ASGI scheme from X-Forwarded-Proto in proxy mode.
    return request.url.scheme == "https" and "x-forwarded-proto" not in request.headers


def require_secure_entry(request):
    if not secure_entry(request):
        raise HTTPException(403, "请通过 HTTPS 或受信任的本地隧道配置和测试 API")


def lock_configuration(db):
    """Serialize credential/settings writes and all routes that queue a job."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(18110, 2)"))
    else:
        # Acquire the SQLite write reservation before any reads of settings or
        # jobs. The transaction is released by the caller's commit/rollback.
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")


def assert_no_active_jobs(db):
    if db.scalar(select(Job.id).where(Job.status.in_(("pending", "running"))).limit(1)):
        raise HTTPException(409, "还有任务在排队或运行，请先暂停或等待完成，再修改模型配置")


def public_data(request, credential):
    config = gateway.settings(credential)
    return {
        "enabled": gateway.provider_path() is not None and gateway.transport() == "http",
        "secure": secure_entry(request),
        "configured": bool(credential.api_key),
        "source": credential.source,
        "base_url": config["base_url"],
        "allowed_urls": sorted(gateway.allowed_provider_urls()),
        "model": config["writing_model"],
    }


@router.get("")
def provider_status(request: Request):
    try:
        return public_data(request, gateway.credential())
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from None


async def parse_credential(request: Request, *, preview=False):
    require_secure_entry(request)
    if gateway.provider_path() is None or gateway.transport() != "http":
        raise HTTPException(403, "此实例未启用网页 API 配置，请使用服务端环境配置")
    # Validation receives a raw, size-limited body because a default 422 error
    # could include the submitted secret in its "input" field.
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_PROVIDER_BODY:
            raise HTTPException(413, "API 配置请求过大")
        body.extend(chunk)
    try:
        data = json.loads(body)
        fields = {"base_url", "api_key"} if preview else {"base_url", "model", "api_key"}
        if not isinstance(data, dict) or set(data) != fields:
            raise ValueError()
        if preview:
            data["model"] = "catalog-preview"
    except (ValueError, RecursionError):
        raise HTTPException(422, "请输入完整的接口地址、模型和 API 密钥") from None
    try:
        return gateway.web_credential(data, secrets.token_hex(16))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


async def validated_input(request: Request):
    return await parse_credential(request)


async def preview_input(request: Request):
    return await parse_credential(request, preview=True)


def check_destination(selected, previous):
    for reserved in (previous, gateway.environment_credential()):
        if (reserved.api_key and reserved.base_url != selected.base_url
                and secrets.compare_digest(reserved.api_key.encode(), selected.api_key.encode())):
            raise HTTPException(422, "更换接口地址时，请填写新接口签发的 API 密钥")


@router.post("/models")
def preview_models(selected=Depends(preview_input)):
    try:
        check_destination(selected, gateway.credential())
        return {"models": gateway.discover_models(selected)}
    except ValueError:
        raise HTTPException(502, "无法读取目录，请核对密钥，或手动输入模型名称") from None


@router.put("")
def configure_provider(request: Request, selected=Depends(validated_input), db=Depends(database)):
    lock_configuration(db)
    assert_no_active_jobs(db)
    try:
        previous = gateway.credential()
        if gateway.contains_key(selected.model, previous) or gateway.contains_key(selected.base_url, previous):
            raise HTTPException(422, "请只在 API 密钥字段中填写密钥")
        if previous.source == selected.source and previous.base_url == selected.base_url and previous.model == selected.model:
            if secrets.compare_digest(previous.api_key.encode(), selected.api_key.encode()):
                db.commit()
                return public_data(request, previous)
        check_destination(selected, previous)
        gateway.save_credential(selected)
    except (OSError, ValueError):
        raise HTTPException(503, "无法更新 API 配置，请检查专用配置目录及权限") from None
    db.commit()
    return public_data(request, selected)


@router.post("/test")
def test_provider_connection(request: Request):
    require_secure_entry(request)
    if gateway.transport() != "http":
        raise HTTPException(422, "此测试仅支持普通模型 API 通道")
    try:
        selected = gateway.credential()
        config = gateway.settings(selected)
        if not selected.api_key:
            raise HTTPException(422, "请先填写并保存 API 密钥和模型，再测试连接")
    except ValueError as exc:
        raise HTTPException(503, str(exc)) from None

    global _next_probe
    with _probe_lock:
        current = monotonic()
        if current < _next_probe:
            raise HTTPException(429, "请间隔至少 5 秒再测试连接")
        _next_probe = current + 5
    model = config["writing_model"]
    try:
        gateway.probe(config, selected)
    except ValueError as exc:
        return {"ok": False, "model": model, "message": str(exc)}
    return {"ok": True, "model": model, "message": "正文模型已通过短文本生成测试"}
