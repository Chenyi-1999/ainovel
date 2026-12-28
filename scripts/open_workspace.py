"""Interactive Windows launcher. Uses an existing SSH identity; stores no secrets."""
import argparse
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import time
import urllib.request
import webbrowser

SSH = str(Path(os.environ.get("WINDIR", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe")
ALIAS = "itemkeep-server"
HOST = "152.136.236.238"
FLAGS = ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=12"]
URL = "http://127.0.0.1:18110/"


def verify_target():
    data = subprocess.run([SSH, "-G", ALIAS], check=True, capture_output=True, text=True, timeout=15).stdout
    config = dict(line.split(" ", 1) for line in data.splitlines() if " " in line)
    if (config.get("hostname") != HOST or config.get("port") != "22" or
            config.get("user") != "root" or config.get("proxyjump") or config.get("proxycommand")):
        raise RuntimeError("SSH 地址已改变，请核对本机服务器配置。")


def require_free_port():
    # Never forward the login fragment to an existing localhost web service.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            probe.bind(("127.0.0.1", 18110))
        except OSError:
            raise RuntimeError("本机 18110 端口正在使用。若已打开纸间，请在原窗口按回车重新登录。") from None


def ready(tunnel):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(40):
        if tunnel.poll() is not None:
            return False
        time.sleep(0.3)
        try:
            with opener.open(URL + "api/health", timeout=2) as response:
                if response.geturl() == URL + "api/health" and json.load(response).get("status") == "ok":
                    time.sleep(0.35)
                    return tunnel.poll() is None
        except (OSError, ValueError):
            pass
    return False


def sign_in():
    command = ("cd /opt/ainovel-serial && docker compose -p ainovel-serial "
               "-f compose.yaml -f compose.private.yaml exec -T api python -m app.launch --issue")
    ticket = subprocess.run([SSH, *FLAGS, ALIAS, command], capture_output=True, text=True, timeout=25)
    if ticket.returncode or not re.fullmatch("[a-zA-Z0-9_-]{43}", ticket.stdout.strip()):
        raise RuntimeError("快捷登录暂时不可用，请稍后重试。")
    return ticket.stdout.strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check-only", action="store_true", help="Check the tunnel and single-use ticket without launching a browser")
    args = parser.parse_args()
    verify_target()
    require_free_port()
    print("正在连接 152 上的纸间小说工作台…", flush=True)
    tunnel = subprocess.Popen([SSH, *FLAGS, "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=30",
                               "-o", "ServerAliveCountMax=3", "-NT", "-L", "127.0.0.1:18110:127.0.0.1:18110", ALIAS])
    try:
        if not ready(tunnel):
            raise RuntimeError("无法建立连接。若已打开纸间窗口，请在原窗口按回车重新登录，或关闭原窗口后再试。")
        if args.check_only:
            from http.cookiejar import CookieJar
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPCookieProcessor(CookieJar()))
            ticket = sign_in()
            req = urllib.request.Request(URL + "api/login/launch", data=ticket.encode(),
                                         headers={"Origin": URL.rstrip("/"), "Content-Type": "text/plain"})
            with opener.open(req, timeout=8) as response:
                assert json.load(response)["authenticated"]
            with opener.open(URL + "api/me", timeout=8) as response:
                assert json.load(response)["authenticated"]
            with opener.open(URL + "api/provider", timeout=8) as response:
                provider = json.load(response)
                if not (provider.get("secure") and provider.get("enabled")):
                    raise RuntimeError("工作台暂时不能安全地保存模型设置。")
            with opener.open(URL + "api/settings", timeout=8) as response:
                if json.load(response)["has_api_key"] != provider["configured"]:
                    raise RuntimeError("模型配置读取不一致。")
            print("本地 SSH 入口、一次性登录和模型配置入口已验证。")
            return
        while tunnel.poll() is None:
            ticket = sign_in()
            if tunnel.poll() is not None:
                raise RuntimeError("连接已中断，请重新打开工作台。")
            if not webbrowser.open(URL + "#launch=" + ticket, new=2):
                raise RuntimeError("无法打开默认浏览器，请检查本机浏览器设置。")
            del ticket
            print("工作台已打开。请保留此窗口，关闭后只会断开本机访问，服务器写作仍会继续。")
            if input("回车重新打开工作台，输入 q 并回车退出：").strip().lower() == "q":
                return
    finally:
        if tunnel.poll() is None:
            tunnel.terminate()
            tunnel.wait(timeout=8)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        pass
    except Exception as error:
        import sys
        print(str(error) if isinstance(error, RuntimeError) else "工作台连接失败，请核对网络和 SSH 服务后重试。")
        if "--check-only" not in sys.argv:
            input("按回车退出。")
        raise SystemExit(1)
