"""Pure-stdlib HTTP and Unix-socket client for the Goldbach v3 API."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from .. import __version__
from .config import DEFAULT_URL, load_config


class UnixHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection subclass communicating over a local AF_UNIX socket."""

    def __init__(self, unix_socket: str, timeout: float = 60.0):
        super().__init__("localhost", timeout=timeout)
        self._unix_socket = unix_socket

    def connect(self) -> None:
        if not hasattr(socket, "AF_UNIX"):
            raise RuntimeError("Unix domain sockets are not supported on this platform")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._unix_socket)
        self.sock = sock


class ApiError(RuntimeError):
    """Structured HTTP error returned by the Goldbach v3 API."""

    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(f"HTTP {status} ({code}): {message}")
        self.status = status
        self.code = code
        self.message = message
        self.details = details


class Client:
    """Minimal HTTP/Unix-socket API client."""

    def __init__(self, base_url: str, token: str = "", unix_socket: str = ""):
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.unix_socket = unix_socket.strip()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        raw_body: bytes | None = None,
        content_type: str | None = None,
        timeout: float = 60.0,
    ) -> Any:
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean_params:
                path = f"{path}?{urlencode(clean_params)}"

        headers: dict[str, str] = {"User-Agent": f"goldbach-cli/{__version__}"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"

        body: bytes | None = raw_body
        if json_body is not None:
            body = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif content_type:
            headers["Content-Type"] = content_type

        if self.unix_socket:
            conn = UnixHTTPConnection(self.unix_socket, timeout=timeout)
            try:
                conn.request(method, path, body=body, headers=headers)
                resp = conn.getresponse()
                status = resp.status
                raw = resp.read()
                ctype = resp.getheader("Content-Type") or ""
            finally:
                conn.close()
        else:
            url = self.base_url + path
            req = Request(url, data=body, headers=headers, method=method)
            host = urlparse(url).hostname or ""
            opener = build_opener(ProxyHandler({})) if host in ("127.0.0.1", "localhost", "::1") else None
            try:
                ctx = opener.open(req, timeout=timeout) if opener else urlopen(req, timeout=timeout)
                with ctx as resp:
                    status = resp.status
                    raw = resp.read()
                    ctype = resp.headers.get("Content-Type") or ""
            except HTTPError as err:
                status = err.code
                raw = err.read()
                ctype = err.headers.get("Content-Type") or ""
            except URLError as err:
                raise ConnectionError(f"Connection failed ({url}): {err.reason}") from err

        parsed: Any = None
        if "json" in ctype or raw.startswith((b"{", b"[")):
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                parsed = None

        if status >= 400:
            if isinstance(parsed, dict):
                raise ApiError(
                    status,
                    str(parsed.get("error", "http_error")),
                    str(parsed.get("message", raw.decode("utf-8", "replace"))),
                    parsed.get("details"),
                )
            raise ApiError(status, "http_error", raw.decode("utf-8", "replace")[:400])

        return parsed if parsed is not None else raw


def build_client(args: argparse.Namespace) -> Client:
    """Resolve URL, token, and Unix socket from CLI flags -> env -> saved config."""
    cfg = load_config()
    url = getattr(args, "url", None) or os.environ.get("GB_URL") or cfg.get("url") or DEFAULT_URL
    token = getattr(args, "token", None) or os.environ.get("GB_TOKEN") or cfg.get("token") or ""
    sock = getattr(args, "unix_socket", None) or os.environ.get("GB_UNIX_SOCKET") or cfg.get("unix_socket") or ""
    return Client(url, token=token, unix_socket=sock)
