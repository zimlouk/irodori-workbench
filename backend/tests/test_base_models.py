import base64
import io
import json
import wave

import httpx
import pytest
from fastapi.testclient import TestClient

from irodori_workbench.app import create_app
from irodori_workbench.catalog import lora_catalog
from irodori_workbench.inference import FakeInferenceAdapter, IrodoriInferenceAdapter
from irodori_workbench.settings import load_settings


def wav_bytes():
    data = io.BytesIO()
    with wave.open(data, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(24000)
        wav.writeframes(b"\0\0" * 2400)
    return data.getvalue()


def v5_caps():
    return {
        "protocol_version": 1,
        "model_family": "v5",
        "multi_reference": True,
        "managed_synthesis": True,
        "model": "irodori-tts",
        "defaults": {"max_ref_seconds": 120.0},
        "runtime": {"loaded": True, "loading": False, "busy": False},
    }


def test_multi_base_model_settings_parse_and_validate(tmp_path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[workbench]\nmode="fake"\n'
        '[inference]\nlaunch_mode="managed"\ndefault_model="v5-small"\n'
        'python="py.exe"\nmodel_home="model"\n'
        '[[inference.models]]\nid="v4-small"\nname="v4.1"\nfamily="v4"\ncheckpoint="v4.safetensors"\n'
        '[[inference.models]]\nid="v5-small"\nname="v5"\nfamily="v5"\ncheckpoint="v5.safetensors"\n',
        encoding="utf-8",
    )
    settings = load_settings(cfg, environ={})
    models = settings.base_models()
    assert [m.id for m in models] == ["v4-small", "v5-small"]
    assert [m.family for m in models] == ["v4", "v5"]
    assert settings.resolve_base_model().id == "v5-small"
    assert models[1].runtime_python == (tmp_path / "py.exe").resolve()
    assert models[1].checkpoint == (tmp_path / "v5.safetensors").resolve()

    bad = tmp_path / "bad.toml"
    bad.write_text(
        '[inference]\n[[inference.models]]\nid="x"\nfamily="v6"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_settings(bad, environ={})


def test_lora_catalog_detects_v4_and_v5_families(tmp_path, monkeypatch):
    root = tmp_path / "loras"
    v4_cp = root / "alice_v4" / "checkpoint_final"
    v5_cp = root / "bob_v5" / "checkpoint_final"
    v5_custom = root / "custom_run" / "checkpoint_final"
    for cp, targets in [
        (v4_cp, ["wq", "wk_caption", "wv_caption"]),
        (v5_cp, ["wq", "wk_voice", "wk_style"]),
        (v5_custom, ["wq", "wv_latent"]),
    ]:
        cp.mkdir(parents=True)
        (cp / "adapter_config.json").write_text(json.dumps({"target_modules": targets}), encoding="utf-8")
        (cp / "adapter_model.safetensors").write_bytes(b"")
    monkeypatch.setenv("IRODORI_LORA_DIR", str(root))
    items = {item["family"]: item for item in lora_catalog(tmp_path / "empty.json")}
    assert items["alice"]["model_family"] == "v4"
    assert items["bob"]["model_family"] == "v5"
    assert items["custom_run"]["model_family"] == "v5"


def test_v5_adapter_payload_and_guards(tmp_path):
    seen = []

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json=v5_caps())
        body = json.loads(request.content)
        seen.append(body)
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(wav_bytes()).decode(),
                "metadata": {
                    "sample_rate": 24000,
                    "used_seed": 123,
                    "effective_config": {
                        "ref_wavs": body["irodori"].get("ref_wavs") or [],
                        "seed": 123,
                    },
                },
            },
        )

    adapter = IrodoriInferenceAdapter(transport=httpx.MockTransport(respond))
    # Voice design without ref wav: must omit ref_wavs, send no_ref=True, strip v4-only keys.
    adapter.synthesize(
        tmp_path / "v5_voice.wav",
        {
            "text": "こんにちは、<whisper>テスト</whisper>",
            "caption": "legacy v4 caption should not be sent",
            "voice_caption": "明るい女性の声",
            "style_caption": "穏やかな語り口",
            "reference_paths": [],
            "lora_path": None,
            "lora_family": None,
            "parameters": {
                "num_steps": 40,
                "seed": None,
                "max_ref_seconds": None,
                "cfg_scale_caption": 2.0,
                "cfg_scale": 3.0,
                "cfg_scale_voice": 3.5,
                "cfg_scale_style": 4.5,
                "cfg_scale_tag": 5.0,
            },
        },
    )
    irodori = seen[-1]["irodori"]
    assert irodori["no_ref"] is True
    assert "ref_wavs" not in irodori
    assert irodori["voice_caption"] == "明るい女性の声"
    assert irodori["style_caption"] == "穏やかな語り口"
    assert irodori["cfg_scale_voice"] == 3.5
    assert irodori["cfg_scale_style"] == 4.5
    assert "caption" not in irodori
    assert "cfg_scale_caption" not in irodori
    assert "cfg_scale" not in irodori

    # Mutual exclusion: voice_caption + ref_wavs rejected.
    with pytest.raises(ValueError, match="Voice Caption"):
        adapter.synthesize(
            tmp_path / "conflict.wav",
            {
                "text": "test",
                "voice_caption": "若い声",
                "style_caption": "",
                "reference_paths": ["a.wav"],
                "lora_path": None,
                "parameters": {},
            },
        )

    # Incompatible v4 LoRA rejected on v5 runtime.
    with pytest.raises(ValueError, match="不兼容"):
        adapter.synthesize(
            tmp_path / "bad_lora.wav",
            {
                "text": "test",
                "voice_caption": "",
                "style_caption": "",
                "reference_paths": [],
                "lora_path": "D:/loras/demo_v4/checkpoint_final",
                "lora_family": "v4",
                "parameters": {},
            },
        )
    adapter.close()


