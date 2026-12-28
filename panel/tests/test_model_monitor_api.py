"""Model monitor routes against a temporary panel and a local model-list transport."""
from collections import deque
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from panel import sub2api
from panel.app import create_app
from panel.store import AccountStore


API = '/api/model-monitor'
SITE = 'https://relay.example.test'
KEY = 'private-model-key'
TOKEN = 'private-dashboard-token'


@pytest.fixture
def store(tmp_path):
	return AccountStore(tmp_path / 'panel.db')


@pytest.fixture
def client(store):
	service = MagicMock()
	service.delete.side_effect = lambda account_id, **kwargs: store.delete(account_id) or False
	with TestClient(create_app(store=store, service=service), base_url='http://127.0.0.1') as panel:
		yield panel


@pytest.fixture(autouse=True)
def relay(monkeypatch):
	responses = deque()
	calls = []

	def handler(request):
		calls.append(request)
		if not responses:
			pytest.fail(f'Unexpected model request to {request.url}')
		assert (request.method, str(request.url)) == ('GET', SITE + '/v1/models')
		assert request.headers.get('Authorization') == f'Bearer {KEY}'
		assert 'cookie' not in request.headers
		return responses.popleft()

	def mock_client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url, headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
			transport=httpx.MockTransport(handler), follow_redirects=True,
		)

	async def forbid_network(self, request):
		pytest.fail(f'Unexpected real HTTP request to {request.url}')

	monkeypatch.setattr(httpx.AsyncHTTPTransport, 'handle_async_request', forbid_network)
	monkeypatch.setattr(sub2api, '_client', mock_client)

	def expect(*replies):
		responses.extend(replies)
		return calls

	yield expect
	assert not responses, 'Expected model-list request was not sent'


def models(*ids):
	return httpx.Response(200, json={'object': 'list', 'data': [{'id': name} for name in ids]})


def save_key(client, key=KEY):
	response = client.put(API + '/key', json={'base_url': SITE, 'api_key': key})
	assert response.status_code == 200
	assert response.json() == {'saved': True}


def snapshot(client):
	response = client.get(API)
	assert response.status_code == 200
	assert KEY not in response.text and TOKEN not in response.text
	assert response.json()['interval_minutes'] is None
	return response.json()


def test_site_key_is_write_only_and_can_be_cleared(client, store, relay):
	store.create(name='A', base_url=SITE, access_token=TOKEN)
	store.create(name='B', base_url=SITE + '/')
	store.create(name='Other', base_url='https://other.test')
	save_key(client)
	sources = snapshot(client)['sources']
	assert len(sources) == 2
	assert {s['base_url'] for s in sources if s['has_custom_key']} == {SITE}
	assert KEY not in client.get('/api/accounts').text
	calls = relay(models('one', 'two', 'one'))
	result = client.post(API + '/check', json={'base_url': SITE})
	assert result.status_code == 200
	assert result.json() == {'checked': 1, 'new': 0, 'failed': 0, 'unsupported': 0, 'needs_key': 0}
	assert len(calls) == 1
	source = next(s for s in snapshot(client)['sources'] if s['base_url'] == SITE)
	assert source['status'] == 'success' and source['source_type']
	assert source['last_checked_at'] and source['last_success_at'] and source['last_error'] is None
	assert sorted(source['models']) == ['one', 'two']
	save_key(client, None)
	assert not any(s['has_custom_key'] for s in snapshot(client)['sources'])


def test_rejects_unknown_site_and_dashboard_token_without_sending_credentials(client, store):
	store.create(name='A', base_url=SITE)
	store.create(name='B', base_url=SITE, access_token=TOKEN)
	missing = 'https://missing.test'
	for response in (
		client.put(API + '/key', json={'base_url': missing, 'api_key': KEY}),
		client.post(API + '/check', json={'base_url': missing}),
	):
		assert response.status_code == 404
		assert KEY not in response.text
	response = client.put(API + '/key', json={'base_url': SITE, 'api_key': TOKEN})
	assert response.status_code == 422
	assert TOKEN not in response.text
	assert not snapshot(client)['sources'][0]['has_custom_key']


