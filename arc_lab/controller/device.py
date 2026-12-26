"""Single-use subscription Job protocol. Neither peer forwards arbitrary RPCs."""

import fcntl
import http.client
from urllib.parse import parse_qs, urlencode, urlsplit
import hashlib
import json
import os
import re
import select
import socket
import resource
import subprocess
import time
from pathlib import Path

from . import session, subscription, transfer

URL = "https://auth.openai.com/codex/device"
MODES = ("browser", "connect", "probe", "disconnect")
FIELDS = {
    "namespace": "metadata.namespace",
    "job": "metadata.labels['batch.kubernetes.io/controller-uid']",
    "pod": "metadata.uid",
}


def check(value):
    if not value:
        raise ValueError("device protocol rejected")


def send(sock, data):
    raw = session.encode(data)
    check(len(raw) <= 1024)
    transfer.send(sock, raw)


def receive(sock, limit=1024):
    def read(count):
        data = bytearray()
        while len(data) < count:
            chunk = sock.recv(count - len(data))
            check(chunk)
            data.extend(chunk)
        return data

    size = int.from_bytes(read(4), "big")
    check(0 < size <= limit)
    return json.loads(read(size))


def challenge(result):
    check(result["type"] == "chatgptDeviceCode" and result["verificationUrl"] == URL)
    check(re.fullmatch("[A-Z0-9-]{4,32}", result["userCode"]))
    return {"url": URL, "code": result["userCode"]}


class Abandoned(Exception):
    """Challenge expired or its authenticated controller disconnected."""


def browser_challenge(url):
    check(isinstance(url,str) and url.isascii() and len(url)<900
          and url.startswith("https://auth.openai.com/oauth/authorize?"))
    parsed=urlsplit(url)
    query=parse_qs(parsed.query,keep_blank_values=True)
    check(not parsed.fragment and query["redirect_uri"]==["http://127.0.0.1:1455/auth/callback"]
          and query["response_type"]==["code"] and query["code_challenge_method"]==["S256"]
          and len(query["code_challenge"])==1 and query["code_challenge"][0]
          and len(query["state"])==1 and re.fullmatch(r"[A-Za-z0-9_-]{16,128}",query["state"][0]))
    return {"browser":url}


def callback(url, data):
    state=parse_qs(urlsplit(url).query)["state"][0]
    check(type(data) is dict and set(data)=={"code","state"} and data["state"]==state
          and isinstance(data["code"],str) and re.fullmatch(r"[A-Za-z0-9._~-]{1,768}",data["code"]))
    return data


def forward(url, data):
    path="/auth/callback?"+urlencode(callback(url,data))
    # Codex may wait for its own success page. Never follow an external redirect.
    for _ in range(2):
        client=http.client.HTTPConnection("127.0.0.1",1455,timeout=20)
        try:
            client.request("GET",path)
            response=client.getresponse()
            response.read(65536)
            location=response.getheader("Location","")
            if response.status!=302: return
            dest=urlsplit(location)
            if dest.path!="/success" or dest.netloc not in ("","127.0.0.1:1455","localhost:1455"): return
            path="/success?"+dest.query
        finally:
            client.close()


def login(process, channel, expires, browser=False):
    """Only the exact response to request 2 can supply a challenge."""

    def request(**data):
        process.stdin.write(session.encode(data) + b"\n")
        process.stdin.flush()

    request(
        id=1,
        method="initialize",
        params={"clientInfo": {"name": "arc", "version": "1"}},
    )
    buffer = b""
    initialized = False
    login_id = None
    for _ in range(128):
        while b"\n" not in buffer:
            remaining = expires - time.monotonic()
            if remaining <= 0:
                raise Abandoned
            ready = select.select([process.stdout, channel], [], [], remaining)[0]
            if not ready or channel in ready or channel.pending():
                raise Abandoned
            chunk = os.read(process.stdout.fileno(), 8192)
            check(chunk and len(buffer) + len(chunk) <= 65536)
            buffer += chunk
        line, buffer = buffer.split(b"\n", 1)
        msg = json.loads(line)
        if "id" in msg:
            check(type(msg["id"]) is int and "error" not in msg)
            if not initialized:
                check(msg["id"] == 1 and "result" in msg)
                request(method="initialized")
                request(
                    id=2,
                    method="account/login/start",
                    params={"type":"chatgpt","useHostedLoginSuccessPage":True} if browser else {"type": "chatgptDeviceCode"},
                )
                initialized = True
            else:
                check(msg["id"] == 2 and not login_id)
                result = msg["result"]
                login_id = result["loginId"]
                check(isinstance(login_id, str) and 0 < len(login_id) <= 256)
                if browser:
                    check(result["type"]=="chatgpt")
                    url=result["authUrl"]
                    send(channel,browser_challenge(url))
                    if not select.select([channel],[],[],max(0,expires-time.monotonic()))[0]:
                        raise Abandoned
                    try:
                        data=receive(channel)
                    except (ValueError,OSError):
                        raise Abandoned
                    forward(url,data)
                else:
                    send(channel, challenge(result))
        elif msg.get("method") == "account/login/completed":
            params = msg["params"]
            check(login_id and params["loginId"] == login_id)
            check(params["success"] is True and params.get("error") is None)
            return
    raise ValueError("device message limit")


