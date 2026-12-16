import json
from pathlib import Path

from irodori_workbench.catalog import lora_catalog


def test_discovery_uses_model_root_and_keeps_chosen_checkpoints(tmp_path, monkeypatch):
    monkeypatch.setenv('IRODORI_VOICE_PROFILE', str(Path(__file__).parents[2]/'config/voice-profile.example.json'))
    root = tmp_path/'lora_output'
    def checkpoint(name):
        path = root/name/'checkpoint_final'
        path.mkdir(parents=True)
        (path/'adapter_config.json').write_text('{}')
        (path/'adapter_model.safetensors').write_bytes(b'')
        return path
    chosen = checkpoint('speaker_a_v4')
    checkpoint('speaker_a_v4_2')
    checkpoint('speaker_b_v3')
    checkpoint('speaker_b_v4')
    newest = checkpoint('speaker_b_v4_2')
    (root/'broken_v4').mkdir()
    settings = tmp_path/'settings.json'
    settings.write_text(json.dumps({'loras':[
        {'name':'Example speaker A', 'path':str(chosen)},
        {'name':'outside', 'path':str(tmp_path/'elsewhere')},
    ]}), encoding='utf-8')
    monkeypatch.setenv('IRODORI_LORA_DIR',str(root))
    items = lora_catalog(settings)
    assert len(items) == 4
    assert items[0]['path'] == str(chosen.resolve())
    speaker_b = [item for item in items if item['family']=='speaker_b']
    assert len(speaker_b)==2
    assert speaker_b[0]['name'] == 'Example speaker B'
    assert speaker_b[0]['path'] == str(newest.resolve())
    assert {item['model_version'] for item in speaker_b} == {'v4','v4_2'}
    assert all(item['checkpoint']=='checkpoint_final' for item in items)
    assert len({item['id'] for item in items})==4
    assert all(item['available'] for item in items)


