"""Shared test helpers: fake config and a fake Syncthing REST server."""

from __future__ import annotations

import json
import shutil
import socketserver
import ssl
import threading
import time
import unittest
import urllib.error
from collections.abc import Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import addModuleCleanup, mock
from urllib.parse import parse_qs, urlsplit

from warpzone import ignores, provision_device
from warpzone.config import Config, parse_config
from warpzone.probes import DeviceProbes
from warpzone.profiles import load_profile

HUB_ID = "AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA-AAAAAAA"
DECK_ID = "BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB-BBBBBBB"
MACHINE_ID = "CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC-CCCCCCC"
# What the deck's library folder ends up with: the profile's exclusions, then its whitelist.
DECK_LIBRARY_IGNORES = list(
    ignores.device_whitelist("deck", load_profile("steamos-emudeck").library_excludes())
)
API_KEY = "fake-key"  # gitleaks:allow (test fixture, not a real key)


_UNSET: Any = object()


class FakeProc:
    """A fake /proc under `path`: one folder per process with `comm`, `cmdline` and `stat`."""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True, exist_ok=True)

    def add(
        self,
        pid: int,
        comm: str | None,
        argv: Sequence[str] | str | None = _UNSET,
        *,
        ppid: int = 1,
    ) -> None:
        """Add process `pid`. `argv` is a list of arguments (or one string for a single
        argument) and defaults to just `comm`. None for `comm` or `argv` leaves that file
        out, like an entry that cannot be read."""
        if argv is _UNSET:
            argv = None if comm is None else [comm]
        entry = self.path / str(pid)
        entry.mkdir(parents=True, exist_ok=True)
        if comm is not None:
            (entry / "comm").write_text(comm + "\n")
        if argv is not None:
            args = [argv] if isinstance(argv, str) else argv
            (entry / "cmdline").write_bytes(b"".join(a.encode() + b"\0" for a in args))
        (entry / "stat").write_text(f"{pid} (x) S {ppid} 0 0 0\n")

    def clear(self) -> None:
        """Remove every process, keeping the (now empty) /proc."""
        shutil.rmtree(self.path)
        self.path.mkdir()


def device_probes(proc: Path, **fakes: Any) -> DeviceProbes:
    """Device probes for a test: the fake `/proc` at `proc` and no waiting. `fakes` replace or
    add pieces (`import_check=...`, `systemctl=...`); the rest stays the real thing."""
    return DeviceProbes(**{"proc": proc, "sleep": lambda s: None} | fakes)


def stub_self_update() -> None:
    """For a test module's `setUpModule`: `provision_device` would install the updater and its
    timer, which runs a real self-test of the script (seconds, inside a clone).
    tests/test_update_timer.py covers that. Undone when the module ends."""
    patcher = mock.patch.object(provision_device, "ensure_self_update")
    patcher.start()
    addModuleCleanup(patcher.stop)


def http_error(case: unittest.TestCase, url: str, code: int, msg: str) -> urllib.error.HTTPError:
    """An HTTPError closed when `case` ends: one left open is a temporary file that warns
    (ResourceWarning) whenever it is collected, which can land in another test's stderr."""
    error = urllib.error.HTTPError(url, code, msg, {}, None)  # type: ignore[arg-type]
    case.addCleanup(error.close)
    return error


def config_data(api_url: str = "http://127.0.0.1:1") -> dict[str, Any]:
    return {
        "hub": {
            "name": "nas",
            "device_id": HUB_ID,
            "root": "/data/games",
            "api_url": api_url,
            "api_key": API_KEY,
        },
        "devices": {
            "deck": {
                "device_id": DECK_ID,
                "profile": "steamos-emudeck",
                "folders": ["library", "tools", "saves", "frontend"],
            },
            "machine": {
                "device_id": MACHINE_ID,
                "profile": "steamos-emudeck",
                "folders": ["library", "songs", "saves"],
            },
        },
    }


