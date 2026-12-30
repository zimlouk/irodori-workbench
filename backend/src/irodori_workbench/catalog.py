"""Read-only LoRA allowlist, plus immutable uploaded PCM WAV assets."""
import hashlib
import io
import json
import os
import re
import struct
import threading
import time
import wave
from pathlib import Path

from .settings import load_settings, variant_label, voice_profile

_CATALOG_CACHE_LOCK = threading.RLock()
_CATALOG_CACHE_TTL_SECONDS = 15.0
# Keyed by (resolved_settings, settings_mtime_ns, resolved_root, root_mtime_ns, profile_sig)
_CATALOG_CACHE: dict[tuple, tuple[float, list[dict], dict[str, dict]]] = {}
# Per-checkpoint parsed (family, variant, raw_meta_size, st_size, cfg_size) cache keyed by file mtimes
_CHECKPOINT_META_CACHE: dict[tuple, tuple[str, str]] = {}


def invalidate_lora_catalog_cache() -> None:
    with _CATALOG_CACHE_LOCK:
        _CATALOG_CACHE.clear()


def _safe_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return -1


def _profile_signature() -> tuple[str, int]:
    env_profile = os.environ.get('IRODORI_VOICE_PROFILE', '')
    if env_profile:
        p = Path(env_profile)
        return (str(p), _safe_mtime_ns(p))
    settings = load_settings()
    p = getattr(settings, 'voice_profile', None)
    if p:
        pp = Path(p)
        return (str(pp), _safe_mtime_ns(pp))
    return ('', -1)

_VERSION_BUCKET_RE = re.compile(
    r'^v(?P<major>\d+)(?:[._](?P<minor>\d+))?(?:[-_ ](?P<size>small|large))?$',
    re.IGNORECASE,
)
_VERSION_SUFFIX_RE = re.compile(
    r'^(?P<stem>.+?)_v(?P<ver>\d+(?:_\d+)*(?:[-_](?:small|large)(?:_\d+)?)?)$',
    re.IGNORECASE,
)
_PURE_VERSION_RE = re.compile(
    r'^v(?P<ver>\d+(?:_\d+)*(?:[-_](?:small|large)(?:_\d+)?)?)$',
    re.IGNORECASE,
)
_CHECKPOINT_DIR_RE = re.compile(r'^checkpoint(?:_|$)', re.IGNORECASE)
_BEST_VAL_RE = re.compile(r'^checkpoint_best_val_loss_(\d+)_(\d+(?:\.\d+)?)$', re.IGNORECASE)
_STEP_CP_RE = re.compile(r'^checkpoint_(\d+)$', re.IGNORECASE)
_META_V3_RE = re.compile(r'irodori[-_ ]tts[^/\\]*v([0-3])(?:\b|[-_.])', re.IGNORECASE)
_META_V5_RE = re.compile(r'irodori[-_ ]tts[^/\\]*v5(?:\b|[-_.])', re.IGNORECASE)
_META_V4_RE = re.compile(r'irodori[-_ ]tts[^/\\]*v4(?:\b|[-_.])', re.IGNORECASE)
_SIZE_TOKEN_RE = re.compile(r'(?:^|[^a-z0-9])(small|large)(?=$|[^a-z0-9])', re.IGNORECASE)
_BLOCK_IDX_RE = re.compile(r'(?:^|\.)blocks\.(\d+)\.')
_BLOCK_ATTN_LORA_A_RE = re.compile(r'(?:^|\.)blocks\.\d+\.attention\.(?:wq|wk|wv|wo|gate)\.lora_A\.weight$')
_BLOCK_ATTN_LORA_B_RE = re.compile(
    r'(?:^|\.)blocks\.\d+\.attention\.(?:wq|wk|wv|wo|wk_text|wv_text|wk_caption|wv_caption|wk_speaker|wv_speaker|gate)\.lora_B\.weight$'
)