def test_base_model_select_persists_and_blocks_during_switch(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[workbench]\nmode="fake"\n'
        '[inference]\nlaunch_mode="managed"\ndefault_model="v4.1-small"\n'
        '[[inference.models]]\nid="v4.1-small"\nname="Irodori v4.1-Small"\nfamily="v4"\n'
        '[[inference.models]]\nid="v5-small"\nname="Irodori v5-Small"\nfamily="v5"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("IRODORI_WORKBENCH_CONFIG", str(cfg))
    data_dir = tmp_path / "data"
    with TestClient(create_app(data_dir, FakeInferenceAdapter(), tmp_path / "missing.json")) as client:
        st = client.get("/api/v1/status").json()
        assert st["base_models"]["active_id"] == "v4.1-small"
        assert st["base_models"]["active_family"] == "v4"
        res = client.post("/api/v1/base-models/select", json={"model_id": "v5-small"})
        assert res.status_code == 200
        assert res.json()["active_id"] == "v5-small"
        assert res.json()["active_family"] == "v5"
        # v5 voice_caption & style_caption roundtrip through batch and preset
        preset = client.post(
            "/api/v1/presets",
            json={
                "voice_name": "测试角色",
                "name": "v5模板",
                "config": {
                    "voice_caption": "澄んだ女性の声",
                    "style_caption": "ささやくように",
                    "parameters": {"cfg_scale_style": 4.5, "cfg_scale_tag": 5.5},
                },
            },
        )
        assert preset.status_code == 201, preset.text
        assert preset.json()["config"]["voice_caption"] == "澄んだ女性の声"
        assert preset.json()["config"]["style_caption"] == "ささやくように"
        # Simulate switching lock blocking generation
        client.app.state.inference_supervisor._switching = True
        batch = client.post("/api/v1/batches", json={"source": "测试台词"}).json()
        blocked = client.post(f"/api/v1/batches/{batch['id']}/generate", json={"revision": batch["revision"]})
        assert blocked.status_code == 409
        client.app.state.inference_supervisor._switching = False

    # Persisted selection survives restart
    with TestClient(create_app(data_dir, FakeInferenceAdapter(), tmp_path / "missing.json")) as client:
        st = client.get("/api/v1/status").json()
        assert st["base_models"]["active_id"] == "v5-small"
        assert st["base_models"]["active_family"] == "v5"
