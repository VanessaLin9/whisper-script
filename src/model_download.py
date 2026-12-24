"""經過大小與 SHA-256 驗證的模型下載；正式路徑只接受 HTTPS。"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import threading
import time
import socket
import ssl
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from src.platform_support import data_dir, resource_dir, is_frozen

REPO = Path(__file__).resolve().parents[1]
MANIFEST = "packaging/dependencies.json"


def dependencies() -> dict:
    manifest = json.loads((resource_dir() / MANIFEST).read_text(encoding="utf-8"))
    validate_manifest(manifest)
    return manifest


def validate_manifest(manifest: dict) -> None:
    for spec in manifest["models"].values():
        filename = spec["filename"]
        if filename in ("", ".", "..") or Path(filename).name != filename or "\\" in filename:
            raise ValueError("模型檔名不合法。")
        if not allowed_url(spec["url"], manifest["download_hosts"]):
            raise ValueError("下載網址必須是允許的 HTTPS 網站。")


def model_folder() -> Path:
    return data_dir(REPO) / "whisper" / "models"


def model_path(name: str) -> Path:
    models = dependencies()["models"]
    if name not in models:
        raise ValueError("請選擇 small 或 medium 模型。")
    return model_folder() / models[name]["filename"]


def model_url(name: str) -> str:
    return dependencies()["models"][name]["url"]


def verification_path(folder: Path, filename: str) -> Path:
    return folder / (filename + ".verified.json")


def verified_model(name: str, *, manifest: dict | None = None, folder: Path | None = None) -> bool:
    manifest = manifest or dependencies()
    spec = manifest["models"].get(name)
    if spec is None:
        return False
    folder = folder or model_folder()
    path = folder / spec["filename"]
    try:
        stat = path.stat()
        record = json.loads(verification_path(folder, spec["filename"]).read_text(encoding="utf-8"))
        return (path.is_file() and stat.st_size == spec["size"] and
                record == {"filename": spec["filename"], "size": stat.st_size,
                           "mtime_ns": stat.st_mtime_ns, "sha256": spec["sha256"]})
    except (OSError, ValueError, TypeError):
        return False


def verify_file(name: str, *, manifest: dict | None = None, folder: Path | None = None) -> bool:
    manifest = manifest or dependencies()
    spec = manifest["models"][name]
    folder = folder or model_folder()
    path = folder / spec["filename"]
    record_path = verification_path(folder, spec["filename"])
    record_path.unlink(missing_ok=True)
    stat = path.stat()
    if not path.is_file() or stat.st_size != spec["size"]:
        return False
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
        checked = os.fstat(source.fileno())
        if checked.st_mtime_ns != stat.st_mtime_ns or checked.st_size != stat.st_size:
            return False
    final_stat = path.stat()
    if (digest.hexdigest() != spec["sha256"] or final_stat.st_mtime_ns != stat.st_mtime_ns or
            final_stat.st_size != stat.st_size):
        return False
    record = {"filename": spec["filename"], "size": stat.st_size,
              "mtime_ns": stat.st_mtime_ns, "sha256": digest.hexdigest()}
    temporary = record_path.with_name(record_path.name + ".tmp")
    temporary.write_text(json.dumps(record), encoding="utf-8", newline="\n")
    os.replace(temporary, record_path)
    return True


def download_context(folder: Path):
    if not (is_frozen() and sys.platform == "darwin"):
        return ssl.create_default_context()
    paths = ssl.get_default_verify_paths()
    if (paths.cafile and Path(paths.cafile).exists()) or (paths.capath and Path(paths.capath).exists()):
        return ssl.create_default_context()
    pem = folder.parent / "system-roots.pem"
    try:
        result = subprocess.run(["/usr/bin/security", "find-certificate", "-a", "-p",
                                 "/System/Library/Keychains/SystemRootCertificates.keychain"],
                                capture_output=True, check=True, timeout=30)
        if b"-----BEGIN CERTIFICATE-----" not in result.stdout:
            raise ValueError("no certificates")
        pem.parent.mkdir(parents=True, exist_ok=True)
        temporary = pem.with_name(pem.name + ".tmp")
        temporary.write_bytes(result.stdout)
        os.replace(temporary, pem)
        return ssl.create_default_context(cafile=str(pem))
    except (OSError, subprocess.SubprocessError, ValueError, ssl.SSLError) as exc:
        raise ValueError("無法取得 macOS 系統根憑證。請依畫面上的網址手動下載模型，放入指定資料夾後按「重新檢查或重試」。") from exc


def allowed_url(url: str, hosts: list[str], allow_test_http: bool = False) -> bool:
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
    except ValueError:
        return False
    if parsed.scheme == "http" and allow_test_http and host == "127.0.0.1" and not parsed.username and not parsed.password:
        return True
    if parsed.scheme != "https" or parsed.username or parsed.password or not host:
        return False
    host = host.lower()
    return any(host == item or (item.startswith("*.") and host.endswith(item[1:]) and host != item[2:]) for item in hosts)


class CheckedRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, hosts: list[str], allow_test_http: bool):
        self.hosts, self.allow_test_http = hosts, allow_test_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl, self.hosts, self.allow_test_http):
            raise ValueError("下載被轉到未允許的網站，已停止。請稍後重試。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class DownloadCancelled(Exception):
    pass


class ModelDownloader:
    def __init__(self, *, manifest: dict | None = None, folder: Path | None = None,
                 opener=None, base_url: str | None = None, allow_test_http: bool = False,
                 disk_usage=shutil.disk_usage):
        self.manifest = manifest or dependencies()
        if base_url is None:
            validate_manifest(self.manifest)
        self.folder = Path(folder) if folder is not None else model_folder()
        self.base_url = base_url
        self.allow_test_http = allow_test_http
        self.opener = opener
        self.disk_usage = disk_usage
        self.lock = threading.Lock()
        self.cancel_event = threading.Event()
        self.thread = None
        self.state = {"status": "idle", "downloaded": 0, "total": 0, "speed": 0, "remaining_seconds": None}

    def _set(self, **fields):
        with self.lock:
            self.state.update(fields)

    def _partial_size(self, name: str | None = None) -> int:
        names = [name] if name in self.manifest.get("models", {}) else list(self.manifest.get("models", {}))
        size = 0
        for item in names:
            spec = self.manifest["models"][item]
            part = self.folder / (spec["filename"] + ".part")
            try:
                if part.is_file():
                    size = max(size, part.stat().st_size)
            except OSError:
                continue
        return size

    def _model_for_partial(self, preferred: str | None = None) -> str | None:
        if preferred in self.manifest.get("models", {}):
            spec = self.manifest["models"][preferred]
            if (self.folder / (spec["filename"] + ".part")).is_file():
                return preferred
        for name, spec in self.manifest.get("models", {}).items():
            if (self.folder / (spec["filename"] + ".part")).is_file():
                return name
        return preferred if preferred in self.manifest.get("models", {}) else None

    def snapshot(self) -> dict:
        with self.lock:
            state = dict(self.state)
        model = state.get("model") if isinstance(state.get("model"), str) else None
        partial_model = self._model_for_partial(model)
        partial = self._partial_size(partial_model)
        state["partial_bytes"] = partial
        status = state.get("status")
        if partial and status in {None, "idle", "cancelled", "failed"}:
            state["downloaded"] = max(int(state.get("downloaded") or 0), partial)
            if partial_model:
                state.setdefault("model", partial_model)
                spec = self.manifest["models"][partial_model]
                if not state.get("total"):
                    state["total"] = spec["size"]
        return state

    def _spec(self, name: str) -> dict:
        try:
            return self.manifest["models"][name]
        except KeyError as exc:
            raise ValueError("請選擇 small 或 medium 模型。") from exc

    def info(self, name: str) -> dict:
        spec = self._spec(name)
        url = (self.base_url.rstrip("/") + "/" + spec["filename"]) if self.base_url else spec.get("url", "")
        return {"url": url, "folder": str(self.folder), "filename": spec["filename"]}

    def check_space(self, name: str, existing: int = 0) -> int:
        spec = self._spec(name)
        free = self.disk_usage(self.folder.parent if self.folder.parent.exists() else self.folder.parent.parent).free
        needed = max(0, (spec["size"] * 11 + 9) // 10 - existing)
        if free < needed:
            missing = (needed - free + 999999) // 1000000
            raise ValueError(f"磁碟空間不夠，還差約 {missing} MB。請清出空間後重試。")
        return free

    def start(self, name: str):
        self._spec(name)
        if not allowed_url(self.info(name)["url"], self.manifest["download_hosts"], self.allow_test_http):
            raise ValueError("下載網址必須是允許的 HTTPS 網站。")
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("已有模型正在下載，請先等待或取消。")
            self.cancel_event.clear()
            spec = self._spec(name)
            existing = self._partial_size(name)
            if existing > spec["size"]:
                existing = 0
            self.state = {"status": "downloading", "downloaded": existing,
                          "total": spec["size"], "speed": 0, "remaining_seconds": None,
                          "model": name, "manual": self.info(name), "partial_bytes": existing}
            self.thread = threading.Thread(target=self._worker, args=(name,), daemon=True)
            self.thread.start()

    def start_verify(self, name: str):
        self._spec(name)
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("已有模型工作正在執行，請先等待或取消。")
            self.state = {"status": "verifying", "model": name, "downloaded": 0,
                          "total": self._spec(name)["size"], "speed": 0, "remaining_seconds": None}
            self.thread = threading.Thread(target=self._verify_worker, args=(name,), daemon=True)
            self.thread.start()

    def _verify_worker(self, name):
        try:
            if not verify_file(name, manifest=self.manifest, folder=self.folder):
                raise ValueError("模型檔案驗證失敗。請確認檔案完整後重試。")
            self._set(status="completed", downloaded=self._spec(name)["size"])
        except (OSError, ValueError) as exc:
            self._set(status="failed", error=str(exc))

    def cancel(self):
        with self.lock:
            self.cancel_event.set()
            thread_alive = bool(self.thread and self.thread.is_alive())
            status = self.state.get("status")
            if not thread_alive and status in {"downloading", "verifying"}:
                model = self.state.get("model") if isinstance(self.state.get("model"), str) else None
                downloaded = max(int(self.state.get("downloaded") or 0), self._partial_size(model))
                self.state.update(status="cancelled", downloaded=downloaded,
                                  error="已取消下載。可以稍後續傳。")
        return self.snapshot()

    def _worker(self, name: str):
        try:
            self.download(name)
        except DownloadCancelled:
            downloaded = self._partial_size(name)
            with self.lock:
                downloaded = max(downloaded, int(self.state.get("downloaded") or 0))
            self._set(status="cancelled", downloaded=downloaded, speed=0, remaining_seconds=None,
                      error="已取消下載。可以稍後續傳。")
        except Exception as exc:
            self._set(status="failed", error=str(exc))

    def download(self, name: str) -> Path:
        spec = self._spec(name)
        info = self.info(name)
        if not allowed_url(info["url"], self.manifest["download_hosts"], self.allow_test_http):
            raise ValueError("下載網址必須是允許的 HTTPS 網站。")
        if self.opener is None:
            self.opener = urllib.request.build_opener(
                CheckedRedirect(self.manifest["download_hosts"], self.allow_test_http),
                urllib.request.HTTPSHandler(context=download_context(self.folder)))
        self.folder.mkdir(parents=True, exist_ok=True)
        target = self.folder / spec["filename"]
        part = target.with_name(target.name + ".part")
        existing = part.stat().st_size if part.exists() else 0
        if existing > spec["size"]:
            part.unlink()
            existing = 0
        self.check_space(name, existing)
        self._set(status="downloading", downloaded=existing, total=spec["size"], manual=info)
        try:
            if existing < spec["size"]:
                request = urllib.request.Request(info["url"], headers={"Range": f"bytes={existing}-"} if existing else {})
                try:
                    response = self.opener.open(request, timeout=30)
                except urllib.error.HTTPError as exc:
                    raise ValueError(f"下載網站回傳 HTTP {exc.code}。請稍後重試。") from exc
                with response:
                    if not allowed_url(response.geturl(), self.manifest["download_hosts"], self.allow_test_http):
                        raise ValueError("下載被轉到未允許的網站，已停止。請稍後重試。")
                    status = response.status
                    if status not in (200, 206):
                        raise ValueError(f"下載網站回傳 HTTP {status}。請稍後重試。")
                    if status == 206:
                        content_range = response.headers.get("Content-Range", "")
                        if not content_range.startswith(f"bytes {existing}-") or not content_range.endswith(f"/{spec['size']}"):
                            raise ValueError("下載網站的續傳範圍不正確，請重試。")
                    else:
                        existing = 0
                    reported_length = response.headers.get("Content-Length")
                    if reported_length is not None and int(reported_length) != spec["size"] - existing:
                        raise ValueError("下載檔案大小與預期不符，請重試。")
                    count = existing
                    started = time.monotonic()
                    with part.open("ab" if existing else "wb") as output:
                        while True:
                            if self.cancel_event.is_set():
                                raise DownloadCancelled()
                            chunk = response.read(1024 * 1024)
                            if not chunk:
                                break
                            count += len(chunk)
                            if count > spec["size"]:
                                raise ValueError("下載檔案大小與預期不符，請重試。")
                            output.write(chunk)
                            output.flush()
                            speed = (count - existing) / max(time.monotonic() - started, 0.001)
                            self._set(downloaded=count, speed=int(speed),
                                      remaining_seconds=int((spec["size"] - count) / speed) if speed else None)
            if self.cancel_event.is_set():
                raise DownloadCancelled()
            if part.stat().st_size != spec["size"]:
                raise ValueError("網路連線中斷，已保留下載進度。請重試。")
            digest = hashlib.sha256()
            with part.open("rb") as source:
                before_hash = os.fstat(source.fileno())
                while chunk := source.read(1024 * 1024):
                    if self.cancel_event.is_set():
                        raise DownloadCancelled()
                    digest.update(chunk)
                after_hash = os.fstat(source.fileno())
            if (before_hash.st_size != spec["size"] or after_hash.st_size != before_hash.st_size or
                    after_hash.st_mtime_ns != before_hash.st_mtime_ns):
                raise ValueError("模型檔案驗證失敗，已刪除不完整檔案。請重試。")
            if digest.hexdigest() != spec["sha256"]:
                raise ValueError("模型檔案驗證失敗，已刪除不完整檔案。請重試。")
            with self.lock:
                if self.cancel_event.is_set():
                    raise DownloadCancelled()
                os.replace(part, target)
                stat = target.stat()
                if stat.st_size != after_hash.st_size or stat.st_mtime_ns != after_hash.st_mtime_ns:
                    target.unlink(missing_ok=True)
                    raise ValueError("模型檔案驗證失敗，請重試。")
                record = {"filename": spec["filename"], "size": stat.st_size,
                          "mtime_ns": stat.st_mtime_ns, "sha256": digest.hexdigest()}
                record_path = verification_path(self.folder, spec["filename"])
                temporary = record_path.with_name(record_path.name + ".tmp")
                temporary.write_text(json.dumps(record), encoding="utf-8", newline="\n")
                os.replace(temporary, record_path)
            self._set(status="completed", downloaded=spec["size"], speed=0, remaining_seconds=0)
            return target
        except (ValueError, OSError, http.client.HTTPException) as exc:
            if isinstance(exc, ValueError) and ("大小" in str(exc) or "驗證" in str(exc)):
                part.unlink(missing_ok=True)
            if isinstance(exc, urllib.error.URLError):
                raise ValueError("網路連線中斷或逾時，請重試。") from exc
            if isinstance(exc, (OSError, http.client.HTTPException, socket.timeout)):
                raise ValueError("網路連線中斷或逾時，已保留下載進度。請重試。") from exc
            raise
