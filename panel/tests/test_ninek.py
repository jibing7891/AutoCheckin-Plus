"""NineK relay contracts with fake accounts and a local HTTP transport."""
from collections import deque
from datetime import datetime, timedelta, timezone
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from panel import announcements, chatflows, newapi, ninek, scheduler, sub2api
from panel.app import create_app
from panel.service import CheckInService
from panel.store import AccountStore


ROOT = 'https://ninek.eu.cc'
RELAY = ROOT + '/relay'
API = ROOT + '/api/v1'
LOGIN = '/api/auth/login'
CHECK = '/api/user/check-in'
BALANCE = '/api/relay/overview?section=profile'
MODELS = '/api/v1/models'
RESPONSES = '/api/v1/responses'
CHATFLOWS = 'https://ai.chatflowsai.com'


def ok(data):
	return httpx.Response(200, json={'code': 200, 'data': data})


def status(checked=False, enabled=True):
	return ok({'enabled': enabled, 'checkedIn': checked})


@pytest.fixture
def site(monkeypatch):
	queue = deque()
	calls = []

	def handler(request):
		calls.append(request)
		if not queue:
			pytest.fail(f'Unexpected call to {request.url.path}')
		method, path, token, response = queue.popleft()
		assert (request.method, str(request.url)) == (method, ROOT + path)
		assert request.headers.get('Authorization') == (f'Bearer {token}' if token else None)
		if isinstance(response, Exception):
			raise response
		return response

	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url, headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
			transport=httpx.MockTransport(handler), follow_redirects=True,
		)

	monkeypatch.setattr(sub2api, '_client', client)

	def expect(*items):
		queue.extend(items)
		return calls

	yield expect
	assert not queue, 'Not all expected calls were made'


@pytest.fixture
def store(tmp_path):
	return AccountStore(tmp_path / 'panel.db')


@pytest.fixture
def client(store):
	return TestClient(create_app(store=store, service=CheckInService(store)), base_url='http://127.0.0.1')


@pytest.mark.parametrize('url', [ROOT, RELAY + '/', API, ROOT + ':443/relay'])
async def test_probe_and_models_use_the_official_origin(url, site):
	probe = await newapi.probe(url)
	assert probe.backend == 'ninek' and probe.mechanism == 'endpoint'
	assert probe.status_path == probe.checkin_path == CHECK
	assert probe.login_methods == ('password', 'access_token')
	assert chatflows.gateway_for(url) == chatflows.NINEK
	site(('GET', MODELS, 'model-key', httpx.Response(200, json={'data': [{'id': 'm'}, {'id': 'm'}]})))
	assert await chatflows.list_models(url, 'model-key') == ['m']


@pytest.mark.parametrize('url', [
	'http://ninek.eu.cc', ROOT + '.example.org', ROOT + ':444', ROOT + '@example.org',
	'https://user@ninek.eu.cc', RELAY + '?x=1', ROOT + '/other', RELAY + '#other',
])
async def test_unrecognized_url_is_never_sent_either_key(url, site):
	assert not ninek.matches_site(url)
	assert not (await ninek.check_in(newapi.Login(url, access_token='login-token'))).success
	assert not (await chatflows.send_prompt(url, 'model-key', 'm', 'hello')).success
	assert not site()


def test_password_verification_checkin_refresh_and_edit(client, site, store):
	calls = site(
		('POST', LOGIN, None, ok({'token': 'dashboard-token'})),
		('GET', BALANCE, 'dashboard-token', ok({'balance': '22.383056', 'giftBalance': '22.383056'})),
		('GET', CHECK, 'dashboard-token', status()),
		('POST', CHECK, 'dashboard-token', ok({'checkedIn': True, 'rewardAmount': '0.123456'})),
		('GET', BALANCE, 'dashboard-token', ok({'balance': '22.506512'})),
		('GET', BALANCE, 'dashboard-token', ok({'balance': None})),
		('GET', '/api/user/me', 'dashboard-token', ok({'balance': 0})),
		('POST', LOGIN, None, ok({'token': 'new-token'})),
		('GET', BALANCE, 'new-token', ok({'balance': '19.000000'})),
	)
	created = client.post('/api/accounts', json={
		'name': 'Example', 'base_url': RELAY, 'username': 'tester@example.org', 'password': 'test-password',
	})
	assert created.status_code == 201
	assert not any(value in created.text for value in ('dashboard-token', 'test-password'))
	body = created.json()
	assert body['credential']['ok'] and body['account']['last_quota'] == 22.383056
	assert len(calls) == 2
	assert json.loads(calls[0].content) == {
		'account': 'tester@example.org', 'username': 'tester@example.org', 'password': 'test-password',
	}
	account_id = body['account']['id']
	path = f'/api/accounts/{account_id}'
	assert store.get(account_id).access_token == 'dashboard-token'
	result = client.post(path + '/check-in').json()
	assert result['success'] and result['checked_in'] and result['gain'] == 0.123456
	assert not calls[3].content
	assert store.get(account_id).last_quota == 22.506512
	assert client.post(path + '/refresh-balance').json()['balance'] == 0
	assert store.get(account_id).last_checked_in
	rename = client.put(path, json={'name': 'Edited', 'username': 'tester@example.org', 'base_url': RELAY})
	assert rename.json()['credential'] is None and len(calls) == 7
	edited = client.put(path, json={'password': 'replacement'})
	assert edited.json()['credential']['ok'] and store.get(account_id).access_token == 'new-token'
	assert json.loads(calls[-2].content)['password'] == 'replacement'
	assert 'new-token' not in edited.text