def _is_adapter_dir(path: Path) -> bool:
    return (path / 'adapter_config.json').is_file() and (path / 'adapter_model.safetensors').is_file()


def _detect_safetensors_size(checkpoint_dir: Path) -> str | None:
    st_path = checkpoint_dir / 'adapter_model.safetensors'
    if not st_path.is_file():
        return None
    try:
        with st_path.open('rb') as handle:
            raw_len = handle.read(8)
            if len(raw_len) != 8:
                return None
            header_len = struct.unpack('<Q', raw_len)[0]
            if header_len <= 2 or header_len > 10 * 1024 * 1024:
                return None
            header = json.loads(handle.read(header_len).decode('utf-8'))
    except (OSError, ValueError, TypeError, struct.error):
        return None
    if not isinstance(header, dict):
        return None
    max_block = -1
    saw_dim: int | None = None
    saw_t5gemma = False
    saw_modernbert = False
    for key, info in header.items():
        if key == '__metadata__' or not isinstance(info, dict):
            continue
        m_block = _BLOCK_IDX_RE.search(key)
        if m_block:
            idx = int(m_block.group(1))
            if idx > max_block:
                max_block = idx
        shape = info.get('shape')
        if isinstance(shape, list) and len(shape) == 2 and all(isinstance(v, int) for v in shape):
            if _BLOCK_ATTN_LORA_A_RE.search(key):
                saw_dim = shape[1]
            elif _BLOCK_ATTN_LORA_B_RE.search(key):
                saw_dim = shape[0]
        if 'pretrained_text_backbone' in key:
            if any(tok in key for tok in ('.self_attn.q_proj', '.self_attn.k_proj', '.self_attn.v_proj', '.self_attn.o_proj')):
                saw_t5gemma = True
            elif any(tok in key for tok in ('.attn.Wqkv', '.attn.Wo')):
                saw_modernbert = True
    if max_block >= 12 or saw_dim == 2048 or saw_t5gemma:
        return 'large'
    if saw_dim == 1280 or saw_modernbert:
        return 'small'
    return None


