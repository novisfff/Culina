import pytest

from tests.family_model_settings._support import FamilyModelApiContext, family_model_api
from tests.family_model_settings.test_validation import _save_draft, _validate
from tests.family_model_settings.test_capability_tests import _usage_event_count_for_capability
from tests.ai_audio.test_cosyvoice_protocol import CosyVoiceSocket
from app.services.model_usage.subjects import ensure_user_subject


def audio_payload(profile_id, capability, model, output_format='mp3'):
    return {
        'bindings': [{
            'capability': capability, 'variant_key': 'default', 'enabled': True,
            'provider_profile_id': profile_id, 'requested_model': model,
            **({'output_format': output_format} if capability == 'tts' else {}),
        }],
        'price_rates': [{
            'capability': capability, 'variant_key': 'default', 'meter': 'tts_characters',
            'unit_quantity': '1000', 'unit_price': '0.01', 'source_currency': 'CNY', 'fx_to_cny': '1',
        }],
        'change_note': '原生语音模型协议校验',
    }


@pytest.mark.parametrize('output_format', ['mp3', 'wav', 'flac', 'opus'])
def test_cosyvoice_only_publishes_supported_audio_formats(family_model_api: FamilyModelApiContext, output_format):
    profile = family_model_api.create_profile(adapter_kind='dashscope')
    _save_draft(family_model_api, audio_payload(profile['id'], 'tts', 'cosyvoice-v3-plus', output_format))
    result = _validate(family_model_api)
    assert result.valid == (output_format in {'mp3', 'wav'})
    if not result.valid:
        assert any(issue.code == 'family_model_audio_output_format_unsupported' for issue in result.errors)


@pytest.mark.parametrize('legacy_format', ['ogg', 'mp4'])
def test_tts_rejects_removed_unsupported_audio_formats(family_model_api: FamilyModelApiContext, legacy_format):
    profile = family_model_api.create_profile(adapter_kind='dashscope')
    response = family_model_api.client.put(
        '/api/family/model-settings/draft',
        json=audio_payload(profile['id'], 'tts', 'cosyvoice-v3-plus', legacy_format)
        | {'base_draft_version_number': 0, 'idempotency_key': f'legacy-audio-fmt-{legacy_format}'},
    )
    assert response.status_code == 422


def test_native_tts_capability_api_settles_once_and_replay_never_sends_again(family_model_api, monkeypatch):
    profile = family_model_api.create_profile(adapter_kind='dashscope')
    _save_draft(family_model_api, audio_payload(profile['id'], 'tts', 'cosyvoice-v3-plus', 'wav'))
    with family_model_api.session_factory() as db:
        ensure_user_subject(db, family_id='family-a', user_id='owner-a')
        db.commit()
    sockets = []

    def connect(transport, url, *, headers):
        assert url.startswith('wss://dashscope.aliyuncs.com/api-ws/v1/')
        socket = CosyVoiceSocket()
        sockets.append(socket)
        transport.websocket_calls.append((url, dict(headers)))
        return socket

    monkeypatch.setattr(type(family_model_api.transport), 'connect_websocket', connect)
    payload = {'variant_key': 'default', 'confirm_billable': True, 'idempotency_key': 'native-audio-test'}
    url = '/api/family/model-settings/capabilities/tts/test'
    first = family_model_api.client.post(url, json=payload)
    second = family_model_api.client.post(url, json=payload)
    assert first.status_code == second.status_code == 200, first.text
    assert first.json()['status'] == second.json()['status'] == 'succeeded'
    assert first.json()['audio_preview_data_url'].startswith('data:audio/wav;base64,')
    assert second.json().get('audio_preview_data_url') is None
    assert _usage_event_count_for_capability(family_model_api, 'tts') == 1
    assert len(sockets) == 1
    assert all(socket.closed for socket in sockets)
    assert not family_model_api.transport.calls


def test_cosyvoice_api_failure_retains_uncertain_attempt_and_blocks_replay(family_model_api, monkeypatch):
    profile = family_model_api.create_profile(adapter_kind='dashscope')
    _save_draft(family_model_api, audio_payload(profile['id'], 'tts', 'cosyvoice-v3-plus', 'wav'))
    with family_model_api.session_factory() as db:
        ensure_user_subject(db, family_id='family-a', user_id='owner-a')
        db.commit()
    sockets = []

    def connect(transport, url, *, headers):
        socket = CosyVoiceSocket(failure='task_failed')
        sockets.append(socket)
        transport.websocket_calls.append((url, dict(headers)))
        return socket

    monkeypatch.setattr(type(family_model_api.transport), 'connect_websocket', connect)
    payload = {'variant_key': 'default', 'confirm_billable': True, 'idempotency_key': 'native-audio-failed-test'}
    url = '/api/family/model-settings/capabilities/tts/test'
    first = family_model_api.client.post(url, json=payload)
    second = family_model_api.client.post(url, json=payload)
    assert first.status_code == 503 and second.status_code == 409
    assert second.json()['detail']['code'] == 'family_model_operation_in_progress'
    assert _usage_event_count_for_capability(family_model_api, 'tts') == 0
    assert len(sockets) == 1 and sockets[0].closed