@pytest.mark.parametrize(('checked', 'enabled', 'skip'), [(True, True, None), (False, False, 'window_closed')])
async def test_no_claim_when_not_eligible(site, checked, enabled, skip):
	site(
		('GET', CHECK, 'dashboard', status(checked, enabled)),
		('GET', BALANCE, 'dashboard', ok({'balance': 0})),
	)
	outcome = await ninek.check_in(newapi.Login(API, login_method='access_token', access_token='dashboard'))
	assert outcome.success and not outcome.checked_in and outcome.skip_reason == skip
	assert outcome.after_quota == 0


@pytest.mark.parametrize('credited', [True, False])
async def test_ambiguous_claim_is_rechecked_without_replaying(site, credited):
	site(
		('GET', CHECK, 'dashboard', status()),
		('POST', CHECK, 'dashboard', httpx.ReadTimeout('uncertain') if credited else ok({'rewardAmount': '1'})),
		('GET', CHECK, 'dashboard', status(credited)),
		('GET', BALANCE, 'dashboard', ok({'balance': 10})),
	)
	outcome = await ninek.check_in(newapi.Login(RELAY, access_token='dashboard'))
	assert outcome.success is credited
	assert not outcome.checked_in and outcome.awarded is None


async def test_expired_dashboard_token_refreshes_once_only_for_password_login(site):
	denied = httpx.Response(200, json={'code': 401, 'message': 'expired'})
	site(
		('GET', BALANCE, 'old', denied),
		('POST', LOGIN, None, ok({'token': 'renewed'})),
		('GET', BALANCE, 'renewed', ok({'balance': 4})),
		('GET', BALANCE, 'old', denied),
	)
	result = await ninek.read_balance(newapi.Login(RELAY, username='user', password='pw', access_token='old'))
	assert result.success and result.access_token == 'renewed' and result.after_quota == 4
	result = await ninek.read_balance(newapi.Login(RELAY, login_method='access_token', access_token='old'))
	assert not result.success and '登录令牌' in result.error


async def test_bodyless_status_403_reauthenticates_password_login_once(site):
	login = newapi.Login(
		RELAY, login_method='password', username='user@example.org', password='secret', access_token='old-token',
	)
	site(
		('GET', CHECK, 'old-token', httpx.Response(403)),
		('POST', LOGIN, None, ok({'token': 'fresh-token'})),
		('GET', CHECK, 'fresh-token', status(enabled=False)),
		('GET', BALANCE, 'fresh-token', ok({'balance': '12.5'})),
	)

	result = await ninek.check_in(login)

	assert result.success and result.skip_reason == 'window_closed'
	assert result.access_token == 'fresh-token'
	assert result.after_quota == 12.5


async def test_explicit_permission_403_does_not_reauthenticate(site):
	site(('GET', CHECK, 'dashboard', httpx.Response(403, json={'message': '账号没有签到权限'})))

	result = await ninek.check_in(newapi.Login(RELAY, access_token='dashboard'))

	assert not result.success and '拒绝查询签到状态' in result.error


async def test_bodyless_403_after_fresh_login_is_reported_as_rejection(site):
	site(
		('GET', CHECK, 'old-token', httpx.Response(403)),
		('POST', LOGIN, None, ok({'token': 'fresh-token'})),
		('GET', CHECK, 'fresh-token', httpx.Response(403)),
	)

	result = await ninek.check_in(newapi.Login(
		RELAY, login_method='password', username='user@example.org', password='secret', access_token='old-token',
	))

	assert not result.success and '重新登录后仍拒绝查询签到状态' in result.error


async def test_status_403_after_ambiguous_claim_never_replays_claim(site):
	calls = site(
		('GET', CHECK, 'dashboard', status()),
		('POST', CHECK, 'dashboard', httpx.ReadTimeout('uncertain')),
		('GET', CHECK, 'dashboard', httpx.Response(403)),
	)

	result = await ninek.check_in(newapi.Login(RELAY, access_token='dashboard'))

	assert not result.success and '登录' in result.error
	assert [call.method for call in calls].count('POST') == 1


