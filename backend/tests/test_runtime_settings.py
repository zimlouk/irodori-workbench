import subprocess

import httpx
import pytest
from fastapi.testclient import TestClient

from irodori_workbench.app import create_app
from irodori_workbench.inference import FakeInferenceAdapter, IrodoriInferenceAdapter
from irodori_workbench.inference_process import ManagedInferenceSupervisor
from irodori_workbench.settings import BaseModelSpec, load_settings


def _caps(*, empty_cache_interval=10, include_interval=True, model_family="v5"):
    runtime = {"loaded": True, "loading": False, "busy": False}
    if include_interval:
        runtime["empty_cache_interval"] = empty_cache_interval
    return {
        "protocol_version": 1,
        "model_family": model_family,
        "multi_reference": True,
        "managed_synthesis": True,
        "model": "irodori-tts",
        "defaults": {"max_ref_seconds": 120.0},
        "runtime": runtime,
    }


def _write_config(tmp_path, *, launch_mode="managed"):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[workbench]\nmode="irodori"\n'
        f'[inference]\nlaunch_mode="{launch_mode}"\nurl="http://127.0.0.1:8998"\n',
        encoding="utf-8",
    )
    return cfg


def test_runtime_settings_default_and_persistence(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[workbench]\nmode="fake"\n[inference]\nlaunch_mode="managed"\n', encoding="utf-8")
    monkeypatch.setenv("IRODORI_WORKBENCH_CONFIG", str(cfg))
    data_dir = tmp_path / "data"

    with TestClient(create_app(data_dir, FakeInferenceAdapter(), tmp_path / "missing.json")) as client:
        st = client.get("/api/v1/status").json()
        assert st["runtime_settings"]["empty_cache_interval"] == 10
        assert st["runtime_settings"]["supports_live_update"] is False
        assert st["runtime_settings"]["applied_live"] is False
        assert client.app.state.inference_supervisor.empty_cache_interval == 10

        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 2})
        assert res.status_code == 200
        body = res.json()
        assert body["empty_cache_interval"] == 2
        assert body["applied_live"] is False
        assert "已保存" in body["message"]
        assert client.app.state.inference_supervisor.empty_cache_interval == 2

    with TestClient(create_app(data_dir, FakeInferenceAdapter(), tmp_path / "missing.json")) as client:
        assert client.get("/api/v1/runtime-settings").json()["empty_cache_interval"] == 2
        assert client.get("/api/v1/status").json()["runtime_settings"]["empty_cache_interval"] == 2
        assert client.app.state.inference_supervisor.empty_cache_interval == 2


@pytest.mark.parametrize("bad_value", [-1, 1001, 1.5, "10", True, False, None])
def test_runtime_settings_rejects_invalid_values(tmp_path, bad_value):
    with TestClient(create_app(tmp_path, FakeInferenceAdapter(), tmp_path / "missing.json")) as client:
        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": bad_value})
        assert res.status_code == 422
        assert client.get("/api/v1/runtime-settings").json()["empty_cache_interval"] == 10


def test_runtime_settings_rejects_unknown_fields(tmp_path):
    with TestClient(create_app(tmp_path, FakeInferenceAdapter(), tmp_path / "missing.json")) as client:
        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 1, "extra": 2})
        assert res.status_code == 422


