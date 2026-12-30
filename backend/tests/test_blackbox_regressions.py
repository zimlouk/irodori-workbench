"""Regression tests covering black-box QA findings: LoRA caching, O(1) validation, pagination, and edge cases."""
import json
import os
from pathlib import Path

from fastapi.testclient import TestClient

from irodori_workbench import catalog as catalog_mod
from irodori_workbench.app import create_app
from irodori_workbench.inference import FakeInferenceAdapter


def _make_lora(root: Path, rel: str) -> Path:
    p = root / rel
    p.mkdir(parents=True, exist_ok=True)
    (p / 'adapter_config.json').write_text(json.dumps({'target_modules': ['wq', 'wk_caption', 'wv_caption']}), encoding='utf-8')
    (p / 'adapter_model.safetensors').write_bytes(b'')
    return p


def test_long_batch_edit_and_generate_do_not_rescan_lora_catalog_per_segment(tmp_path, monkeypatch):
    catalog_mod.invalidate_lora_catalog_cache()
    root = tmp_path / 'lora_output'
    _make_lora(root, 'v4/work/char_a/checkpoint_final')
    _make_lora(root, 'v4/work/char_b/checkpoint_final')
    settings = tmp_path / 'loras.json'
    settings.write_text(json.dumps({'loras': []}), encoding='utf-8')
    monkeypatch.setenv('IRODORI_LORA_DIR', str(root))

    calls = {'walk': 0}
    orig_discover = catalog_mod._discover_adapter_dirs

    def counted_discover(r: Path):
        calls['walk'] += 1
        return orig_discover(r)

    monkeypatch.setattr(catalog_mod, '_discover_adapter_dirs', counted_discover)

    with TestClient(create_app(tmp_path / 'data', FakeInferenceAdapter(), settings)) as client:
        loras = client.get('/api/v1/loras').json()['items']
        assert len(loras) == 2
        assert calls['walk'] == 1

        # Subsequent normal read hits cache
        assert len(client.get('/api/v1/loras').json()['items']) == 2
        assert calls['walk'] == 1

        # Explicit refresh=1 triggers rescan
        assert len(client.get('/api/v1/loras?refresh=1').json()['items']) == 2
        assert calls['walk'] == 2

        lora_id = loras[0]['id']
        created = client.post('/api/v1/batches', json={
            'source': '',
            'config': {'lora_id': lora_id},
        })
        assert created.status_code == 201
        batch = created.json()

        # Edit 30 segments with LoRA active -> must NOT re-walk disk 30 times!
        lines = '\n'.join(f'第{i+1:02d}句：これは長文保存の検証用テキストです、十分に長い文にしています。' for i in range(30))
        edited = client.put(f"/api/v1/batches/{batch['id']}", json={
            'revision': batch['revision'],
            'source': lines,
        })
        assert edited.status_code == 200
        batch2 = edited.json()
        assert len(batch2['segments']) == 30

        gen = client.post(f"/api/v1/batches/{batch2['id']}/generate", json={
            'revision': batch2['revision'],
            'all': True,
        })
        assert gen.status_code == 202
        assert len(gen.json()['items']) == 30
        # Still only 2 walks total (initial + explicit refresh), zero per-segment walks!
        assert calls['walk'] == 2


def test_history_pagination_origin_filter_and_compact_source(tmp_path, monkeypatch):
    monkeypatch.setenv('IRODORI_LORA_DIR', str(tmp_path / 'empty_loras'))
    with TestClient(create_app(tmp_path / 'data', FakeInferenceAdapter(), tmp_path / 'loras.json')) as client:
        for i in range(5):
            r = client.post('/api/v1/batches', json={'source': f'工作台第{i}批：' + 'あ' * 300})
            assert r.status_code == 201
        ext = client.post('/api/v1/synthesize', json={'source': '外部请求测试句', 'origin': 'sillytavern'})
        assert ext.status_code == 202

        page1 = client.get('/api/v1/batches?limit=2&offset=0&include_source=0').json()
        assert page1['total'] == 6
        assert page1['has_more'] is True
        assert len(page1['items']) == 2
        assert all(len(item['source']) <= 200 for item in page1['items'])

        only_ext = client.get('/api/v1/batches?limit=5&origin_not=workbench&include_source=0').json()
        assert only_ext['total'] == 1
        assert only_ext['has_more'] is False
        assert only_ext['items'][0]['origin'] == 'sillytavern'


def test_passthrough_4096_limit_null_byte_and_invalid_windows_output_dir(tmp_path, monkeypatch):
    monkeypatch.setenv('IRODORI_LORA_DIR', str(tmp_path / 'empty_loras'))
    with TestClient(create_app(tmp_path / 'data', FakeInferenceAdapter(), tmp_path / 'loras.json')) as client:
        r_over = client.post('/api/v1/batches', json={
            'source': 'あ' * 5000,
            'processing': {'mode': 'passthrough'},
        })
        assert r_over.status_code == 422
        assert '4096' in r_over.json()['detail']

        r_null = client.post('/api/v1/batches', json={
            'source': '正常文本\x00隐藏空字节',
            'processing': {'mode': 'lines'},
        })
        assert r_null.status_code == 201
        assert '\x00' not in r_null.json()['source']
        assert '\x00' not in r_null.json()['segments'][0]['text']

        if os.name == 'nt':
            r_bad_dir = client.post('/api/v1/batches', json={
                'source': '路径校验测试',
                'output_dir': 'C:\\bad<>path|dir',
            })
            assert r_bad_dir.status_code == 422
            assert '无效字符' in r_bad_dir.json()['detail']


def test_missing_default_reference_asset_does_not_brick_new_batch(tmp_path, monkeypatch):
    monkeypatch.setenv('IRODORI_LORA_DIR', str(tmp_path / 'empty_loras'))
    with TestClient(create_app(tmp_path / 'data', FakeInferenceAdapter(), tmp_path / 'loras.json')) as client:
        # Inject a dangling asset id directly into saved preferences
        from irodori_workbench.storage import Preference
        with client.app.state.sessions.begin() as session:
            pref = client.app.state.batch_service.defaults(session)
            doc = dict(pref.document)
            doc['config'] = {**doc['config'], 'reference_asset_ids': ['missing-asset-id']}
            pref.document = doc
            pref.revision += 1

        # Inheriting default config gracefully strips missing asset and warns
        r_new = client.post('/api/v1/batches', json={'source': '测试新建批次'})
        assert r_new.status_code == 201
        body = r_new.json()
        assert body['config']['reference_asset_ids'] == []
        assert any('参考音频已缺失' in w for w in body['warnings'])

        # Explicit broken config still returns 422
        r_explicit = client.post('/api/v1/batches', json={
            'source': '显式坏配置',
            'config': {'reference_asset_ids': ['missing-asset-id']},
        })
        assert r_explicit.status_code == 422
