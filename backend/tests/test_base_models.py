import base64
import importlib.util
import io
import json
from pathlib import Path
import struct
import wave

from fastapi import FastAPI
import httpx
import pytest
from fastapi.testclient import TestClient

from irodori_workbench.app import create_app
from irodori_workbench.catalog import lora_catalog
from irodori_workbench.inference import FakeInferenceAdapter, IrodoriInferenceAdapter
from irodori_workbench.inference_process import ManagedInferenceSupervisor
from irodori_workbench.settings import load_settings


def write_fake_safetensors(path: Path, tensors: dict[str, list[int]]) -> None:
    header = {}
    offset = 0
    for name, shape in tensors.items():
        header[name] = {"dtype": "F32", "shape": shape, "data_offsets": [offset, offset]}
    raw = json.dumps(header).encode("utf-8")
    path.write_bytes(struct.pack("<Q", len(raw)) + raw)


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
        assert st["base_models"]["active_variant"] == "v5-small"


def test_v4_small_and_v4_large_variant_detection_and_lora_isolation(tmp_path, monkeypatch):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        '[workbench]\nmode="fake"\n'
        '[inference]\nlaunch_mode="managed"\ndefault_model="v4.1-small"\n'
        '[[inference.models]]\nid="v4.1-small"\nname="Irodori v4.1-Small"\nfamily="v4"\n'
        'checkpoint="models--Aratako--Irodori-TTS-v4.1-Small/model.safetensors"\n'
        '[[inference.models]]\nid="v4-large"\nname="Irodori v4-Large"\nfamily="v4"\n'
        'checkpoint="models--Aratako--Irodori-TTS-v4-Large/model.safetensors"\n'
        '[[inference.models]]\nid="v5-small"\nname="Irodori v5-Small"\nfamily="v5"\n'
        'checkpoint="models--Aratako--Irodori-TTS-v5-Small/model.safetensors"\n',
        encoding="utf-8",
    )
    settings = load_settings(cfg, environ={})
    assert [(m.id, m.family, m.variant) for m in settings.base_models()] == [
        ("v4.1-small", "v4", "v4-small"),
        ("v4-large", "v4", "v4-large"),
        ("v5-small", "v5", "v5-small"),
    ]

    bad_variant = tmp_path / "bad_variant.toml"
    bad_variant.write_text(
        '[inference]\n[[inference.models]]\nid="x"\nfamily="v4"\nvariant="v5-small"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="variant"):
        load_settings(bad_variant, environ={})

    # Verify live checkpoint overrides stale remembered selection in snapshot()
    sup = ManagedInferenceSupervisor(settings, tmp_path / "data", FakeInferenceAdapter(), enabled=False)
    sup.set_initial_model("v4.1-small")
    large_ckpt = str(settings.base_models()[1].checkpoint)
    snap = sup.snapshot({
        "available": True,
        "kind": "irodori",
        "capabilities": {
            "protocol_version": 1,
            "model_family": "v4",
            "runtime": {"loaded": True, "loading": False, "busy": False, "checkpoint": large_ckpt},
        },
    })
    assert snap["active_id"] == "v4-large"
    assert snap["active_name"] == "Irodori v4-Large"
    assert snap["active_variant"] == "v4-large"
    assert snap["active_checkpoint"] == large_ckpt

    # Verify LoRA catalog distinguishes v4-small vs v4-large via metadata, safetensors dims, and v4-large/ bucket
    root = tmp_path / "loras"
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps({"works": [["Work Alpha", [["speaker_a", "角色A"], ["speaker_b", "角色B"]]]], "work_dirs": {"alpha": "Work Alpha"}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("IRODORI_VOICE_PROFILE", str(profile))
    monkeypatch.setenv("IRODORI_LORA_DIR", str(root))

    small_meta = root / "v4" / "alpha" / "speaker_a" / "checkpoint_final"
    small_meta.mkdir(parents=True)
    (small_meta / "adapter_config.json").write_text(json.dumps({"target_modules": ["wq", "wk_caption"]}), encoding="utf-8")
    (small_meta / "adapter_model.safetensors").write_bytes(b"")
    (small_meta / "irodori_lora_metadata.json").write_text(
        json.dumps({"base_init": {"checkpoint_path": "D:/models/Irodori-TTS-v4.1-Small/model.safetensors"}}),
        encoding="utf-8",
    )

    large_bucket = root / "v4-large" / "alpha" / "speaker_a" / "checkpoint_final"
    large_bucket.mkdir(parents=True)
    (large_bucket / "adapter_config.json").write_text(json.dumps({"target_modules": ["wq", "wk_caption"]}), encoding="utf-8")
    (large_bucket / "adapter_model.safetensors").write_bytes(b"")

    large_dims = root / "v4" / "alpha" / "speaker_b" / "checkpoint_final"
    large_dims.mkdir(parents=True)
    (large_dims / "adapter_config.json").write_text(json.dumps({"target_modules": ["wq", "wk_caption"]}), encoding="utf-8")
    write_fake_safetensors(
        large_dims / "adapter_model.safetensors",
        {
            "base_model.model.blocks.0.attention.wq.lora_A.weight": [16, 2048],
            "base_model.model.blocks.18.attention.wq.lora_B.weight": [2048, 16],
        },
    )

    small_dims = root / "v4" / "alpha" / "speaker_c" / "checkpoint_final"
    small_dims.mkdir(parents=True)
    (small_dims / "adapter_config.json").write_text(json.dumps({"target_modules": ["wq", "wk_caption"]}), encoding="utf-8")
    write_fake_safetensors(
        small_dims / "adapter_model.safetensors",
        {"base_model.model.blocks.0.attention.wq.lora_A.weight": [16, 1280]},
    )

    by_run = {item["run_id"]: item for item in lora_catalog(tmp_path / "empty.json")}
    assert by_run["v4/alpha/speaker_a"]["model_variant"] == "v4-small"
    assert by_run["v4-large/alpha/speaker_a"]["model_variant"] == "v4-large"
    assert by_run["v4-large/alpha/speaker_a"]["work"] == "Work Alpha"
    assert by_run["v4-large/alpha/speaker_a"]["family"] == "speaker_a"
    assert by_run["v4-large/alpha/speaker_a"]["run_label"] == "v4-Large"
    assert by_run["v4/alpha/speaker_b"]["model_variant"] == "v4-large"
    assert by_run["v4/alpha/speaker_b"]["run_label"] == "v4-Large"
    assert by_run["v4/alpha/speaker_c"]["model_variant"] == "v4-small"


def test_v4_large_adapter_rejects_v4_small_lora_and_stamps_variant(tmp_path):
    caps_state = {
        "protocol_version": 1,
        "model_family": "v4",
        "model_variant": "v4-large",
        "model_id": "v4-large",
        "model_name": "Irodori v4-Large",
        "multi_reference": True,
        "managed_synthesis": True,
        "model": "irodori-tts",
        "defaults": {"max_ref_seconds": 120.0},
        "runtime": {"loaded": True, "loading": False, "busy": False},
    }

    def respond(request):
        if request.method == "GET":
            return httpx.Response(200, json=caps_state)
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "audio_base64": base64.b64encode(wav_bytes()).decode(),
                "metadata": {
                    "sample_rate": 24000,
                    "used_seed": 42,
                    "effective_config": {"ref_wavs": body["irodori"].get("ref_wavs") or [], "seed": 42},
                },
            },
        )

    adapter = IrodoriInferenceAdapter(transport=httpx.MockTransport(respond))
    with pytest.raises(ValueError, match="v4-Small.*v4-Large"):
        adapter.synthesize(
            tmp_path / "mismatch.wav",
            {
                "text": "テスト",
                "caption": "",
                "reference_paths": [],
                "lora_path": "D:/loras/v4/demo/checkpoint_final",
                "lora_family": "v4",
                "lora_variant": "v4-small",
                "parameters": {},
            },
        )

    # Legacy v4 LoRA without explicit variant must also be blocked on v4-Large
    with pytest.raises(ValueError, match="v4-Large"):
        adapter.synthesize(
            tmp_path / "legacy_v4_on_large.wav",
            {
                "text": "テスト",
                "caption": "",
                "reference_paths": [],
                "lora_path": "D:/loras/v4/legacy/checkpoint_final",
                "lora_family": "v4",
                "lora_variant": None,
                "parameters": {},
            },
        )

    meta = adapter.synthesize(
        tmp_path / "ok_large.wav",
        {
            "text": "テスト",
            "caption": "",
            "reference_paths": [],
            "lora_path": "D:/loras/v4-large/demo/checkpoint_final",
            "lora_family": "v4",
            "lora_variant": "v4-large",
            "parameters": {},
        },
    )
    assert meta["effective_config"]["model_variant"] == "v4-large"
    assert meta["effective_config"]["model_id"] == "v4-large"

    # Conversely, v4-small runtime rejects v4-large LoRA
    caps_state["model_variant"] = "v4-small"
    caps_state["model_id"] = "v4.1-small"
    with pytest.raises(ValueError, match="v4-Large.*v4-Small"):
        adapter.synthesize(
            tmp_path / "large_on_small.wav",
            {
                "text": "テスト",
                "caption": "",
                "reference_paths": [],
                "lora_path": "D:/loras/v4-large/demo/checkpoint_final",
                "lora_family": "v4",
                "lora_variant": "v4-large",
                "parameters": {},
            },
        )
    adapter.close()


def test_run_inference_identity_middleware_enriches_capabilities(tmp_path):
    script = Path(__file__).resolve().parents[2] / "scripts" / "run_inference.py"
    spec = importlib.util.spec_from_file_location("run_inference_test_mod", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    dummy = FastAPI()

    @dummy.get("/v1/irodori/capabilities")
    def caps():
        return {
            "protocol_version": 1,
            "multi_reference": True,
            "managed_synthesis": True,
            "model": "irodori-tts",
            "defaults": {"max_ref_seconds": None},
            "runtime": {"loaded": False, "loading": False, "busy": False},
        }

    ckpt = tmp_path / "models--Aratako--Irodori-TTS-v4-Large" / "model.safetensors"
    mod._attach_capabilities_identity(
        dummy,
        checkpoint_path=ckpt,
        model_family="v4",
        model_variant="v4-large",
        model_id="v4-large",
        model_name="Irodori v4-Large",
    )
    with TestClient(dummy) as client:
        data = client.get("/v1/irodori/capabilities").json()
        assert data["model_family"] == "v4"
        assert data["model_variant"] == "v4-large"
        assert data["model_id"] == "v4-large"
        assert data["model_name"] == "Irodori v4-Large"
        assert data["runtime"]["checkpoint"] == str(ckpt)