def test_api_exposes_version_and_freezes_exact_chosen_checkpoint(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from irodori_workbench.app import create_app
    from irodori_workbench.inference import FakeInferenceAdapter
    root=tmp_path/'lora_output'
    for folder in ['speaker_c_v4','speaker_c_v4_4']:
        p=root/folder/'checkpoint_final'
        p.mkdir(parents=True)
        (p/'adapter_config.json').write_text('{}')
        (p/'adapter_model.safetensors').write_bytes(b'')
    settings=tmp_path/'settings.json'
    settings.write_text(json.dumps({'loras':[{'name':'Example speaker C',
        'path':str(root/'speaker_c_v4/checkpoint_final')}]}),encoding='utf-8')
    monkeypatch.setenv('IRODORI_LORA_DIR',str(root))
    with TestClient(create_app(tmp_path/'data',FakeInferenceAdapter(),settings)) as c:
        items=c.get('/api/v1/loras').json()['items']
        assert {i['model_version'] for i in items}=={'v4','v4_4'}
        assert all('path' not in i for i in items)
        assert all(not __import__('pathlib').Path(i['relative_path']).is_absolute() for i in items)
        for lora in items:
            r=c.post('/api/v1/jobs',json={'text':'確認です。','lora_id':lora['id']})
            assert r.status_code==202,r.text
            job=r.json()
            assert job['request_config']['lora_path']==str(root/lora['relative_path'])
        assert c.get('/api/v1/loras').json()['items']==items


def test_recursive_v4_v5_work_character_layout_exposes_all_checkpoints(tmp_path, monkeypatch):
    profile = tmp_path / 'profile.json'
    profile.write_text(json.dumps({
        'works': [
            ['Work Alpha', [['speaker_a', 'Example speaker A'], ['speaker_b', 'Example speaker B']]],
            ['Work Beta', [['speaker_c', 'Example speaker C']]],
        ],
        'work_dirs': {'alpha': 'Work Alpha', 'beta': 'Work Beta'},
    }), encoding='utf-8')
    monkeypatch.setenv('IRODORI_VOICE_PROFILE', str(profile))

    root = tmp_path / 'lora_output'

    def write_cp(rel, targets, base_ref=None):
        p = root / rel
        p.mkdir(parents=True, exist_ok=True)
        (p / 'adapter_config.json').write_text(json.dumps({'target_modules': targets}), encoding='utf-8')
        (p / 'adapter_model.safetensors').write_bytes(b'x')
        if base_ref:
            (p / 'irodori_lora_metadata.json').write_text(
                json.dumps({'base_init': {'checkpoint_path': base_ref}}), encoding='utf-8'
            )
        return p

    v4_targets = ['wq', 'wk_caption', 'wv_caption']
    v5_targets = ['wq', 'wk_voice', 'wv_style', 'wk_latent']

    # v3 folder must be ignored even when target_modules look like v4
    write_cp('v3/speaker_b_v3/checkpoint_final', v4_targets, 'models--Aratako--Irodori-TTS-600M-v3-VoiceDesign/model.safetensors')
    # Duplicate loose files at run root alongside checkpoint_* must not create duplicate checkpoint entry
    write_cp('v4/alpha/speaker_a', v4_targets)
    write_cp('v4/alpha/speaker_a/checkpoint_final', v4_targets)
    pinned = write_cp('v4/alpha/speaker_a/checkpoint_best_val_loss_0001600_0.658701', v4_targets)
    write_cp('v4/alpha/speaker_a/checkpoint_0001500', v4_targets)
    # Multi-run character under work/char/run
    write_cp('v4/alpha/speaker_b/speaker_b_v4_4/checkpoint_final', v4_targets)
    write_cp('v4/alpha/speaker_b/speaker_b_v4_4/checkpoint_best_val_loss_0002500_0.726438', v4_targets)
    write_cp('v4/alpha/speaker_b/speaker_b_v4_2/checkpoint_final', v4_targets)
    # v5 runs including unknown character inside known work dir and custom nested run name
    write_cp('v5/alpha/speaker_a/checkpoint_0005500', v5_targets, '/hf/models--Aratako--Irodori-TTS-v5-Small/model.safetensors')
    write_cp('v5/alpha/speaker_a/checkpoint_best_val_loss_0005400_0.697978', v5_targets)
    write_cp('v5/alpha/speaker_a/checkpoint_best_val_loss_0002800_0.708583', v5_targets)
    write_cp('v5/alpha/speaker_a/checkpoint_final', v5_targets)
    write_cp('v5/alpha/speaker_d/checkpoint_best_val_loss_0001000_0.610000', v5_targets)
    write_cp('v5/beta/speaker_c/exp_lr1e4/checkpoint_final', v5_targets)

    settings = tmp_path / 'loras.json'
    settings.write_text(json.dumps({'loras': [
        {'id': 'legacy-speaker-a-v4', 'name': 'Example speaker A', 'path': 'v4/alpha/speaker_a/checkpoint_best_val_loss_0001600_0.658701'},
    ]}), encoding='utf-8')
    monkeypatch.setenv('IRODORI_LORA_DIR', str(root))

    items = lora_catalog(settings)
    # v3 excluded; loose parent v4/alpha/speaker_a excluded
    assert all('speaker_b_v3' not in item['relative_path'] for item in items)
    assert all(item['relative_path'] != 'v4/alpha/speaker_a' for item in items)

    speaker_a_v4 = [item for item in items if item['run_id'] == 'v4/alpha/speaker_a']
    assert len(speaker_a_v4) == 3
    assert speaker_a_v4[0]['id'] == 'legacy-speaker-a-v4'
    assert speaker_a_v4[0]['path'] == str(pinned.resolve())
    assert speaker_a_v4[0]['is_default'] is True
    assert [i['checkpoint'] for i in speaker_a_v4] == [
        'checkpoint_best_val_loss_0001600_0.658701',
        'checkpoint_final',
        'checkpoint_0001500',
    ]
    assert all(i['work'] == 'Work Alpha' and i['model_family'] == 'v4' and i['model_version'] == 'v4' for i in speaker_a_v4)

    speaker_a_v5 = [item for item in items if item['run_id'] == 'v5/alpha/speaker_a']
    assert [i['checkpoint'] for i in speaker_a_v5] == [
        'checkpoint_final',
        'checkpoint_best_val_loss_0005400_0.697978',
        'checkpoint_best_val_loss_0002800_0.708583',
        'checkpoint_0005500',
    ]
    assert speaker_a_v5[0]['is_default'] is True
    assert all(i['is_default'] is False for i in speaker_a_v5[1:])
    assert all(i['model_family'] == 'v5' and i['family'] == 'speaker_a' and i['name'] == 'Example speaker A' and i['work'] == 'Work Alpha' for i in speaker_a_v5)

    speaker_b_runs = [item['run_id'] for item in items if item['family'] == 'speaker_b' and item['is_default']]
    assert speaker_b_runs == ['v4/alpha/speaker_b/speaker_b_v4_4', 'v4/alpha/speaker_b/speaker_b_v4_2']

    speaker_d = [item for item in items if item['family'] == 'speaker_d']
    assert len(speaker_d) == 1
    assert speaker_d[0]['work'] == 'Work Alpha'
    assert speaker_d[0]['model_family'] == 'v5'
    assert speaker_d[0]['is_default'] is True

    speaker_c_exp = [item for item in items if item['run_id'] == 'v5/beta/speaker_c/exp_lr1e4']
    assert len(speaker_c_exp) == 1
    assert speaker_c_exp[0]['family'] == 'speaker_c'
    assert speaker_c_exp[0]['name'] == 'Example speaker C'
    assert speaker_c_exp[0]['work'] == 'Work Beta'
    assert speaker_c_exp[0]['run_label'] == 'v5 / exp_lr1e4'