def _detect_lora_family_and_variant(
    checkpoint_dir: Path,
    model_version: str = '',
    rel_parts: tuple[str, ...] = (),
) -> tuple[str, str]:
    meta_path = checkpoint_dir / 'irodori_lora_metadata.json'
    cfg_path = checkpoint_dir / 'adapter_config.json'
    st_path = checkpoint_dir / 'adapter_model.safetensors'
    cache_key = (
        str(checkpoint_dir),
        model_version,
        rel_parts,
        _safe_mtime_ns(meta_path),
        _safe_mtime_ns(cfg_path),
        _safe_mtime_ns(st_path),
    )
    with _CATALOG_CACHE_LOCK:
        cached = _CHECKPOINT_META_CACHE.get(cache_key)
    if cached is not None:
        return cached

    meta_family: str | None = None
    meta_size: str | None = None
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding='utf-8'))
            base_ref = str(
                (meta.get('base_init') or {}).get('checkpoint_path')
                or meta.get('base_model')
                or ''
            )
            if _META_V3_RE.search(base_ref):
                res = ('v3', 'v3')
                with _CATALOG_CACHE_LOCK:
                    _CHECKPOINT_META_CACHE[cache_key] = res
                return res
            if _META_V5_RE.search(base_ref):
                meta_family = 'v5'
            elif _META_V4_RE.search(base_ref):
                meta_family = 'v4'
            for part in reversed(re.split(r'[/\\]+', base_ref)):
                matches = list(_SIZE_TOKEN_RE.finditer(part))
                if matches:
                    meta_size = matches[-1].group(1).lower()
                    break
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    parent_parts = rel_parts[:-1] if (rel_parts and _CHECKPOINT_DIR_RE.match(rel_parts[-1])) else rel_parts
    if meta_family is None:
        for seg in parent_parts:
            bm = _VERSION_BUCKET_RE.match(seg)
            if bm and int(bm.group('major')) < 4:
                legacy = f"v{bm.group('major')}"
                res = (legacy, legacy)
                with _CATALOG_CACHE_LOCK:
                    _CHECKPOINT_META_CACHE[cache_key] = res
                return res
            sm = _VERSION_SUFFIX_RE.match(seg)
            if sm:
                digits = re.findall(r'\d+', sm.group('ver'))
                if digits and int(digits[0]) < 4:
                    legacy = f'v{digits[0]}'
                    res = (legacy, legacy)
                    with _CATALOG_CACHE_LOCK:
                        _CHECKPOINT_META_CACHE[cache_key] = res
                    return res

    cfg_family: str | None = None
    cfg_size: str | None = None
    if cfg_path.is_file():
        try:
            cfg = json.loads(cfg_path.read_text(encoding='utf-8'))
            targets = cfg.get('target_modules') or []
            if isinstance(targets, str):
                targets = [targets]
            joined = ' '.join(str(t) for t in targets)
            if any(tok in joined for tok in ('wk_voice', 'wv_voice', 'wk_style', 'wv_style', 'wk_latent', 'wv_latent')):
                cfg_family = 'v5'
            elif any(tok in joined for tok in ('wk_caption', 'wv_caption')):
                cfg_family = 'v4'
            if any(tok in joined for tok in ('q_proj', 'k_proj', 'v_proj', 'o_proj')):
                cfg_size = 'large'
            elif 'Wqkv' in joined:
                cfg_size = 'small'
        except (OSError, ValueError, TypeError):
            pass

    path_family: str | None = None
    path_size: str | None = None
    for seg in reversed(parent_parts):
        bm = _VERSION_BUCKET_RE.match(seg)
        if bm:
            if int(bm.group('major')) == 5 and path_family is None:
                path_family = 'v5'
            elif int(bm.group('major')) == 4 and path_family is None:
                path_family = 'v4'
            if bm.group('size') and path_size is None:
                path_size = bm.group('size').lower()
        sm = _VERSION_SUFFIX_RE.match(seg)
        if sm:
            digits = re.findall(r'\d+', sm.group('ver'))
            if digits and int(digits[0]) == 5 and path_family is None:
                path_family = 'v5'
            size_matches = list(_SIZE_TOKEN_RE.finditer(sm.group('ver')))
            if size_matches and path_size is None:
                path_size = size_matches[-1].group(1).lower()
        if path_size is None:
            size_matches = list(_SIZE_TOKEN_RE.finditer(seg))
            if size_matches:
                path_size = size_matches[-1].group(1).lower()

    if model_version and path_size is None:
        size_m = _SIZE_TOKEN_RE.search(model_version)
        if size_m:
            path_size = size_m.group(1).lower()

    family = meta_family or cfg_family or path_family or ('v5' if model_version.lower().startswith('v5') else 'v4')
    if family not in {'v4', 'v5'}:
        res = (family, family)
        with _CATALOG_CACHE_LOCK:
            _CHECKPOINT_META_CACHE[cache_key] = res
        return res
    st_size = None if meta_size else _detect_safetensors_size(checkpoint_dir)
    size = meta_size or st_size or cfg_size or path_size
    variant = f'{family}-{size}' if size else family
    res = (family, variant)
    with _CATALOG_CACHE_LOCK:
        _CHECKPOINT_META_CACHE[cache_key] = res
    return res


def _detect_lora_family(checkpoint_dir: Path, model_version: str = '', rel_parts: tuple[str, ...] = ()) -> str:
    return _detect_lora_family_and_variant(checkpoint_dir, model_version, rel_parts)[0]