def test_spawn_spec_injects_and_overrides_empty_cache_interval(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[workbench]\nmode="irodori"\n[inference]\nlaunch_mode="managed"\n', encoding="utf-8")
    settings = load_settings(cfg, environ={})
    supervisor = ManagedInferenceSupervisor(settings, tmp_path / "data", FakeInferenceAdapter(), enabled=True)
    supervisor.set_empty_cache_interval(2)

    captured = {}

    class DummyPopen:
        def __init__(self, args, cwd=None, env=None, **kwargs):
            captured["args"] = args
            captured["env"] = env
            self.pid = 4321
            self.stdout = None

        def poll(self):
            return None

    monkeypatch.setenv("IRODORI_EMPTY_CACHE_INTERVAL", "999")
    monkeypatch.setattr(subprocess, "Popen", DummyPopen)

    spec_v5 = BaseModelSpec(
        id="v5-small", name="v5", family="v5",
        server_dir=tmp_path, runtime_python=tmp_path / "py.exe",
        runtime_dir=None, model_home=None, checkpoint=None, codec=None,
        dependency_site_packages=None, env_file=None,
    )
    supervisor._spawn_spec(spec_v5)
    assert captured["env"]["IRODORI_EMPTY_CACHE_INTERVAL"] == "2"

    # Also explicitly injected for v4 so switching never leaks stale env values
    supervisor.set_empty_cache_interval(0)
    spec_v4 = BaseModelSpec(
        id="v4-small", name="v4", family="v4",
        server_dir=tmp_path, runtime_python=tmp_path / "py.exe",
        runtime_dir=None, model_home=None, checkpoint=None, codec=None,
        dependency_site_packages=None, env_file=None,
    )
    supervisor._spawn_spec(spec_v4)
    assert captured["env"]["IRODORI_EMPTY_CACHE_INTERVAL"] == "0"


def test_runtime_settings_live_update_managed_and_external(tmp_path, monkeypatch):
    state = {"interval": 10}
    patch_calls = []

    def respond(request):
        if request.method == "GET" and request.url.path == "/v1/irodori/capabilities":
            return httpx.Response(200, json=_caps(empty_cache_interval=state["interval"]))
        if request.method == "PATCH" and request.url.path == "/v1/irodori/runtime":
            import json
            payload = json.loads(request.content)
            patch_calls.append(payload)
            state["interval"] = payload["empty_cache_interval"]
            return httpx.Response(
                200,
                json={
                    "empty_cache_interval": state["interval"],
                    "runtime": {"loaded": True, "loading": False, "busy": False, "empty_cache_interval": state["interval"]},
                },
            )
        return httpx.Response(404)

    monkeypatch.setenv("IRODORI_WORKBENCH_CONFIG", str(_write_config(tmp_path, launch_mode="managed")))
    adapter = IrodoriInferenceAdapter(base_url="http://127.0.0.1:8998", transport=httpx.MockTransport(respond))
    with TestClient(create_app(tmp_path / "data_managed", adapter, tmp_path / "missing.json")) as client:
        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 1})
        assert res.status_code == 200
        body = res.json()
        assert body["empty_cache_interval"] == 1
        assert body["live_empty_cache_interval"] == 1
        assert body["supports_live_update"] is True
        assert body["applied_live"] is True
        assert "已实时生效" in body["message"]
        assert patch_calls == [{"empty_cache_interval": 1}]
        st = client.get("/api/v1/status").json()
        assert st["runtime_settings"]["live_empty_cache_interval"] == 1
        assert st["runtime_settings"]["applied_live"] is True

    monkeypatch.setenv("IRODORI_WORKBENCH_CONFIG", str(_write_config(tmp_path, launch_mode="external")))
    adapter_ext = IrodoriInferenceAdapter(base_url="http://127.0.0.1:8998", transport=httpx.MockTransport(respond))
    with TestClient(create_app(tmp_path / "data_external", adapter_ext, tmp_path / "missing.json")) as client:
        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 0})
        assert res.status_code == 200
        body = res.json()
        assert body["empty_cache_interval"] == 0
        assert body["live_empty_cache_interval"] == 0
        assert body["applied_live"] is True
        assert "外部模式" in body["message"]


@pytest.mark.parametrize("status_code", [404, 405, 501])
def test_runtime_settings_graceful_degrade_on_unsupported_patch(tmp_path, monkeypatch, status_code):
    def respond(request):
        if request.method == "GET" and request.url.path == "/v1/irodori/capabilities":
            return httpx.Response(200, json=_caps(empty_cache_interval=10, include_interval=True))
        if request.method == "PATCH" and request.url.path == "/v1/irodori/runtime":
            return httpx.Response(status_code, json={"detail": "not found"})
        return httpx.Response(404)

    monkeypatch.setenv("IRODORI_WORKBENCH_CONFIG", str(_write_config(tmp_path, launch_mode="managed")))
    adapter = IrodoriInferenceAdapter(base_url="http://127.0.0.1:8998", transport=httpx.MockTransport(respond))
    with TestClient(create_app(tmp_path / "data", adapter, tmp_path / "missing.json")) as client:
        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 2})
        assert res.status_code == 200
        body = res.json()
        assert body["empty_cache_interval"] == 2
        assert body["supports_live_update"] is False
        assert body["applied_live"] is False
        assert "不支持运行时热更新" in body["message"]
        assert "已保存" in body["message"]


def test_runtime_settings_graceful_degrade_on_v4_server_without_capability(tmp_path, monkeypatch):
    patch_seen = False

    def respond(request):
        nonlocal patch_seen
        if request.method == "PATCH":
            patch_seen = True
        return httpx.Response(200, json=_caps(include_interval=False, model_family="v4"))

    monkeypatch.setenv("IRODORI_WORKBENCH_CONFIG", str(_write_config(tmp_path, launch_mode="managed")))
    adapter = IrodoriInferenceAdapter(base_url="http://127.0.0.1:8998", transport=httpx.MockTransport(respond))
    with TestClient(create_app(tmp_path / "data", adapter, tmp_path / "missing.json")) as client:
        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 1})
        assert res.status_code == 200
        body = res.json()
        assert body["empty_cache_interval"] == 1
        assert body["supports_live_update"] is False
        assert body["applied_live"] is False
        assert body["live_empty_cache_interval"] is None
        assert "不支持运行时热更新" in body["message"]
        assert patch_seen is False


def test_runtime_settings_offline_and_switching_graceful_degrade(tmp_path, monkeypatch):
    def offline(_request):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setenv("IRODORI_WORKBENCH_CONFIG", str(_write_config(tmp_path, launch_mode="managed")))
    adapter = IrodoriInferenceAdapter(base_url="http://127.0.0.1:8998", transport=httpx.MockTransport(offline))
    with TestClient(create_app(tmp_path / "data", adapter, tmp_path / "missing.json")) as client:
        res = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 2})
        assert res.status_code == 200
        body = res.json()
        assert body["empty_cache_interval"] == 2
        assert body["applied_live"] is False
        assert "未启动" in body["message"]

        client.app.state.inference_supervisor._switching = True
        res_sw = client.patch("/api/v1/runtime-settings", json={"empty_cache_interval": 0})
        assert res_sw.status_code == 200
        assert res_sw.json()["empty_cache_interval"] == 0
        assert res_sw.json()["applied_live"] is False
        assert "切换" in res_sw.json()["message"]