async def test_bodyless_balance_403_reauthenticates_password_login_once(site):
	login = newapi.Login(
		RELAY, login_method='password', username='user@example.org', password='secret', access_token='old-token',
	)
	site(
		('GET', BALANCE, 'old-token', httpx.Response(403)),
		('POST', LOGIN, None, ok({'token': 'fresh-token'})),
		('GET', BALANCE, 'fresh-token', ok({'balance': '8.25'})),
	)

	result = await ninek.read_balance(login)

	assert result.success and result.after_quota == 8.25 and result.access_token == 'fresh-token'


async def test_bad_balance_does_not_replace_saved_amount(site, store):
	account = store.create(name='User', base_url=ROOT, login_method='access_token', access_token='dashboard')
	store.update_quota(account.id, 1)
	site(
		('GET', BALANCE, 'dashboard', ok({'balance': 'NaN'})),
		('GET', '/api/user/me', 'dashboard', ok({'balance': False})),
	)
	result = await CheckInService(store).refresh_balance(account.id)
	assert not result.success and store.get(account.id).last_quota == 1


async def test_announcements_group_urls_and_try_a_valid_login_without_model_key(store, site):
	store.create(name='Empty', base_url=ROOT)
	store.create(name='Old', base_url=API, access_token='expired')
	active = store.create(name='User', base_url=RELAY, access_token='dashboard')
	store.update_chat_request_settings(active.id, api_key='model-key', enabled=False, model='', prompt='hi')
	monitor = announcements.AnnouncementMonitor(store)
	path = '/api/announcements'
	first = {'id': 1, 'title': '旧公告', 'content': '内容', 'createdAt': '2025-01-01T09:30:00+08:00'}
	second = {'id': 2, 'title': '新公告', 'content': '维护', 'publishedAt': datetime.now(timezone.utc).isoformat()}
	for i, items in enumerate(([first], [second, first], [second, first])):
		site(
			('GET', path, 'expired', httpx.Response(401, json={'code': 401})),
			('GET', path, 'dashboard', ok(items)),
		)
		assert await monitor.check_once() == {'checked': 1, 'new': int(i == 1), 'failed': 0, 'unsupported': 0}
	snapshot = store.announcement_snapshot()
	assert len(snapshot['sources']) == 1 and snapshot['sources'][0]['base_url'] == RELAY
	assert [item['external_id'] for item in snapshot['items']] == ['ninek:id:2', 'ninek:id:1']
	assert snapshot['unread_count'] == 1


async def test_model_settings_and_a_complete_scheduled_send(client, store, site, monkeypatch):
	calls = site(
		('GET', BALANCE, 'dashboard', ok({'balance': '0.250000'})),
		('GET', MODELS, 'relay-key', httpx.Response(200, json={'data': [{'id': 'small'}]})),
		('POST', RESPONSES, 'relay-key', httpx.Response(200, json={
			'status': 'completed', 'id': 'resp-test', 'output_text': 'OK',
		})),
	)
	created = client.post('/api/accounts', json={
		'name': 'Example', 'base_url': RELAY, 'login_method': 'access_token', 'access_token': 'dashboard',
	}).json()['account']
	assert created['supports_chat_request'] and created['chat_request_site'] == 'NineK'
	assert not created['chat_request_enabled'] and not created['has_chat_request_api_key']
	assert created['chat_request_prompt'] == '请只回复 OK。'
	account_id = created['id']
	path = f'/api/accounts/{account_id}'
	key = {'api_key': 'relay-key', 'expected_base_url': RELAY}
	assert client.post(path + '/chat-request-models', json=key).json() == {'models': ['small']}
	assert not store.get(account_id).chat_request_api_key
	now = datetime.now(timezone.utc)
	response = client.put(path + '/chat-request-settings', json={
		**key, 'enabled': True, 'model': 'small', 'prompt': '请回答 OK',
	})
	assert response.status_code == 200 and response.json()['has_chat_request_api_key']
	assert 'relay-key' not in response.text and 'dashboard' not in client.get(path).text
	assert len(calls) == 2
	first = datetime.fromisoformat(response.json()['chat_request_next_at'])
	assert now < first <= now + timedelta(days=3, seconds=1)
	assert first.isoformat().endswith('T00:00:00+08:00')
	service = CheckInService(store)
	record = store.record_chat_request_result
	monkeypatch.setattr(store, 'record_chat_request_result', lambda aid, **kw: record(aid, now=first, **kw))
	assert not await scheduler.run_chat_requests_once(store, service, first - timedelta(seconds=1))
	assert (await scheduler.run_chat_requests_once(store, service, first))[account_id].success
	assert not await scheduler.run_chat_requests_once(store, service, first)
	assert json.loads(calls[-1].content) == {'model': 'small', 'input': '请回答 OK', 'stream': False}
	saved = store.get(account_id)
	assert saved.chat_request_status == 'success' and saved.chat_request_last_response_id == 'resp-test'
	assert datetime.fromisoformat(saved.chat_request_next_at) == first + timedelta(days=3)
	assert saved.access_token == 'dashboard' and saved.chat_request_api_key == 'relay-key'
	assert not saved.last_run_at and saved.last_quota == 0.25