def _discover_adapter_dirs(root: Path) -> list[Path]:
    found: list[Path] = []
    if not root.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        # Skip hidden/internal folders and unsupported legacy <v4 top-level buckets.
        pruned = []
        is_root = current == root
        for name in sorted(dirnames):
            if name.startswith('.') or name.startswith('_') or name == '__pycache__':
                continue
            if is_root:
                bm = _VERSION_BUCKET_RE.match(name)
                if bm and int(bm.group('major')) < 4:
                    continue
            pruned.append(name)
        dirnames[:] = pruned
        if 'adapter_config.json' in filenames and 'adapter_model.safetensors' in filenames:
            resolved = current.resolve()
            if resolved.is_relative_to(root):
                found.append(resolved)
    # Exclude parent dirs that merely mirror one of their child checkpoint_* dirs.
    found_set = set(found)
    ancestors = set()
    for path in found_set:
        for parent in path.parents:
            if parent in found_set:
                ancestors.add(parent)
            if parent == root:
                break
    return sorted(found_set - ancestors)


def _split_run_and_checkpoint(relative: Path) -> tuple[Path, str]:
    parts = relative.parts
    if len(parts) >= 2 and _CHECKPOINT_DIR_RE.match(parts[-1]):
        return relative.parent, parts[-1]
    return relative, relative.name


def _version_tuple(version_str: str, model_family: str) -> tuple[int, ...]:
    if version_str:
        nums = [int(part) for part in re.findall(r'\d+', version_str)]
        if nums:
            return tuple(nums)
    return (5,) if model_family == 'v5' else (4,)


def _version_desc_key(version_str: str, model_family: str) -> tuple:
    nums = _version_tuple(version_str, model_family)
    # Pad with trailing 0s after negating so v4_2 (-4, -2, 0...) sorts before v4 (-4, 0, 0...).
    padded = tuple(-n for n in nums) + (0,) * max(0, 8 - len(nums))
    return (*padded, -len(nums))


def _checkpoint_sort_key(checkpoint_name: str) -> tuple:
    low = checkpoint_name.lower()
    if low == 'checkpoint_final':
        return (0, 0.0, 0, low)
    m_best = _BEST_VAL_RE.match(checkpoint_name)
    if m_best:
        step = int(m_best.group(1))
        loss = float(m_best.group(2))
        return (1, loss, -step, low)
    m_step = _STEP_CP_RE.match(checkpoint_name)
    if m_step:
        step = int(m_step.group(1))
        return (2, 0.0, -step, low)
    return (3, 0.0, 0, low)


def _parse_run_parts(run_rel: Path, model_family: str, known_chars: dict) -> tuple[str, str, str, str]:
    """Return (raw_family, model_version, run_label, work_slug) for a run directory relative to root."""
    parts = run_rel.parts
    bucket_version = ''
    rest = list(parts)
    if rest and _VERSION_BUCKET_RE.match(rest[0]):
        bucket_version = rest[0].lower()
        rest = rest[1:]
    if not rest:
        rest = [run_rel.name]

    last = rest[-1]
    suffix_match = _VERSION_SUFFIX_RE.match(last)
    if suffix_match:
        stem = suffix_match.group('stem')
        ver = 'v' + suffix_match.group('ver')
        work_slug = rest[0] if len(rest) >= 2 and rest[0].casefold() != stem.casefold() else ''
        return stem, ver, ver, work_slug

    pure_match = _PURE_VERSION_RE.match(last)
    if pure_match and len(rest) >= 2:
        ver = 'v' + pure_match.group('ver')
        family = rest[-2]
        work_slug = rest[0] if len(rest) >= 3 else ''
        return family, ver, ver, work_slug

    if len(rest) >= 3:
        work_slug = rest[0]
        family = rest[-2]
        ver = bucket_version or model_family
        run_label = f'{ver} / {last}' if ver else last
        return family, ver, run_label, work_slug

    if len(rest) == 2:
        if rest[0].casefold() in known_chars and last.casefold() not in known_chars:
            family = rest[0]
            ver = bucket_version or model_family
            run_label = f'{ver} / {last}' if ver else last
            return family, ver, run_label, ''
        work_slug = rest[0]
        family = last
        ver = bucket_version or model_family
        return family, ver, ver, work_slug

    # len(rest) == 1 (e.g. v5/speaker_a or legacy flat custom_run)
    family = last
    ver = bucket_version
    run_label = bucket_version or model_family
    return family, ver, run_label, ''


