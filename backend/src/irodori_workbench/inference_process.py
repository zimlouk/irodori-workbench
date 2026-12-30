"""Managed local inference Server lifecycle and base-model hot switching."""
from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import threading
import time
from urllib.parse import urlsplit

from .logs import ProcessLog
from .settings import (
    BaseModelSpec,
    Settings,
    base_model_problems,
    infer_model_variant,
    normalize_variant,
)

_V5_LEAK_PREFIXES = (
    "IRODORI_CHECKPOINT",
    "IRODORI_HF_CHECKPOINT",
    "IRODORI_CODEC_REPO",
    "IRODORI_DEFAULT_",
    "IRODORI_MODEL_",
    "IRODORI_CODEC_",
    "IRODORI_COMPILE_",
)


def terminate_owned(child: subprocess.Popen) -> None:
    """Windows venv python.exe can be a shim; close its owned descendants as well."""
    if child.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(child.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    else:
        child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=5)


def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _tail_log(log_path: Path, lines: int = 8) -> str:
    if not log_path.is_file():
        return ""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return " | ".join(line.strip() for line in text[-lines:] if line.strip())[-400:]
    except OSError:
        return ""


class ManagedInferenceSupervisor:
    """Owns the managed inference subprocess (at most one active base model on GPU)."""

    def __init__(self, settings: Settings, data_dir: Path, adapter, *, enabled: bool = True) -> None:
        self.settings = settings
        self.data_dir = data_dir
        self.adapter = adapter
        self.enabled = enabled and settings.mode == "irodori" and settings.launch_mode == "managed"
        self._lock = threading.RLock()
        self._child: subprocess.Popen | None = None
        self._log_handle: ProcessLog | None = None
        self._active_id: str | None = None
        self._target_id: str | None = None
        self._switching: bool = False
        self._switch_error: str | None = None
        self._thread: threading.Thread | None = None
        self._empty_cache_interval: int = 10

    @property
    def switching(self) -> bool:
        with self._lock:
            return self._switching

    @property
    def active_id(self) -> str | None:
        with self._lock:
            return self._active_id

    @property
    def empty_cache_interval(self) -> int:
        with self._lock:
            return self._empty_cache_interval

    def set_empty_cache_interval(self, value: int) -> None:
        with self._lock:
            self._empty_cache_interval = int(value)

    def set_initial_model(self, model_id: str | None) -> None:
        with self._lock:
            spec = self.settings.resolve_base_model(model_id)
            self._active_id = spec.id if spec else None

    def owns_process(self) -> bool:
        with self._lock:
            return self._child is not None and self._child.poll() is None

    def _host_port(self) -> tuple[str, int]:
        parsed = urlsplit(self.settings.server_url)
        return parsed.hostname or "127.0.0.1", parsed.port or 8998

    def _can_switch_status(self) -> tuple[bool, str | None]:
        models = self.settings.base_models()
        if self.settings.mode == "fake":
            return bool(models), None if models else "未配置底模列表"
        if self.settings.launch_mode != "managed":
            return False, "当前为外部连接模式（external），请在外部服务中手动切换底模"
        if not self.enabled:
            return False, "当前推理托管不可用"
        if not models:
            return False, "未配置可选底模"
        with self._lock:
            owned = self._child is not None and self._child.poll() is None
            switching = self._switching
        if switching:
            return False, "正在切换底模，请稍候"
        host, port = self._host_port()
        if not owned and _port_open(host, port, timeout=0.25):
            return False, "推理端口已被外部进程占用；如需页内切换底模，请先停止外部服务"
        return True, None

    def _match_live_spec(self, caps: dict, models: tuple[BaseModelSpec, ...]) -> BaseModelSpec | None:
        live_id = caps.get("model_id")
        if isinstance(live_id, str) and live_id.strip():
            found = next((spec for spec in models if spec.id == live_id.strip()), None)
            if found is not None:
                return found
        live_ckpt = (caps.get("runtime") or {}).get("checkpoint")
        if isinstance(live_ckpt, str) and live_ckpt.strip():
            try:
                live_resolved = os.path.normcase(str(Path(live_ckpt).expanduser().resolve()))
            except OSError:
                live_resolved = os.path.normcase(live_ckpt.strip())
            for spec in models:
                if spec.checkpoint:
                    try:
                        spec_resolved = os.path.normcase(str(spec.checkpoint.resolve()))
                    except OSError:
                        spec_resolved = os.path.normcase(str(spec.checkpoint))
                    if spec_resolved == live_resolved:
                        return spec
        return None

    def snapshot(self, live_inference: dict | None = None) -> dict:
        models = self.settings.base_models()
        items = []
        for spec in models:
            problems = base_model_problems(spec) if self.settings.mode == "irodori" else []
            items.append({
                "id": spec.id,
                "name": spec.name,
                "family": spec.family,
                "variant": spec.variant,
                "available": len(problems) == 0,
                "error": "；".join(problems) if problems else None,
            })
        with self._lock:
            active_id = self._active_id
            target_id = self._target_id
            switching = self._switching
            switch_error = self._switch_error
            owned = self._child is not None and self._child.poll() is None
        caps = (live_inference or {}).get("capabilities") or {}
        live_spec = self._match_live_spec(caps, models) if (live_inference or {}).get("available") else None
        active_spec = live_spec or self.settings.resolve_base_model(active_id)
        live_family = caps.get("model_family")
        active_family = live_family if live_family in {"v4", "v5"} else (active_spec.family if active_spec else "v4")
        live_ckpt = (caps.get("runtime") or {}).get("checkpoint")
        live_variant = normalize_variant(caps.get("model_variant"))
        if live_variant:
            active_variant = live_variant
        elif isinstance(live_ckpt, str) and live_ckpt.strip():
            active_variant = infer_model_variant(active_family, Path(live_ckpt))
        elif active_spec and active_spec.family == active_family:
            active_variant = active_spec.variant
        else:
            active_variant = active_family
        active_checkpoint = (
            live_ckpt.strip()
            if isinstance(live_ckpt, str) and live_ckpt.strip()
            else (str(active_spec.checkpoint) if active_spec and active_spec.checkpoint else None)
        )
        can_switch, reason = self._can_switch_status()
        return {
            "items": items,
            "active_id": active_spec.id if active_spec else (caps.get("model_id") if isinstance(caps.get("model_id"), str) else None),
            "active_name": active_spec.name if active_spec else (caps.get("model_name") if isinstance(caps.get("model_name"), str) else None),
            "active_family": active_family,
            "active_variant": active_variant,
            "active_checkpoint": active_checkpoint,
            "can_switch": can_switch,
            "cannot_switch_reason": reason,
            "switching": switching,
            "target_id": target_id,
            "switch_error": switch_error,
            "launch_mode": self.settings.launch_mode,
            "owned": owned,
        }

    def _stop_owned_locked(self) -> None:
        child, log_handle = self._child, self._log_handle
        self._child = None
        self._log_handle = None
        if child is not None:
            terminate_owned(child)
        if log_handle is not None:
            log_handle.close()

    def _spawn_spec(self, spec: BaseModelSpec) -> tuple[subprocess.Popen, ProcessLog, Path]:
        host, port = self._host_port()
        logs_dir = self.data_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = logs_dir / "inference.log"
        server_env = os.environ.copy()
        server_env.pop("PYTHONPATH", None)
        for key in list(server_env):
            if any(key.startswith(prefix) for prefix in _V5_LEAK_PREFIXES):
                server_env.pop(key, None)
        with self._lock:
            empty_cache_interval = self._empty_cache_interval
        server_env["IRODORI_MAX_CONCURRENT_SYNTHESIS"] = "1"
        server_env["IRODORI_PRELOAD"] = "false"
        server_env["IRODORI_EMPTY_CACHE_INTERVAL"] = str(empty_cache_interval)
        server_env["PYTHONUNBUFFERED"] = "1"
        server_env["PYTHONIOENCODING"] = "utf-8"
        script = self.settings.root / "scripts/run_inference.py"
        arguments = [
            str(spec.runtime_python),
            "-u",
            str(script),
            "--server-dir",
            str(spec.server_dir),
            "--host",
            host,
            "--port",
            str(port),
        ]
        for flag, value in [
            ("--runtime-dir", spec.runtime_dir),
            ("--model-home", spec.model_home),
            ("--checkpoint", spec.checkpoint),
            ("--codec", spec.codec),
            ("--env-file", spec.env_file),
            ("--dependency-site-packages", spec.dependency_site_packages),
            ("--model-id", spec.id),
            ("--model-name", spec.name),
            ("--model-family", spec.family),
            ("--model-variant", spec.variant),
        ]:
            if value:
                arguments += [flag, str(value)]
        child = subprocess.Popen(
            arguments,
            cwd=spec.server_dir,
            env=server_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        handle = ProcessLog(child, log_path, f"推理:{spec.id}")
        try:
            (self.data_dir / "inference.pid").write_text(str(child.pid), encoding="utf-8")
        except OSError:
            pass
        return child, handle, log_path

    def _run_transition(self, spec: BaseModelSpec) -> None:
        host, port = self._host_port()
        try:
            with self._lock:
                self._stop_owned_locked()
            deadline = time.monotonic() + 10.0
            while _port_open(host, port, timeout=0.2) and time.monotonic() < deadline:
                time.sleep(0.2)
            if _port_open(host, port, timeout=0.2):
                raise RuntimeError(f"推理端口 {port} 未释放，无法启动底模 {spec.name}")
            child, handle, log_path = self._spawn_spec(spec)
            with self._lock:
                self._child = child
                self._log_handle = handle
                self._active_id = spec.id
            started = time.monotonic()
            while time.monotonic() - started < 120.0:
                if child.poll() is not None:
                    detail = _tail_log(log_path)
                    raise RuntimeError(
                        f"底模 {spec.name} 推理进程启动失败（退出码 {child.returncode}）"
                        + (f"：{detail}" if detail else f"，详见 {log_path}")
                    )
                state = self.adapter.status()
                if state.get("available"):
                    with self._lock:
                        self._active_id = spec.id
                        self._switch_error = None
                        self._target_id = None
                        self._switching = False
                    return
                time.sleep(0.5)
            raise RuntimeError(f"底模 {spec.name} 推理服务启动超时（120 秒），详见 {log_path}")
        except Exception as exc:
            with self._lock:
                self._switch_error = str(exc)
                self._target_id = None
                self._switching = False

    def ensure_started(self, model_id: str | None = None) -> dict:
        if not self.enabled:
            return self.snapshot()
        with self._lock:
            if self._switching:
                return self.snapshot()
            if self._child is not None and self._child.poll() is None:
                return self.snapshot()
            host, port = self._host_port()
            if _port_open(host, port, timeout=0.3):
                return self.snapshot()
            spec = self.settings.resolve_base_model(model_id or self._active_id)
            if spec is None:
                self._switch_error = "未配置可用的托管底模"
                return self.snapshot()
            problems = base_model_problems(spec)
            if problems:
                self._switch_error = "；".join(problems)
                return self.snapshot()
            self._switching = True
            self._target_id = spec.id
            self._switch_error = None
            thread = threading.Thread(target=self._run_transition, args=(spec,), daemon=True)
            self._thread = thread
            thread.start()
        return self.snapshot()

    def begin_switch(self, spec: BaseModelSpec) -> dict:
        if self.settings.mode == "fake":
            with self._lock:
                self._active_id = spec.id
                self._target_id = None
                self._switching = False
                self._switch_error = None
            return self.snapshot()
        with self._lock:
            self._switching = True
            self._target_id = spec.id
            self._switch_error = None
            thread = threading.Thread(target=self._run_transition, args=(spec,), daemon=True)
            self._thread = thread
            thread.start()
        return self.snapshot()

    def stop(self, *, wait_idle_seconds: float = 0.0) -> None:
        if wait_idle_seconds > 0 and self.owns_process():
            deadline = time.monotonic() + wait_idle_seconds
            while self.owns_process() and time.monotonic() < deadline:
                try:
                    state = self.adapter.status()
                    runtime = (state.get("capabilities") or {}).get("runtime") or {}
                    if not runtime.get("busy") and not runtime.get("loading"):
                        break
                except Exception:
                    break
                time.sleep(0.5)
        with self._lock:
            self._stop_owned_locked()
            self._switching = False
            self._target_id = None