async def test_only_one_fallback_for_an_empty_completion(site):
	calls = site(
		('POST', RESPONSES, 'model-key', httpx.Response(200, json={'status': 'completed', 'output': []})),
		('GET', MODELS, 'model-key', httpx.Response(200, json={'data': [{'id': 'a'}, {'id': 'b'}, {'id': 'c'}]})),
		('POST', RESPONSES, 'model-key', httpx.Response(200, json={'status': 'incomplete', 'output_text': 'partial'})),
	)
	result = await chatflows.send_prompt(API, 'model-key', 'a', 'hi')
	assert not result.success and result.fallback_used and '未返回有效' in result.error
	assert json.loads(calls[-1].content)['model'] == 'b'


@pytest.mark.parametrize('code', [401, 403, 307])
async def test_key_rejection_and_redirect_do_not_retry_or_echo_key(code, site):
	site(('POST', RESPONSES, 'relay-key', httpx.Response(
		code, headers={'Location': 'https://other.example.com/'}, json={'error': {'message': 'error: relay-key'}},
	)))
	result = await chatflows.send_prompt(RELAY, 'relay-key', 'small', 'hello')
	assert not result.success and 'relay-key' not in result.error


def test_site_change_invalidates_keys_in_both_directions_and_ignores_old_results(store, client, site):
	account = store.create(name='Example', base_url=CHATFLOWS, password='old-password', access_token='old-login')
	config = {'enabled': True, 'api_key': 'model-key', 'model': 'small', 'prompt': 'private'}
	store.update_chat_request_settings(account.id, **config)
	stamp = datetime(2026, 12, 12, tzinfo=timezone.utc)
	reserved = store.reserve_chat_request(account.id, now=stamp)
	store.update(account.id, base_url=RELAY)
	store.record_chat_request_result(
		account.id, expected_attempt_at=reserved.chat_request_last_attempt_at, success=True, response_id='old-response',
	)
	changed = store.get(account.id)
	assert not changed.chat_request_enabled and not changed.chat_request_api_key
	assert not changed.password and not changed.access_token
	assert changed.chat_request_status == 'idle' and not changed.chat_request_last_response_id
	assert not changed.chat_request_model and changed.chat_request_prompt != 'private'
	path = f'/api/accounts/{account.id}'
	assert client.post(path + '/chat-request-models', json={
		'expected_base_url': CHATFLOWS, 'api_key': 'outdated',
	}).status_code == 409
	assert client.put(path + '/chat-request-settings', json={**config, 'expected_base_url': CHATFLOWS}).status_code == 409
	assert not store.update_chat_request_settings(account.id, expected_base_url=CHATFLOWS, **config)
	assert store.update_chat_request_settings(account.id, expected_base_url=RELAY, **config)
	store.update(account.id, base_url=API)
	assert store.get(account.id).chat_request_api_key == 'model-key'
	store.update(account.id, base_url=CHATFLOWS)
	assert not store.get(account.id).chat_request_api_key
	assert not site()


def test_invalid_key_or_missing_model_cannot_enable_sending(client, store, site):
	account = store.create(name='User', base_url=RELAY, access_token='dashboard')
	path = f'/api/accounts/{account.id}'
	assert client.post(path + '/chat-request-models', json={}).status_code == 422
	assert client.post(path + '/chat-request-models', json={'api_key': 'dashboard'}).status_code == 422
	for config in (
		{'api_key': 'key\ninvalid', 'model': 'small'}, {'api_key': 'model-key'},
		{'model': 'small'}, {'model': 'small', 'api_key': 'dashboard'},
	):
		assert client.put(path + '/chat-request-settings', json={**config, 'enabled': True}).status_code == 422
	assert not store.get(account.id).chat_request_enabled and not site()


def test_invalid_login_is_rejected_and_default_prompt_is_preserved(client, store, site):
	invalid = client.post('/api/accounts', json={'name': 'A', 'base_url': RELAY, 'login_method': 'session'})
	assert invalid.status_code == 422 and not store.list()
	account = store.create(name='A', base_url=RELAY)
	result = client.put(f'/api/accounts/{account.id}/chat-request-settings', json={
		'model': 'small', 'enabled': True, 'api_key': 'relay-key',
	})
	assert result.json()['chat_request_prompt'] == '请只回复 OK。'
	assert not site()
