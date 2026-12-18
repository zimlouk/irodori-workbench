"""Run a configured local Irodori runtime (v4 or v5) with the workbench Server protocol (Python 3.10+)."""
import argparse
import json
import os
from pathlib import Path
import re
import sys


_QUALIFIED_SIZE_RE = re.compile(r'v[45](?:[._]\d+)?[-_ ]*(small|large)(?=$|[^a-z0-9])', re.IGNORECASE)


def _infer_identity(args, checkpoint_path: Path) -> tuple[str, str]:
    family = (args.model_family or '').strip().lower()
    if family not in {'v4', 'v5'}:
        hint = f'{checkpoint_path} {args.runtime_dir or ""}'.lower()
        family = 'v5' if 'v5' in hint else 'v4'
    variant = (args.model_variant or '').strip().lower().replace('_', '-')
    if not variant:
        for text, is_path in ((str(checkpoint_path), True), (args.model_id or '', False), (args.model_name or '', False)):
            parts = list(reversed(Path(text).parts)) if is_path else [text]
            for part in parts:
                matches = list(_QUALIFIED_SIZE_RE.finditer(part))
                if matches:
                    variant = f'{family}-{matches[-1].group(1).lower()}'
                    break
            if variant:
                break
    return family, (variant or family)


def _attach_capabilities_identity(
    server_app,
    *,
    checkpoint_path: Path,
    model_family: str,
    model_variant: str,
    model_id: str | None,
    model_name: str | None,
) -> None:
    from starlette.responses import Response

    @server_app.middleware('http')
    async def _workbench_model_identity(request, call_next):
        response = await call_next(request)
        if request.url.path != '/v1/irodori/capabilities' or response.status_code != 200:
            return response
        chunks = [chunk async for chunk in response.body_iterator]
        body = b''.join(chunks)
        try:
            payload = json.loads(body)
        except Exception:
            return Response(content=body, status_code=response.status_code,
                            headers=dict(response.headers), media_type=response.media_type)
        if not isinstance(payload, dict):
            return Response(content=body, status_code=response.status_code,
                            headers=dict(response.headers), media_type=response.media_type)
        if model_family and not payload.get('model_family'):
            payload['model_family'] = model_family
        if model_variant and not payload.get('model_variant'):
            payload['model_variant'] = model_variant
        if model_id and not payload.get('model_id'):
            payload['model_id'] = model_id
        if model_name and not payload.get('model_name'):
            payload['model_name'] = model_name
        runtime_info = payload.get('runtime')
        if isinstance(runtime_info, dict) and not runtime_info.get('checkpoint'):
            runtime_info['checkpoint'] = str(checkpoint_path)
        headers = {k: v for k, v in response.headers.items() if k.lower() != 'content-length'}
        return Response(
            content=json.dumps(payload, ensure_ascii=False).encode('utf-8'),
            status_code=response.status_code,
            headers=headers,
            media_type='application/json',
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('server-dir', 'runtime-dir', 'model-home', 'checkpoint', 'codec', 'env-file', 'dependency-site-packages'):
        parser.add_argument('--'+name, required=name == 'server-dir', type=Path)
    for name in ('model-id', 'model-name', 'model-family', 'model-variant'):
        parser.add_argument('--'+name, default=None)
    parser.add_argument('--host', choices=['127.0.0.1', 'localhost', '::1'], default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8998)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    server = args.server_dir.resolve()
    if not (server/'src/irodori_openai_tts/app.py').is_file():
        raise ValueError('Server source missing in --server-dir')
    # An explicit legacy fallback can supply dotenv/settings without shadowing the GPU environment.
    if args.dependency_site_packages:
        if not args.dependency_site_packages.is_dir():
            raise ValueError('Dependency fallback directory missing')
        sys.path.append(str(args.dependency_site_packages.resolve()))
    sys.path.insert(0, str(server/'src'))
    if args.runtime_dir:
        runtime_dir = args.runtime_dir.resolve()
        if not (runtime_dir/'irodori_tts/inference_runtime.py').is_file():
            raise ValueError('Configured Irodori runtime source missing')
        sys.path.insert(0, str(runtime_dir))
    if args.env_file:
        if not args.env_file.is_file():
            raise ValueError('Server environment file missing')
        from dotenv import load_dotenv
        load_dotenv(args.env_file, override=False)
    for variable, value in [('IRODORI_CHECKPOINT', args.checkpoint), ('IRODORI_CODEC_REPO', args.codec)]:
        if value:
            os.environ[variable] = str(value.resolve())
    os.environ.update(HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1')
    if args.model_home:
        os.environ.update(HF_HOME=str(args.model_home.resolve()), HF_HUB_CACHE=str(args.model_home.resolve()/'hub'))
    for variable in ('IRODORI_CHECKPOINT', 'IRODORI_CODEC_REPO'):
        path = Path(os.environ.get(variable, '')).expanduser()
        if not path.is_absolute() and args.env_file:
            path = args.env_file.resolve().parent/path
        if not path.is_file():
            raise ValueError(f'{variable} must point to a local file')
        os.environ[variable] = str(path.resolve())
    checkpoint_path = Path(os.environ['IRODORI_CHECKPOINT'])
    if args.checkpoint:
        os.environ['IRODORI_HF_CHECKPOINT'] = args.model_name or args.model_id or checkpoint_path.parent.name
    model_family, model_variant = _infer_identity(args, checkpoint_path)
    tokenizer = next(
        (candidate for candidate in (checkpoint_path.parent / 'tokenizer', checkpoint_path.parent.parent / 'tokenizer')
         if (candidate / 'tokenizer_config.json').is_file()),
        checkpoint_path.parent / 'tokenizer',
    )
    for name in ('tokenizer.json', 'tokenizer_config.json'):
        if not (tokenizer/name).is_file():
            raise ValueError(f'Local tokenizer missing: {name}')
    import importlib.metadata
    if int(importlib.metadata.version('transformers').split('.')[0]) < 5:
        raise ValueError('The Irodori inference environment requires Transformers 5')
    print(f'Local inference configuration ready ({model_variant}); offline model loading enabled.', flush=True)
    if args.check:
        return
    os.chdir(server)
    from irodori_openai_tts import app as server_module
    _attach_capabilities_identity(
        server_module.app,
        checkpoint_path=checkpoint_path,
        model_family=model_family,
        model_variant=model_variant,
        model_id=args.model_id,
        model_name=args.model_name,
    )
    sys.argv = [sys.argv[0], '--host', args.host, '--port', str(args.port)]
    from irodori_openai_tts.__main__ import main as serve
    serve()


if __name__ == '__main__':
    main()
