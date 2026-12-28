"""Short-lived single-use browser sign-in for a host administrator over SSH.

Only the administrative CLI can issue a ticket. Nothing in the HTTP API can
mint one. Redis stores a digest and a TTL, never an access password.
"""
import hashlib
import os
import re
import secrets
import sys

import redis
from fastapi import APIRouter, HTTPException, Request, Response

from .auth import COOKIE, issue_session
from .provider import secure_entry

router = APIRouter(prefix="/api")
TTL = 60


def active():
    return (os.environ.get("AINOVEL_SSH_LOGIN") == "1"
            and os.environ.get("LLM_PROVIDER_TRUST_PROXY") == "true")


def connection():
    return redis.Redis.from_url(os.environ["REDIS_URL"], socket_connect_timeout=2, socket_timeout=3)


def key(ticket):
    return "ainovel:launch:" + hashlib.sha256(ticket.encode("ascii")).hexdigest()


def mint():
    if not active():
        raise RuntimeError("SSH sign-in is not enabled")
    ticket = secrets.token_urlsafe(32)
    if not connection().set(key(ticket), "1", ex=TTL, nx=True):
        raise RuntimeError("Could not allocate a launch ticket")
    return ticket


@router.post("/login/launch")
async def redeem(request: Request, response: Response):
    if not active() or not secure_entry(request):
        raise HTTPException(403, "此入口未启用快捷登录")
    # Same-origin, size-limited POST only. URL fragments are never part of HTTP logs.
    origin = request.headers.get("origin")
    if not origin or origin not in ("http://" + request.headers.get("host", ""),
                                     "https://" + request.headers.get("host", "")):
        raise HTTPException(403, "仅允许从工作台页面登录")
    try:
        data = bytearray()
        async for chunk in request.stream():
            if len(data) + len(chunk) > 120:
                raise ValueError()
            data.extend(chunk)
        ticket = data.decode("ascii")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", ticket) or connection().getdel(key(ticket)) != b"1":
            raise ValueError()
    except (ValueError, UnicodeError):
        raise HTTPException(401, "快捷登录已失效，请重新打开桌面入口") from None
    except redis.RedisError:
        raise HTTPException(503, "暂时无法快捷登录，请稍后重试") from None
    response.set_cookie(COOKIE, issue_session(), httponly=True, samesite="strict", max_age=86400,
                        secure=os.getenv("COOKIE_SECURE", "false").lower() == "true", path="/")
    return {"authenticated": True}


if __name__ == "__main__":
    if sys.argv[1:] != ["--issue"]:
        raise SystemExit("Request a 60-second browser sign-in using --issue over SSH")
    print(mint())
