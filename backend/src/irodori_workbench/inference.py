"""P0 adapter: produces an audible test tone, never synthetic speech."""
import math
import struct
import wave
import base64
import os
import io
import httpx
from pathlib import Path
from .settings import infer_model_variant, load_settings, normalize_variant, variant_label, variants_compatible


class FakeInferenceAdapter:
    kind = "fake"

    def status(self) -> dict:
        return {"available": True, "kind": self.kind}

    def synthesize(self, output: Path, config: dict | None = None) -> dict:
        temporary = output.with_suffix(".tmp")
        rate = 24000
        # A short quiet tone is unmistakably a diagnostic, not model speech.
        samples = (int(1800 * math.sin(2 * math.pi * 440 * i / rate)
                       * min(1, i / 240, (rate // 2 - i) / 240))
                   for i in range(rate // 2))
        with wave.open(str(temporary), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(b"".join(struct.pack("<h", value) for value in samples))
        temporary.replace(output)
        return {"sample_rate": rate, "audio_seconds": 0.5, "messages": ["测试音，不是真实语音"]}


class InferenceUncertain(RuntimeError):
    """Transport ended without proving that the GPU request ended; never auto retry."""


class RuntimeUpdateUnsupported(RuntimeError):
    """Inference server does not implement runtime hot-update endpoints."""


class IrodoriInferenceAdapter:
    kind = "irodori"

    def __init__(self, base_url: str | None = None, api_key: str | None = None, transport=None):
        settings = load_settings()
        self.base_url = (base_url or settings.server_url).rstrip("/")
        api_key = api_key if api_key is not None else settings.api_key
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.client = httpx.Client(base_url=self.base_url, headers=headers, transport=transport,
                                   trust_env=False, timeout=httpx.Timeout(900, connect=5))

    def close(self):
        self.client.close()

    def capabilities(self) -> dict:
        response = self.client.get("/v1/irodori/capabilities", timeout=5)
        response.raise_for_status()
        data = response.json()
        if data.get("protocol_version") != 1 or not data.get("multi_reference") or not data.get("managed_synthesis"):
            raise RuntimeError("推理服务缺少 P1 多参考协议，请应用 Server 补丁并重启")
        return data

    def status(self) -> dict:
        try:
            return {"available": True, "kind": self.kind, "capabilities": self.capabilities()}
        except Exception as exc:
            return {"available": False, "kind": self.kind, "error": str(exc)}

    def update_runtime(self, *, empty_cache_interval: int) -> dict:
        response = self.client.patch(
            "/v1/irodori/runtime",
            json={"empty_cache_interval": empty_cache_interval},
            timeout=5,
        )
        if response.status_code in {404, 405, 501}:
            raise RuntimeUpdateUnsupported(
                f"推理服务不支持运行时热更新接口 (HTTP {response.status_code})"
            )
        if response.is_error:
            try:
                error = response.json()
            except ValueError:
                error = response.text[:500]
            raise RuntimeError(f"推理服务更新运行参数失败 ({response.status_code}): {error}")
        return response.json()

    def synthesize(self, output: Path, config: dict) -> dict:
        capabilities = self.capabilities()
        model_family = capabilities.get("model_family") or "v4"
        live_checkpoint = (capabilities.get("runtime") or {}).get("checkpoint")
        model_variant = normalize_variant(capabilities.get("model_variant"))
        if not model_variant and isinstance(live_checkpoint, str) and live_checkpoint.strip():
            model_variant = infer_model_variant(model_family, Path(live_checkpoint))
        if not model_variant:
            cfg_variant = normalize_variant(config.get("base_model_variant"))
            if cfg_variant and (cfg_variant.startswith(model_family) or cfg_variant == model_family):
                model_variant = cfg_variant
        if not model_variant:
            model_variant = model_family
        lora_path = config.get("lora_path")
        lora_family = config.get("lora_family")
        lora_variant = config.get("lora_variant")
        if lora_path and not variants_compatible(lora_variant, model_variant, lora_family, model_family):
            raise ValueError(
                f"所选 LoRA 属于 {variant_label(lora_variant, lora_family)}，与当前激活的 "
                f"{variant_label(model_variant, model_family)} 底模不兼容；"
                "请切换匹配的底模，或将 LoRA 设为“基础模型（不加载 LoRA）”。"
            )
        # Optional unset UI fields must not mask options frozen from compatible API calls.
        options = {**config.get('runtime_options', {}),
                   **{key: value for key, value in config['parameters'].items()
                      if value is not None or key in {'seed', 'max_ref_seconds'}}}
        ref_paths = list(config.get("reference_paths") or [])
        if model_family == "v5":
            for removed in ("caption", "cfg_scale_caption", "max_caption_len", "cfg_scale"):
                options.pop(removed, None)
            if options.get("cfg_guidance_mode") == "joint":
                raise ValueError("v5 底模不支持 cfg_guidance_mode='joint'，请改为 independent 或 alternating")
            voice_caption = (config.get("voice_caption") or "").strip() or None
            style_caption = (config.get("style_caption") or "").strip() or None
            if voice_caption and ref_paths:
                raise ValueError("v5 模式下 Voice Caption（音色设计）与参考音频不能同时使用，请清空其中一项")
            options.pop("ref_wavs", None)
            options.pop("no_ref", None)
            if ref_paths:
                options["ref_wavs"] = ref_paths
            else:
                options["no_ref"] = True
            if voice_caption:
                options["voice_caption"] = voice_caption
            else:
                options.pop("voice_caption", None)
            if style_caption:
                options["style_caption"] = style_caption
            else:
                options.pop("style_caption", None)
            options.update(lora_adapter=lora_path or "none", chunking_enabled=False)
        else:
            for v5_only in ("voice_caption", "style_caption", "cfg_scale_voice", "cfg_scale_style",
                            "cfg_scale_tag", "cfg_min_t_voice", "cfg_min_t_style", "cfg_min_t_tag",
                            "speaker_uncond_mode", "max_voice_len", "max_style_len"):
                options.pop(v5_only, None)
            options.update(ref_wavs=ref_paths, no_ref=not ref_paths,
                           lora_adapter=lora_path or "none", caption=config.get("caption") or None,
                           chunking_enabled=False)
        options.setdefault('num_candidates', 1)
        payload = {"model": capabilities["model"], "input": config["text"],
                   "voice": "none", "response_format": "wav", "speed": config.get('speed', 1), "irodori": options}
        try:
            response = self.client.post("/v1/irodori/synthesize", json=payload)
        except httpx.TransportError as exc:
            raise InferenceUncertain("推理连接中断，当前段可能仍在 GPU 执行；不自动重试") from exc
        if response.is_error:
            try:
                error = response.json()
            except ValueError:
                error = response.text[:500]
            raise RuntimeError(f"推理服务错误 ({response.status_code}): {error}")
        body = response.json()
        audio = base64.b64decode(body["audio_base64"], validate=True)
        metadata = body["metadata"]
        with wave.open(io.BytesIO(audio)) as wav:
            if wav.getframerate() != metadata["sample_rate"] or wav.getnframes() <= 0:
                raise ValueError("推理服务返回无效音频或不匹配的采样率")
        effective = metadata["effective_config"]
        if (effective.get("ref_wavs") or []) != ref_paths:
            raise ValueError("推理服务未保留有序参考列表，拒绝接收结果")
        # Frontend must not lose random 63-bit seeds to JavaScript number precision.
        metadata["used_seed"] = str(metadata["used_seed"])
        effective["seed"] = str(effective["seed"])
        effective.setdefault("model_family", model_family)
        effective.setdefault("model_variant", model_variant)
        if capabilities.get("model_id") or config.get("base_model_id"):
            effective.setdefault("model_id", capabilities.get("model_id") or config.get("base_model_id"))
        if capabilities.get("model_name") or config.get("base_model_name"):
            effective.setdefault("model_name", capabilities.get("model_name") or config.get("base_model_name"))
        temporary = output.with_suffix(".tmp")
        temporary.write_bytes(audio)
        temporary.replace(output)
        return metadata

