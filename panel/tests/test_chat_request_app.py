from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from panel import newapi
from panel.app import create_app
from panel.service import BalanceRefresh
from panel.store import AccountStore


@pytest.fixture
def store(tmp_path):
	return AccountStore(Path(tmp_path) / 'accounts.db')


@pytest.fixture
def service(store):
	mock = MagicMock()
	mock.check_in = AsyncMock(return_value=newapi.Outcome(True))
	mock.refresh_balance = AsyncMock(return_value=BalanceRefresh(True, balance=1.0))
	mock.check_in_many = AsyncMock(return_value={})
	mock.probe = AsyncMock(return_value=newapi.SiteInfo(base_url='https://x.test'))
	return mock


@pytest.fixture
def client(store, service):
	return TestClient(create_app(store=store, service=service), base_url='http://127.0.0.1')


def test_request_settings_store_key_write_only_and_prompt(client, store):
	created = client.post('/api/accounts', json={
		'name': 'Chatflows',
		'base_url': 'https://ai.chatflowsai.com',
	}).json()['account']

	response = client.put(f"/api/accounts/{created['id']}/chat-request-settings", json={
		'enabled': True,
		'api_key': 'gateway-secret',
		'model': 'model-a',
		'prompt': '可自定义的请求内容',
	})

	assert response.status_code == 200
	account = response.json()
	assert account['chat_request_enabled']
	assert account['has_chat_request_api_key']
	assert account['chat_request_model'] == 'model-a'
	assert account['chat_request_prompt'] == '可自定义的请求内容'
	assert 'chat_request_api_key' not in account
	assert store.get(created['id']).chat_request_api_key == 'gateway-secret'


def test_enabling_requires_a_key_and_model(client):
	created = client.post('/api/accounts', json={
		'name': 'Chatflows',
		'base_url': 'https://ai.chatflowsai.com',
	}).json()['account']

	response = client.put(f"/api/accounts/{created['id']}/chat-request-settings", json={
		'enabled': True,
		'prompt': '测试',
	})

	assert response.status_code == 422
	assert 'API Key、模型和请求内容' in response.json()['detail']


def test_model_list_uses_saved_key_without_returning_it(client, store, monkeypatch):
	from panel import chatflows

	created = store.create(name='Chatflows', base_url='https://ai.chatflowsai.com')
	store.update_chat_request_settings(
		created.id,
		enabled=False,
		api_key='stored-secret',
		model='',
		prompt='请求',
	)
	list_models = AsyncMock(return_value=['model-a', 'model-b'])
	monkeypatch.setattr(chatflows, 'list_models', list_models)

	response = client.post(f'/api/accounts/{created.id}/chat-request-models', json={})

	assert response.status_code == 200
	assert response.json() == {'models': ['model-a', 'model-b']}
	list_models.assert_awaited_once_with('https://ai.chatflowsai.com', 'stored-secret')
	assert 'stored-secret' not in client.get('/api/accounts').text


def test_request_settings_are_rejected_for_other_sites(client):
	created = client.post('/api/accounts', json={'name': 'Other', 'base_url': 'https://other.test'}).json()['account']

	response = client.put(f"/api/accounts/{created['id']}/chat-request-settings", json={
		'enabled': False,
		'prompt': '请求',
	})

	assert response.status_code == 422


def test_failed_chat_request_can_be_retried_immediately(client, store, service):
	from datetime import datetime, timezone
	from panel import chatflows

	created = store.create(name='Chatflows', base_url='https://ai.chatflowsai.com')
	store.update_chat_request_settings(
		created.id, enabled=True, api_key='gateway-secret', model='model-a', prompt='手动重试',
	)
	first_attempt = datetime(2026, 12, 14, 10, tzinfo=timezone.utc)
	assert store.reserve_chat_request(created.id, first_attempt) is not None
	store.record_chat_request_result(
		created.id,
		success=False,
		error='ReadTimeout',
		expected_attempt_at=first_attempt.isoformat(),
		now=first_attempt,
	)
	service.chat_request = AsyncMock(return_value=chatflows.ChatCompletionResult(
		True, response_id='resp-manual', model='model-a',
	))

	response = client.post(f'/api/accounts/{created.id}/chat-request-retry')

	assert response.status_code == 200
	assert response.json()['chat_request_status'] == 'success'
	assert response.json()['chat_request_last_response_id'] == 'resp-manual'
	assert response.json()['chat_request_last_error'] is None
	assert 'gateway-secret' not in response.text
	service.chat_request.assert_awaited_once()


def test_chat_request_retry_only_accepts_failed_enabled_request(client, store, service):
	created = store.create(name='Chatflows', base_url='https://ai.chatflowsai.com')
	store.update_chat_request_settings(
		created.id, enabled=True, api_key='gateway-secret', model='model-a', prompt='请求',
	)

	response = client.post(f'/api/accounts/{created.id}/chat-request-retry')

	assert response.status_code == 409
	assert '只有最近一次请求失败' in response.json()['detail']
	service.chat_request.assert_not_called()
