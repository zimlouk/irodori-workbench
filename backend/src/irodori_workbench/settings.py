"""Shared, stdlib-only installation settings. Business preferences stay in SQLite."""
from dataclasses import dataclass, field
import os
import json
from pathlib import Path
import tomllib
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class BaseModelSpec:
    id: str
    name: str
    family: str
    server_dir: Path | None
    runtime_python: Path | None
    runtime_dir: Path | None
    model_home: Path | None
    checkpoint: Path | None
    codec: Path | None
    dependency_site_packages: Path | None
    env_file: Path | None


@dataclass(frozen=True)
class Settings:
    root: Path
    config_file: Path
    mode: str
    port: int
    dev_port: int
    data_dir: Path
    server_url: str
    launch_mode: str
    server_dir: Path | None
    runtime_python: Path | None
    runtime_dir: Path | None
    model_home: Path | None
    checkpoint: Path | None
    codec: Path | None
    dependency_site_packages: Path | None
    env_file: Path | None
    lora_settings: Path
    lora_dir: Path
    encoder_python: Path | None
    voice_profile: Path | None
    cors_origins: tuple[str, ...] = ()
    api_key: str | None = field(default=None, repr=False)
    models: tuple[BaseModelSpec, ...] = ()
    default_model: str | None = None

    def base_models(self) -> tuple[BaseModelSpec, ...]:
        if self.models:
            return self.models
        if self.server_dir or self.checkpoint or self.runtime_dir or self.env_file:
            family = 'v5' if (self.runtime_dir and 'v5' in self.runtime_dir.name.lower()) else 'v4'
            return (BaseModelSpec(
                id='default', name='默认底模', family=family,
                server_dir=self.server_dir, runtime_python=self.runtime_python,
                runtime_dir=self.runtime_dir, model_home=self.model_home,
                checkpoint=self.checkpoint, codec=self.codec,
                dependency_site_packages=self.dependency_site_packages, env_file=self.env_file,
            ),)
        return ()

    def resolve_base_model(self, model_id: str | None = None) -> BaseModelSpec | None:
        items = self.base_models()
        if not items:
            return None
        target = model_id or self.default_model
        if target:
            found = next((item for item in items if item.id == target), None)
            if found is not None:
                return found
            if model_id is not None:
                return None
        return items[0]

    @property
    def url(self):
        return f'http://127.0.0.1:{self.port}'

    @property
    def allowed_origins(self):
        return {f'http://{host}:{port}' for host in ('127.0.0.1', 'localhost')
                for port in (self.port, self.dev_port)} | set(self.cors_origins)

    def child_environment(self):
        env = os.environ.copy()
        env.update(IRODORI_WORKBENCH_CONFIG=str(self.config_file),
                   IRODORI_WORKBENCH_MODE=self.mode, IRODORI_WORKBENCH_PORT=str(self.port),
                   IRODORI_WORKBENCH_DEV_PORT=str(self.dev_port), IRODORI_WORKBENCH_DATA=str(self.data_dir),
                   IRODORI_SERVER_URL=self.server_url, IRODORI_LORA_SETTINGS=str(self.lora_settings),
                   IRODORI_LORA_DIR=str(self.lora_dir))
        return env


FIELDS = {
    'workbench': {'mode', 'port', 'dev_port', 'data_dir', 'cors_origins'},
    'inference': {'launch_mode', 'url', 'server_dir', 'python', 'runtime_dir', 'model_home',
                  'checkpoint', 'codec', 'dependency_site_packages', 'env_file',
                  'models', 'default_model'},
    'lora': {'root', 'catalog'},
    'encoding': {'python'},
    'presets': {'profile'},
}

MODEL_FIELDS = {'id', 'name', 'family', 'server_dir', 'python', 'runtime_dir', 'model_home',
                'checkpoint', 'codec', 'dependency_site_packages', 'env_file'}


def base_model_problems(spec: BaseModelSpec) -> list[str]:
    problems = []
    if not spec.runtime_python or not spec.runtime_python.is_file():
        problems.append('inference.python 不是有效解释器')
    if not spec.server_dir or not (spec.server_dir / 'src/irodori_openai_tts/app.py').is_file():
        problems.append('inference.server_dir 缺少 Server 源码')
    for name, value in [('runtime_dir', spec.runtime_dir), ('model_home', spec.model_home),
                        ('dependency_site_packages', spec.dependency_site_packages)]:
        if value and not value.is_dir():
            problems.append(f'inference.{name} 目录不存在')
    for name, value in [('checkpoint', spec.checkpoint), ('codec', spec.codec), ('env_file', spec.env_file)]:
        if value and not value.is_file():
            problems.append(f'inference.{name} 文件不存在')
    if not (spec.checkpoint and spec.codec) and not spec.env_file:
        problems.append('请配置 checkpoint/codec，或指定包含模型路径的 env_file')
    return problems