def profile(mode, channel, key):
    root = session.PROFILE.parent / "turns"
    root.mkdir(mode=0o700, exist_ok=True)
    # Disconnect and pairing must not change the account under an active reply.
    # Acquire chat first so a busy chat never causes us to hold the research lock.
    with session.auxiliary_lock(root), (root / "chat.lock").open("a") as chat, (root / "lock").open("a") as lock:
        fcntl.flock(chat, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        check(not (root / "pending").exists() and not (root / "pending-2").exists())
        session.PROFILE.mkdir(mode=0o700, exist_ok=True)
        Path(session.ENV["TMPDIR"]).mkdir(mode=0o700, exist_ok=True)
        marker = root / "pairing-incomplete"
        status = subscription.inspect(session.CLI, session.PROFILE)
        check(status in ("login_required", "session_detected"))
        if mode == "probe":
            check(not marker.exists())
            return status == "session_detected"
        from .continuity import purge

        purge(root, revoke=True)
        # Never repeat a mutating operation in a replacement Pod.
        (root / ("device-" + key)).touch(mode=0o600, exist_ok=False)
        session.sync_directory(root)
        base = [
            str(session.CLI),
            "-c",
            'forced_login_method="chatgpt"',
            "-c",
            'log_dir="/tmp/arc"',
        ]
        options = dict(
            cwd=session.ENV["TMPDIR"], env=session.ENV, stderr=subprocess.DEVNULL
        )
        if mode == "disconnect":
            if status == "session_detected":
                subprocess.run(
                    base + ["logout"],
                    **options,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    check=True,
                    timeout=15
                )
            check(
                subscription.inspect(session.CLI, session.PROFILE) == "login_required"
            )
            marker.unlink(missing_ok=True)
            session.sync_directory(root)
            return False
        check(mode in ("connect","browser") and status == "login_required")
        marker.touch(mode=0o600, exist_ok=False)
        session.sync_directory(root)
        abandoned = False
        with subprocess.Popen(
            base + ["app-server"],
            **options,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE
        ) as proc:
            try:
                if mode=="browser":
                    login(proc, channel, time.monotonic()+235,True)
                else:
                    login(proc, channel, time.monotonic() + 235)
            except Abandoned:
                abandoned = True
            finally:
                proc.terminate()
                try:
                    proc.wait(3)
                except subprocess.TimeoutExpired:
                    proc.kill()
        if abandoned:
            # Never discard a credential that raced with cancellation.
            check(
                subscription.inspect(session.CLI, session.PROFILE) == "login_required"
            )
            marker.unlink()
            session.sync_directory(root)
            raise Abandoned
        check(subscription.inspect(session.CLI, session.PROFILE) == "session_detected")
        # Require the original controller to acknowledge completion before committing.
        send(channel, {"verified": True})
        check(receive(channel) == {"commit": key})
        marker.unlink()
        session.sync_directory(root)
        return True


def serve(channel, binding, run=profile):
    check(("DNS", "arc-scheduler") in channel.getpeercert()["subjectAltName"])
    send(channel, binding)
    check(receive(channel) == {"start": binding})
    try:
        connected = run(binding[1], channel, binding[2])
    except Abandoned:
        return
    result = {"connected": connected}
    if connected and binding[1]=="probe":
        from .codex_server import _grant
        # The TLS-bound namespace scopes the identifier to this deployment.
        account = _grant()["chatgptAccountId"]
        result["subject"] = hashlib.sha256(json.dumps([binding[3],account]).encode()).hexdigest()
    send(channel, result)


def main(mode, key):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    check(mode in MODES and re.fullmatch("[a-f0-9]{64}", key))
    binding = [
        "login-v1",
        mode,
        key,
        *[(transfer.CERTS / k).read_text() for k in FIELDS],
    ]
    ctx = transfer.context(True)
    with socket.create_server(("0.0.0.0", 8443)) as listener:
        listener.settimeout(35)
        sock, _ = listener.accept()
        with sock:
            sock.settimeout(6)
            with ctx.wrap_socket(sock, server_side=True) as channel:
                serve(channel, binding)