def make_config(api_url: str = "http://127.0.0.1:1") -> Config:
    return parse_config(config_data(api_url))


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    # Set to serve TLS: each accepted connection is wrapped here, and its handshake runs in
    # the handler thread on the first read, so a client that aborts it cannot stall accept().
    tls: ssl.SSLContext | None = None

    def get_request(self) -> tuple[Any, Any]:
        sock, address = super().get_request()
        if self.tls is not None:
            sock = self.tls.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        return sock, address

    def server_bind(self) -> None:
        # HTTPServer.server_bind calls getfqdn(), which can stall for seconds on
        # machines with odd DNS setups. The name is irrelevant here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def handle_error(self, request: Any, client_address: Any) -> None:
        # The default prints a traceback to sys.stderr. A handler thread outlives shutdown()
        # (daemon threads are not joined), so a late broken pipe would land in the stderr a
        # later test is capturing and fail it. A test that cares asserts on the requests.
        return


class FakeSyncthing:
    """Just enough of Syncthing's REST API, backed by dicts. Records every request."""

    def __init__(
        self, my_id: str, api_key: str = API_KEY, *, tls: ssl.SSLContext | None = None
    ) -> None:
        self.my_id = my_id
        self.api_key = api_key
        self.devices: list[dict[str, Any]] = [{"deviceID": my_id, "name": "self"}]
        self.folders: dict[str, dict[str, Any]] = {}
        self.ignores: dict[str, list[str]] = {}
        # What the folder holds at its top level (db/browse).
        self.browse: dict[str, list[str]] = {}
        # (folder, name) -> number of db/file polls before it reports in sync.
        self.arrives_after: dict[tuple[str, str], int] = {}
        self.polls: dict[tuple[str, str], int] = {}
        # (folder, name) -> a full db/file answer, taking precedence over arrives_after.
        self.file_info: dict[tuple[str, str], dict[str, Any]] = {}
        # (folder, sub) -> the db/file answer for `sub` once a scan of that sub ran.
        # Syncthing on Linux only flags a newly ignored directory when it is scanned itself.
        self.after_sub_scan: dict[tuple[str, str], dict[str, Any]] = {}
        self.ignores_error: str | None = None  # what db/ignores reports for a bad include
        self.scans = 0  # shows up as db/status stateChanged, like a finished scan
        # system/connections: device ID -> its connection entry.
        self.connections: dict[str, dict[str, Any]] = {}
        # db/completion: (folder, device ID) -> the answer; a pair that is not there is a 404.
        self.completion: dict[tuple[str, str], dict[str, Any]] = {}
        # db/remoteneed: (folder, device ID) -> the names the device needs; absent is a 404.
        self.remote_need: dict[tuple[str, str], list[str]] = {}
        # db/remoteneed: name -> the `type` it is listed with, when it is not a directory.
        self.remote_need_types: dict[str, str] = {}
        # db/status: folder -> keys that replace the default answer (idle, nothing needed).
        self.status: dict[str, dict[str, Any]] = {}
        # Seconds a full scan takes to answer: Syncthing holds it while the folder pulls.
        self.scan_delay = 0.0
        self.requests: list[tuple[str, str, Any]] = []
        self._server = _Server(("127.0.0.1", 0), self._handler())
        self._server.tls = tls
        self._thread = threading.Thread(
            target=self._server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )

    @property
    def url(self) -> str:
        scheme = "http" if self._server.tls is None else "https"
        return f"{scheme}://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> FakeSyncthing:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def writes(self) -> list[tuple[str, str, Any]]:
        return [r for r in self.requests if r[0] != "GET"]

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _send(self, code: int, body: Any = None) -> None:
                raw = b"" if body is None else json.dumps(body).encode()
                if isinstance(body, str):
                    raw = body.encode()
                self.send_response(code)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _handle(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                url = urlsplit(self.path)
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                fake.requests.append((self.command, self.path, body))
                if self.headers.get("X-API-Key") != fake.api_key:
                    self._send(403, "CSRF Error")
                    return
                code, payload = fake.route(self.command, url.path, query, body)
                self._send(code, payload)

            do_GET = do_POST = do_PATCH = do_DELETE = _handle

        return Handler

    def route(self, method: str, path: str, query: dict[str, str], body: Any) -> tuple[int, Any]:
        folder = query.get("folder", "")
        if (method, path) == ("GET", "/rest/system/status"):
            return 200, {"myID": self.my_id}
        if path == "/rest/config/devices":
            if method == "POST":
                self.devices.append(body)
                return 200, None
            return 200, self.devices
        if path.startswith("/rest/config/devices/") and method == "PATCH":
            known = [d for d in self.devices if d["deviceID"] == path.rsplit("/", 1)[1]]
            if not known:
                return 404, "No device with given ID"
            known[0].update(body)
            return 200, None
        if path == "/rest/config/folders":
            if method == "POST":
                self.folders[body["id"]] = {"paused": False, **body}
                self.ignores.setdefault(body["id"], [])
                return 200, None
            return 200, list(self.folders.values())
        if path.startswith("/rest/config/folders/") and method == "PATCH":
            fid = path.rsplit("/", 1)[1]
            if fid not in self.folders:
                return 404, "No folder with given ID"
            self.folders[fid].update(body)
            return 200, None
        if path.startswith("/rest/config/folders/") and method == "DELETE":
            fid = path.rsplit("/", 1)[1]
            if self.folders.pop(fid, None) is None:
                return 404, "No folder with given ID"
            self.ignores.pop(fid, None)
            return 200, None
        if path == "/rest/db/ignores":
            if folder not in self.folders:
                return 500, "no such folder"
            if method == "POST":
                self.ignores[folder] = list(body["ignore"])
            return 200, {
                "ignore": self.ignores[folder],
                "expanded": [],
                "error": self.ignores_error,
            }
        if path == "/rest/db/status":
            return 200, {
                "state": "idle",
                "stateChanged": str(self.scans),
                "globalFiles": 3,
                "needFiles": 0,
                "needTotalItems": 0,
                **self.status.get(folder, {}),
            }
        if (method, path) == ("GET", "/rest/system/connections"):
            return 200, {"connections": self.connections, "total": {}}
        if (method, path) == ("GET", "/rest/db/completion"):
            answer = self.completion.get((folder, query.get("device", "")))
            return (404, "no such folder or device") if answer is None else (200, answer)
        if (method, path) == ("GET", "/rest/db/remoteneed"):
            names = self.remote_need.get((folder, query.get("device", "")))
            if names is None:
                return 404, "no such folder or device"
            page, perpage = int(query.get("page", "1")), int(query.get("perpage", "100"))
            chunk = names[(page - 1) * perpage : page * perpage]
            files = [
                {"name": n, "type": self.remote_need_types.get(n, "FILE_INFO_TYPE_DIRECTORY")}
                for n in chunk
            ]
            return 200, {"files": files, "page": page, "perpage": perpage}
        if path == "/rest/db/browse":
            if folder not in self.browse and folder not in self.folders:
                return 500, "no such folder"
            names = self.browse.get(folder, [])
            return 200, [{"name": n, "type": "FILE_INFO_TYPE_FILE"} for n in names]
        if path == "/rest/db/file":
            key = (folder, query["file"])
            if key in self.file_info:
                return 200, self.file_info[key]
            if key not in self.arrives_after:
                return 404, "No such object in the index"
            self.polls[key] = self.polls.get(key, 0) + 1
            if self.polls[key] <= self.arrives_after[key]:
                return 200, {"global": {"version": ["X:1"]}, "local": None}
            info = {"version": ["X:1"], "deleted": False, "invalid": False}
            return 200, {"global": info, "local": info}
        if (method, path) == ("POST", "/rest/db/scan"):
            time.sleep(self.scan_delay)
            self.scans += 1
            key = (folder, query.get("sub", ""))
            if key in self.after_sub_scan:
                self.file_info[key] = self.after_sub_scan[key]
            return 200, None
        return 404, "not found"