def _build_lora_catalog(settings_path: Path) -> tuple[list[dict], dict[str, dict]]:
    data = json.loads(settings_path.read_text(encoding='utf-8')) if settings_path.is_file() else {}
    settings = load_settings()
    fallback = settings.lora_dir if settings_path.resolve() == settings.lora_settings else settings_path.parent.parent / 'lora_output'
    root = Path(os.environ.get('IRODORI_LORA_DIR', fallback)).resolve()

    profile = voice_profile()
    works = profile.get('works', [])
    work_rank_map = {work: idx for idx, (work, _) in enumerate(works)}
    known_chars: dict[str, tuple[str, str, str, int, int]] = {}
    for w_idx, (work_name, characters) in enumerate(works):
        for c_idx, (family_key, display_name) in enumerate(characters):
            known_chars[family_key.casefold()] = (family_key, display_name, work_name, w_idx, c_idx)

    work_dirs: dict[str, str] = {
        str(slug).casefold(): str(work_name)
        for slug, work_name in (profile.get('work_dirs') or {}).items()
        if str(slug).strip() and str(work_name).strip()
    }

    def identity(path: Path) -> str:
        # Relative identities survive drive/directory relocation. Explicit IDs keep legacy presets unchanged.
        relative = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.name
        return hashlib.sha256(('lora:' + relative.casefold()).encode()).hexdigest()[:20]

    registered_by_path: dict[Path, dict] = {}
    fallback_names: dict[str, str] = {}

    for reg_index, item in enumerate(data.get('loras', [])):
        source = Path(item['path']).expanduser()
        resolved = (source if source.is_absolute() else root / source).resolve()
        if not resolved.is_relative_to(root):
            continue
        if resolved in registered_by_path:
            continue
        path_str = str(resolved)
        rel = resolved.relative_to(root)
        run_rel, _ = _split_run_and_checkpoint(rel)
        raw_family, _, _, _ = _parse_run_parts(run_rel, 'v4', known_chars)
        cleaned_name = re.sub(r'(?:_\d+|（\d+）)$', '', item['name'])
        fallback_names.setdefault(raw_family.casefold(), cleaned_name)
        registered_by_path[resolved] = {
            'id': item.get('id') or identity(resolved),
            'aliases': list(dict.fromkeys([hashlib.sha256(path_str.encode()).hexdigest()[:20], *item.get('aliases', [])])),
            'name': item['name'],
            'path': path_str,
            'available': resolved.exists(),
            '_reg_index': reg_index,
        }

    records: dict[Path, dict] = dict(registered_by_path)
    detected_prelim: dict[Path, tuple[str, str]] = {}
    for resolved in _discover_adapter_dirs(root):
        if resolved in records:
            records[resolved]['available'] = True
            continue
        rel = resolved.relative_to(root)
        prelim = _detect_lora_family_and_variant(resolved, '', rel.parts)
        detected_prelim[resolved] = prelim
        if prelim[0] not in {'v4', 'v5'}:
            continue
        path_str = str(resolved)
        records[resolved] = {
            'id': identity(resolved),
            'aliases': [hashlib.sha256(path_str.encode()).hexdigest()[:20]],
            'name': None,
            'path': path_str,
            'available': True,
            '_reg_index': None,
        }

    # First pass: parse paths and infer work_dir slug mappings from known characters.
    parsed_entries: list[tuple[Path, dict, Path, str, str, str, str, str, str, str, str]] = []
    for resolved, rec in records.items():
        rel = resolved.relative_to(root) if resolved.is_relative_to(root) else Path(resolved.name)
        run_rel, checkpoint_name = _split_run_and_checkpoint(rel)
        prelim_family, prelim_variant = detected_prelim.get(resolved) or _detect_lora_family_and_variant(resolved, '', rel.parts)
        if prelim_family not in {'v4', 'v5'}:
            if rec['_reg_index'] is None:
                continue
            prelim_family, prelim_variant = 'v4', 'v4'
        raw_family, model_version, run_label, work_slug = _parse_run_parts(run_rel, prelim_family, known_chars)
        # Only re-evaluate if model_version adds missing size info or v5 hint.
        if model_version and (prelim_variant == prelim_family or model_version.lower().startswith('v5') != (prelim_family == 'v5')):
            model_family, model_variant = _detect_lora_family_and_variant(resolved, model_version, rel.parts)
        else:
            model_family, model_variant = prelim_family, prelim_variant
        if model_family not in {'v4', 'v5'}:
            model_family, model_variant = prelim_family, prelim_variant
        if model_variant.endswith('-large') and 'large' not in run_label.lower():
            pretty = variant_label(model_variant, model_family)
            if run_label.lower() == model_family:
                run_label = pretty
            else:
                run_label = f'{pretty} / {run_label}'
        elif _VERSION_BUCKET_RE.match(run_label):
            bm = _VERSION_BUCKET_RE.match(run_label)
            if bm and bm.group('size'):
                run_label = variant_label(f"v{bm.group('major')}-{bm.group('size').lower()}", model_family)
        if work_slug and raw_family.casefold() in known_chars:
            work_dirs.setdefault(work_slug.casefold(), known_chars[raw_family.casefold()][2])
        parsed_entries.append((resolved, rec, rel, run_rel.as_posix(), checkpoint_name, raw_family, model_version, run_label, work_slug, model_family, model_variant))

    # Group by run_id to pick each run's default checkpoint and sort checkpoints cleanly.
    runs: dict[str, list[dict]] = {}
    for resolved, rec, rel, run_id, checkpoint_name, raw_family, model_version, run_label, work_slug, model_family, model_variant in parsed_entries:
        known = known_chars.get(raw_family.casefold())
        if known:
            family_key, char_name, work_name, _, _ = known
        else:
            family_key = raw_family
            char_name = fallback_names.get(raw_family.casefold(), raw_family)
            work_name = work_dirs.get(work_slug.casefold(), work_slug) if work_slug else '其他'

        item = {
            'id': rec['id'],
            'aliases': rec['aliases'],
            'name': rec['name'] if rec['name'] is not None else char_name,
            'path': rec['path'],
            'available': rec['available'],
            'family': family_key,
            'work': work_name,
            'run_id': run_id,
            'run_label': run_label,
            'model_version': model_version,
            'model_family': model_family,
            'model_variant': model_variant,
            'checkpoint': checkpoint_name,
            'is_default': False,
            'relative_path': rel.as_posix(),
            '_reg_index': rec['_reg_index'],
        }
        runs.setdefault(run_id, []).append(item)

    run_groups: list[tuple[tuple, list[dict]]] = []
    for run_id, cp_items in runs.items():
        # Sort checkpoints: registered entries first (in catalog order), then final, best_val_loss asc, step desc.
        cp_items.sort(key=lambda it: (
            0 if it['_reg_index'] is not None else 1,
            it['_reg_index'] if it['_reg_index'] is not None else 0,
            _checkpoint_sort_key(it['checkpoint']),
        ))
        default_item = next((it for it in cp_items if it['available']), cp_items[0])
        default_item['is_default'] = True

        rep = default_item
        known = known_chars.get(rep['family'].casefold())
        if known:
            w_rank, c_rank = known[3], known[4]
            unknown_work_name = ''
        else:
            w_rank = work_rank_map.get(rep['work'], len(works) if rep['work'] != '其他' else len(works) + 1)
            c_rank = 10_000
            unknown_work_name = '' if rep['work'] in work_rank_map else rep['work'].casefold()

        reg_indices = [it['_reg_index'] for it in cp_items if it['_reg_index'] is not None]
        has_reg = 0 if reg_indices else 1
        min_reg = min(reg_indices) if reg_indices else 0
        ver_desc = _version_desc_key(rep['model_version'], rep['model_family'])
        family_rank = 0 if rep['model_family'] == 'v4' else 1
        variant_rank = 1 if rep.get('model_variant', '').endswith('-large') else 0
        run_sort_key = (
            w_rank,
            unknown_work_name,
            c_rank,
            rep['family'].casefold(),
            family_rank,
            variant_rank,
            has_reg,
            ver_desc,
            min_reg,
            run_id.casefold(),
        )
        run_groups.append((run_sort_key, cp_items))

    run_groups.sort(key=lambda entry: entry[0])
    result: list[dict] = []
    lookup: dict[str, dict] = {}
    for _, cp_items in run_groups:
        for it in cp_items:
            it.pop('_reg_index', None)
            result.append(it)
            lookup.setdefault(it['id'], it)
            for alias in it.get('aliases', ()):
                lookup.setdefault(alias, it)
    return result, lookup