def test_first_scan_is_silent_and_changes_can_be_read_individually_or_together(client, store, relay):
	store.create(name='A', base_url=SITE)
	save_key(client)
	relay(models('a', 'b'), models('b', 'a', 'a'), models('b', 'c'), models('a', 'b'))
	for _ in range(2):
		assert client.post(API + '/check').json()['new'] == 0
		initial = snapshot(client)
		assert initial['items'] == [] and initial['unread_count'] == 0
	assert client.post(API + '/check').json()['new'] == 1
	changed = snapshot(client)
	assert changed['unread_count'] == 1
	item, = changed['items']
	assert item['base_url'] == SITE and item['detected_at'] and not item['is_read']
	assert item['added'] == ['c'] and item['removed'] == ['a']
	assert client.post(f"{API}/{item['id']}/read").json() == {'marked_read': True}
	assert snapshot(client)['items'][0]['is_read']
	assert client.post(API + '/99999/read').status_code == 404
	assert client.post(API + '/check').json()['new'] == 1
	assert snapshot(client)['unread_count'] == 1
	assert client.post(API + '/read-all').json() == {'marked_read': 1}
	assert client.post(API + '/read-all').json() == {'marked_read': 0}
	final = snapshot(client)
	assert final['unread_count'] == 0 and len(final['items']) == 2
	assert all(change['is_read'] for change in final['items'])


def test_errors_and_redirects_preserve_the_last_success_and_do_not_expose_the_key(client, store, relay):
	store.create(name='A', base_url=SITE, access_token=TOKEN)
	save_key(client)
	calls = relay(
		models('kept'),
		httpx.Response(401, json={'error': {'message': f'Invalid key {KEY}'}}),
		httpx.Response(307, headers={'Location': 'https://other.test/v1/models'}),
	)
	assert client.post(API + '/check').json()['failed'] == 0
	last_success = snapshot(client)['sources'][0]['last_success_at']
	for _ in range(2):
		response = client.post(API + '/check')
		assert response.json()['failed'] == 1 and response.json()['new'] == 0
		assert KEY not in response.text
		current = snapshot(client)
		assert current['items'] == [] and current['unread_count'] == 0
		source, = current['sources']
		assert source['status'] == 'error' and source['last_error']
		assert source['last_success_at'] == last_success
		assert source['models'] == ['kept']
	assert len(calls) == 3


def test_disabled_site_remains_visible_without_polling(client, store, relay):
	account = store.create(name='A', base_url=SITE)
	save_key(client)
	store.update(account.id, enabled=False)
	assert client.post(API + '/check').json()['checked'] == 0
	source, = snapshot(client)['sources']
	assert source['status'] == 'disabled' and source['has_custom_key']
	assert not relay()


def test_scheduler_checks_on_start_and_cancels_cleanly(store, relay, monkeypatch):
	import asyncio
	from threading import Event
	from panel import announcements, model_monitor, scheduler

	async def idle(*args):
		await asyncio.Event().wait()

	monkeypatch.setattr(scheduler, 'loop', idle)
	monkeypatch.setattr(scheduler, 'chat_request_loop', idle)
	monkeypatch.setattr(announcements, 'loop', idle)
	done = Event()
	original = model_monitor.ModelMonitor.check_once

	async def observe(self):
		result = await original(self)
		done.set()
		return result

	monkeypatch.setattr(model_monitor.ModelMonitor, 'check_once', observe)
	store.create(name='A', base_url=SITE)
	store.set_model_key(SITE, KEY)
	calls = relay(models('auto'))
	app = create_app(store=store, service=MagicMock(), enable_scheduler=True)
	with TestClient(app, base_url='http://127.0.0.1') as panel:
		assert done.wait(3)
		state = panel.get(API).json()
		assert state['interval_minutes'] == 15
		assert state['sources'][0]['models'] == ['auto']
	assert len(calls) == 1


@pytest.mark.parametrize('action', ['delete', 'move'])
def test_orphaned_site_loses_key_models_and_unread_changes(client, store, relay, action):
	first = store.create(name='A', base_url=SITE)
	last = store.create(name='B', base_url=SITE)
	save_key(client)
	relay(models('original'), models('new'))
	for _ in range(2):
		assert client.post(API + '/check').json()['checked'] == 1
	assert client.delete(f'/api/accounts/{first.id}?forget_profile=false').status_code == 200
	shared = snapshot(client)
	assert shared['unread_count'] == 1 and shared['sources'][0]['has_custom_key']
	path = f'/api/accounts/{last.id}'
	if action == 'delete':
		assert client.delete(path + '?forget_profile=false').status_code == 200
	else:
		assert client.put(path, json={'base_url': 'https://moved.test'}).status_code == 200
	store.create(name='Returned', base_url=SITE)
	current = snapshot(client)
	assert current['items'] == [] and current['unread_count'] == 0
	assert not any(s['has_custom_key'] or s['models'] for s in current['sources'])
