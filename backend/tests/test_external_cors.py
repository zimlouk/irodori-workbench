import httpx
import pytest
from fastapi.testclient import TestClient

from irodori_workbench.app import create_app
from irodori_workbench.inference import FakeInferenceAdapter
from irodori_workbench.settings import load_settings


ORIGIN = 'http://127.0.0.1:8820'


def test_st_connect_preflight_and_submission(tmp_path, monkeypatch):
    config = tmp_path/'config.toml'
    config.write_text('[workbench]\ncors_origins=["'+ORIGIN+'"]\n')
    monkeypatch.setenv('IRODORI_WORKBENCH_CONFIG', str(config))
    with TestClient(create_app(tmp_path/'data', FakeInferenceAdapter(), tmp_path/'missing')) as client:
        for path in ('/v1/models', '/v1/audio/voices', '/api/v1/presets', '/api/v1/replacement-rules', '/api/v1/status', '/api/v1/loras'):
            response = client.get(path, headers={'Origin': ORIGIN})
            assert response.status_code == 200
            assert response.headers.get('access-control-allow-origin') == ORIGIN
        response = client.options('/v1/audio/speech', headers={
            'Origin': ORIGIN, 'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'content-type,authorization,x-application-id,x-generation-purpose'})
        assert response.status_code == 200
        assert response.headers.get('access-control-allow-origin') == ORIGIN
        preset = client.post('/api/v1/presets', json={'voice_name': 'Example speaker A', 'name': '默认', 'config': {}}).json()
        response = client.post('/v1/audio/speech', json={'model': 'irodori-tts', 'preset_id': preset['id'], 'input': 'cors preset', 'response_format': 'wav'},
                               headers={'Origin': ORIGIN, 'Sec-Fetch-Site': 'cross-site',
                                        'X-Application-Id': 'sillytavern', 'X-Generation-Purpose': 'call'})
        assert response.status_code == 200
        assert response.headers.get('access-control-allow-origin') == ORIGIN
        assert response.headers.get('x-preset-version') == '1'
        assert response.content.startswith(b'RIFF')
        response = client.post('/v1/audio/speech', json={'input': 'cors check'},
                               headers={'Origin': ORIGIN, 'Sec-Fetch-Site': 'cross-site'})
        assert response.status_code == 200
        assert response.headers.get('access-control-allow-origin') == ORIGIN
        assert response.content.startswith(b'RIFF')
        blocked = client.post('/v1/audio/speech', json={'input': 'blocked'},
                              headers={'Origin': 'http://localhost:8820', 'Sec-Fetch-Site': 'cross-site'})
        assert blocked.status_code == 403
        assert 'access-control-allow-origin' not in blocked.headers


def test_voices_returns_503_with_cors_when_inference_starting(tmp_path, monkeypatch):
    class UnavailableClient:
        def get(self, *_args, **_kwargs):
            raise httpx.ConnectError('connection refused')

    class StartingAdapter(FakeInferenceAdapter):
        client = UnavailableClient()

    config = tmp_path/'config.toml'
    config.write_text('[workbench]\ncors_origins=["'+ORIGIN+'"]\n')
    monkeypatch.setenv('IRODORI_WORKBENCH_CONFIG', str(config))
    with TestClient(create_app(tmp_path/'data', StartingAdapter(), tmp_path/'missing')) as client:
        response = client.get('/v1/audio/voices', headers={'Origin': ORIGIN})
        assert response.status_code == 503
        assert response.headers.get('access-control-allow-origin') == ORIGIN
        assert '尚未就绪' in response.json()['detail']


@pytest.mark.parametrize('origin', ['*', 'null', 'http://example.com', 'http://127.0.0.1:8820/path'])
def test_external_origins_must_be_explicit_local_origins(tmp_path, origin):
    config = tmp_path/'config.toml'
    config.write_text('[workbench]\ncors_origins=["'+origin+'"]\n')
    with pytest.raises(ValueError):
        load_settings(config, environ={})