def _cached_lora_catalog(settings_path: Path, *, refresh: bool = False) -> tuple[list[dict], dict[str, dict]]:
    settings = load_settings()
    resolved_settings = settings_path.resolve()
    fallback = settings.lora_dir if resolved_settings == settings.lora_settings else settings_path.parent.parent / 'lora_output'
    root = Path(os.environ.get('IRODORI_LORA_DIR', fallback)).resolve()
    cache_key = (
        str(resolved_settings),
        _safe_mtime_ns(resolved_settings),
        str(root),
        _safe_mtime_ns(root),
        _profile_signature(),
    )
    now = time.monotonic()
    if not refresh:
        with _CATALOG_CACHE_LOCK:
            hit = _CATALOG_CACHE.get(cache_key)
            if hit is not None and (now - hit[0]) < _CATALOG_CACHE_TTL_SECONDS:
                return hit[1], hit[2]
    items, lookup = _build_lora_catalog(settings_path)
    with _CATALOG_CACHE_LOCK:
        # Keep cache bounded if many temp paths are scanned during tests.
        if len(_CATALOG_CACHE) > 32:
            _CATALOG_CACHE.clear()
        _CATALOG_CACHE[cache_key] = (now, items, lookup)
    return items, lookup


def lora_catalog(settings_path: Path, *, refresh: bool = False) -> list[dict]:
    items, _ = _cached_lora_catalog(settings_path, refresh=refresh)
    return [dict(item) for item in items]