def load_settings(config_file=None, *, root=None, environ=None, overrides=None):
    root = Path(root or ROOT).resolve()
    env = os.environ if environ is None else environ
    filename = Path(config_file or env.get('IRODORI_WORKBENCH_CONFIG') or root/'config.local.toml').expanduser().resolve()
    if config_file is not None and not filename.is_file():
        raise ValueError(f'配置文件不存在：{filename}')
    document = tomllib.loads(filename.read_text(encoding='utf-8-sig')) if filename.is_file() else {}
    for section, values in document.items():
        if section not in FIELDS or not isinstance(values, dict) or set(values)-FIELDS[section]:
            raise ValueError(f'配置中存在未知字段或无效分组：{section}')
    base = filename.parent

    def value(section, name, variable, default=None, cli=None):
        if cli and overrides and overrides.get(cli) is not None:
            return overrides[cli]
        return env.get(variable, document.get(section, {}).get(name, default))

    def path(section, name, variable, default=None, cli=None):
        result = value(section, name, variable, default, cli)
        if result in (None, ''):
            return None
        if not isinstance(result, str):
            raise ValueError(f'{section}.{name} 必须是路径字符串')
        result = Path(result).expanduser()
        return (result if result.is_absolute() else base/result).resolve()

    def port(name, variable, default):
        raw = value('workbench', name, variable, default, name)
        if isinstance(raw, bool) or not str(raw).isdigit() or not 1 <= int(raw) <= 65535:
            raise ValueError(f'workbench.{name} 必须是1–65535的整数')
        return int(raw)

    mode = value('workbench', 'mode', 'IRODORI_WORKBENCH_MODE', 'irodori', 'mode')
    if mode not in {'irodori', 'fake'}:
        raise ValueError('workbench.mode 必须是 irodori 或 fake')
    launch = value('inference', 'launch_mode', 'IRODORI_LAUNCH_MODE', 'external')
    if launch not in {'external', 'managed'}:
        raise ValueError('inference.launch_mode 必须是 external 或 managed')
    url = value('inference', 'url', 'IRODORI_SERVER_URL', 'http://127.0.0.1:8998', 'server_url')
    if not isinstance(url, str):
        raise ValueError('inference.url 必须是本机HTTP地址')
    parsed = urlsplit(url)
    if (parsed.scheme != 'http' or parsed.hostname not in {'127.0.0.1', 'localhost', '::1'}
            or parsed.username or parsed.password or parsed.path not in ('', '/') or parsed.query or parsed.fragment):
        raise ValueError('Windows本机版本的 inference.url 必须是本机HTTP根地址，不包含凭据')
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError('inference.url 端口无效') from exc
    runtime = path('inference', 'python', 'IRODORI_RUNTIME_PYTHON')
    origins = value('workbench', 'cors_origins', 'IRODORI_WORKBENCH_CORS_ORIGINS', [])
    if isinstance(origins, str):
        try:
            origins = json.loads(origins)
        except ValueError as exc:
            raise ValueError('workbench.cors_origins 必须是JSON来源数组') from exc
    if not isinstance(origins, list) or not all(isinstance(o, str) for o in origins):
        raise ValueError('workbench.cors_origins 必须是来源字符串数组')
    for origin in origins:
        try:
            parsed_origin = urlsplit(origin)
            valid = (parsed_origin.scheme in {'http', 'https'}
                     and parsed_origin.hostname in {'127.0.0.1', 'localhost', '::1'}
                     and not parsed_origin.username and not parsed_origin.password
                     and not parsed_origin.path and not parsed_origin.query and not parsed_origin.fragment
                     and parsed_origin.port is not None)
        except ValueError:
            valid = False
        if not valid:
            raise ValueError('workbench.cors_origins 仅接受带端口的明确本机HTTP(S)来源，不含路径或通配符')
    encoder = path('encoding', 'python', 'IRODORI_ENCODER_PYTHON')
    if encoder is None and 'IRODORI_ENCODER_PYTHON' not in env and 'python' not in document.get('encoding', {}):
        encoder = runtime  # Compatibility with legacy environment-only installation.
    server_dir = path('inference', 'server_dir', 'IRODORI_SERVER_DIR')
    runtime_dir = path('inference', 'runtime_dir', 'IRODORI_RUNTIME_DIR')
    model_home = path('inference', 'model_home', 'IRODORI_MODEL_HOME')
    checkpoint = path('inference', 'checkpoint', 'IRODORI_CHECKPOINT')
    codec = path('inference', 'codec', 'IRODORI_CODEC_REPO')
    dep_site = path('inference', 'dependency_site_packages', 'IRODORI_DEPENDENCY_SITE_PACKAGES')
    env_file = path('inference', 'env_file', 'IRODORI_SERVER_ENV_FILE')

    def model_path(entry, key, fallback):
        if key not in entry or entry[key] in (None, ''):
            return fallback
        raw = entry[key]
        if not isinstance(raw, str):
            raise ValueError(f'inference.models.{key} 必须是路径字符串')
        resolved = Path(raw).expanduser()
        return (resolved if resolved.is_absolute() else base / resolved).resolve()

    raw_models = document.get('inference', {}).get('models', [])
    if not isinstance(raw_models, list):
        raise ValueError('inference.models 必须是模型配置数组')
    parsed_models = []
    seen_ids = set()
    for index, entry in enumerate(raw_models):
        if not isinstance(entry, dict) or set(entry) - MODEL_FIELDS:
            raise ValueError(f'inference.models[{index}] 包含未知字段或格式无效')
        mid = entry.get('id')
        if not isinstance(mid, str) or not mid.strip() or mid.strip() in seen_ids:
            raise ValueError(f'inference.models[{index}].id 必须是非空且唯一的字符串')
        mid = mid.strip()
        seen_ids.add(mid)
        mname = entry.get('name') or mid
        if not isinstance(mname, str) or not mname.strip():
            raise ValueError(f'inference.models[{index}].name 必须是非空字符串')
        family = str(entry.get('family') or 'v4').strip().lower()
        if family not in {'v4', 'v5'}:
            raise ValueError(f'inference.models[{index}].family 必须是 v4 或 v5')
        parsed_models.append(BaseModelSpec(
            id=mid, name=mname.strip(), family=family,
            server_dir=model_path(entry, 'server_dir', server_dir),
            runtime_python=model_path(entry, 'python', runtime),
            runtime_dir=model_path(entry, 'runtime_dir', runtime_dir),
            model_home=model_path(entry, 'model_home', model_home),
            checkpoint=model_path(entry, 'checkpoint', checkpoint),
            codec=model_path(entry, 'codec', codec),
            dependency_site_packages=model_path(entry, 'dependency_site_packages', dep_site),
            env_file=model_path(entry, 'env_file', env_file),
        ))
    default_model = value('inference', 'default_model', 'IRODORI_DEFAULT_BASE_MODEL')
    if default_model in ('', None):
        default_model = None
    elif not isinstance(default_model, str):
        raise ValueError('inference.default_model 必须是字符串')
    elif parsed_models and default_model not in seen_ids:
        raise ValueError(f'inference.default_model 未在 inference.models 中定义：{default_model}')

    return Settings(root, filename, mode, port('port', 'IRODORI_WORKBENCH_PORT', 8999),
        port('dev_port', 'IRODORI_WORKBENCH_DEV_PORT', 5173),
        path('workbench', 'data_dir', 'IRODORI_WORKBENCH_DATA', './data', 'data_dir') or base/'data',
        url.rstrip('/'), launch, server_dir, runtime,
        runtime_dir, model_home, checkpoint, codec, dep_site, env_file,
        path('lora', 'catalog', 'IRODORI_LORA_SETTINGS', './config/loras.json') or base/'config/loras.json',
        path('lora', 'root', 'IRODORI_LORA_DIR', './models/loras') or base/'models/loras',
        encoder,
        path('presets', 'profile', 'IRODORI_VOICE_PROFILE'),
        tuple(dict.fromkeys(origins)),
        env.get('IRODORI_SERVER_API_KEY') or None,
        tuple(parsed_models),
        default_model)


def voice_profile():
    import json
    path = load_settings().voice_profile
    if path is None:
        return {}
    if not path.is_file():
        raise ValueError('presets.profile 文件不存在')
    profile = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(profile, dict):
        raise ValueError('presets.profile 必须是JSON对象')
    return profile