def find_lora(settings_path, identifier):
    _, lookup = _cached_lora_catalog(settings_path, refresh=False)
    found = lookup.get(identifier)
    if found is not None:
        return dict(found)
    # One-shot miss refresh in case a newly trained LoRA was just added to disk.
    _, refreshed = _cached_lora_catalog(settings_path, refresh=True)
    found = refreshed.get(identifier)
    return dict(found) if found is not None else None


def inspect_wav(data: bytes) -> dict:
    try:
        with wave.open(io.BytesIO(data)) as wav:
            rate, channels, frames = wav.getframerate(), wav.getnchannels(), wav.getnframes()
            if rate < 8000 or rate > 192000 or channels not in {1, 2} or frames <= 0:
                raise ValueError("参考 WAV 必须是单/双声道、8–192kHz 的非空音频")
            if frames / rate > 180:
                raise ValueError("单条参考音频不能超过 180 秒")
            if wav.getsampwidth() not in {1, 2, 3, 4}:
                raise ValueError("不支持的 PCM 位深")
            if len(wav.readframes(frames)) != frames * channels * wav.getsampwidth():
                raise ValueError("WAV 文件内容不完整")
            return {"duration_seconds": frames / rate, "sample_rate": rate, "channels": channels}
    except (wave.Error, EOFError) as exc:
        raise ValueError("请上传有效的 PCM WAV 文件") from exc
