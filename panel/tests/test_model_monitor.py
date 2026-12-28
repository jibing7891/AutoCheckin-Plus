"""Read-only model polling, with real account storage and in-memory HTTP transports."""
from collections import deque

import httpx
import pytest
from fastapi.testclient import TestClient

from panel import model_monitor
from panel.app import create_app
from panel.service import CheckInService
from panel.store import AccountStore


SITE = 'https://relay.test'
API = '/api/model-monitor'
PRICING = SITE + '/api/pricing'
USER_MODELS = SITE + '/api/user/models'
SETTINGS = SITE + '/api/v1/settings/public'
CHANNELS = SITE + '/api/v1/channels/available'
SAMPLES = SITE + '/api/v1/channel-monitors'
MODELS = SITE + '/v1/models'


@pytest.fixture
def store(tmp_path):
	return AccountStore(tmp_path / 'panel.db')


@pytest.fixture
def monitor(store):
	return model_monitor.ModelMonitor(store)


@pytest.fixture(autouse=True)
def wire(monkeypatch):
	"""Keep both real client factories, including their different auth conventions."""
	expected = deque()
	client = httpx.AsyncClient

	def handler(request):
		if not expected:
			pytest.fail(f'Unexpected model request to {request.url}')
		url, response, auth, cookie, user = expected.popleft()
		actual = (request.method, str(request.url), request.headers.get('authorization'),
		          request.headers.get('cookie'), request.headers.get('new-api-user'))
		if actual != ('GET', url, auth, cookie, user):
			pytest.fail(f'Unexpected model request {actual!r}')
		if isinstance(response, Exception):
			raise response
		return response if isinstance(response, httpx.Response) else httpx.Response(200, json=response)

	def mock_client(**kwargs):
		kwargs.pop('proxy', None)
		return client(transport=httpx.MockTransport(handler), **kwargs)

	monkeypatch.setattr(httpx, 'AsyncClient', mock_client)

	def expect(url, response, auth=None, *, cookie=None, user=None):
		expected.append((url, response, auth, cookie, user))

	yield expect
	assert not expected, 'Missing expected model requests'


def pricing(*names):
	return {'success': True, 'data': [{'model_name': name} for name in names]}


def settings(**flags):
	return {'code': 0, 'data': {
		'site_name': 'Test', 'registration_enabled': False, 'turnstile_enabled': True, **flags,
	}}


def channels(*names):
	return {'code': 0, 'data': [{'platforms': [
		{'supported_models': [{'name': name} for name in names]},
		{'supported_models': [{'name': 'shared'}]},
	]}]}


async def test_site_baseline_order_changes_and_last_account_cleanup(store, monitor, wire):
	first = store.create(name='First', base_url=SITE)
	last = store.create(name='Last', base_url=SITE + '/')
	store.create(name='Disabled', base_url='https://disabled.test', enabled=False)
	assert [s['status'] for s in store.model_snapshot()['sources']] == ['pending', 'disabled']
	for names, changed in [(('b', 'a', 'b'), 0), ((' a ', 'b'), 0), (('b', 'c'), 1)]:
		wire(PRICING, pricing(*names))
		stats = await monitor.check_once()
		assert (stats['checked'], stats['new']) == (1, changed)
	reopened = AccountStore(store.db_path)
	snapshot = reopened.model_snapshot()
	assert snapshot['sources'][0]['models'] == ['b', 'c']
	assert snapshot['unread_count'] == 1
	item, = snapshot['items']
	assert (item['added'], item['removed'], item['source_type']) == (['c'], ['a'], 'newapi')
	reopened.delete(first.id)
	assert reopened.model_snapshot()['unread_count'] == 1
	reopened.update(last.id, base_url='https://moved.test')
	assert reopened.model_snapshot()['items'] == []
	assert SITE not in reopened.model_targets()


async def test_newapi_user_catalog_keeps_its_scope_on_expiry_and_new_owner(store, monitor, wire):
	first = store.create(name='First', base_url=SITE, access_token='login-token', session='unused', api_user='23')
	store.create(name='Second', base_url=SITE, session='website-cookie')
	wire(PRICING, pricing('public'))
	wire(USER_MODELS, {'success': True, 'data': ['private', {'model_name': 'a'}]}, 'login-token', user='23')
	assert (await monitor.check_once())['new'] == 0
	source, = store.model_snapshot()['sources']
	assert (source['source_type'], source['models']) == ('newapi_user', ['a', 'private'])
	for reply in (httpx.Response(401), {'success': True, 'data': ['a', 'echo-login-token']}):
		wire(PRICING, pricing('public'))
		wire(USER_MODELS, reply, 'login-token', user='23')
		assert (await monitor.check_once())['failed'] == 1
		latest, = store.model_snapshot()['sources']
		assert latest['models'] == source['models']
		assert latest['last_success_at'] == source['last_success_at']
		assert 'login-token' not in str(latest)
	store.update(first.id, enabled=False)
	wire(PRICING, pricing('public'))
	wire(USER_MODELS, {'success': True, 'data': ['other']}, cookie='session=website-cookie')
	await monitor.check_once()
	latest, = store.model_snapshot()['sources']
	assert (latest['account_name'], latest['models'], latest['last_error']) == ('Second', ['other'], None)
	assert not store.model_snapshot()['items']


@pytest.mark.parametrize('bad', [
	pricing(), pricing('a', None), pricing('a', ' '), {**pricing('a'), 'has_more': True},
	{'success': False, 'data': []}, httpx.ReadTimeout('private'), httpx.Response(200, text='<html>'),
])
async def test_unusable_pricing_does_not_remove_models(store, monitor, wire, bad):
	store.create(name='Test', base_url=SITE)
	wire(PRICING, pricing('a', 'b'))
	await monitor.check_once()
	wire(PRICING, bad)
	await monitor.check_once()
	snapshot = store.model_snapshot()
	source, = snapshot['sources']
	assert source['models'] == ['a', 'b'] and source['status'] in ('error', 'needs_key')
	assert source['last_error'] and 'private' not in source['last_error']
	assert not snapshot['items']
	wire(PRICING, pricing('b'))
	assert (await monitor.check_once())['new'] == 1
	assert store.model_snapshot()['items'][0]['removed'] == ['a']


async def test_sub2api_channels_empty_disabled_and_samples_switch_quietly(store, monitor, wire):
	store.create(name='Sub2', base_url=SITE, access_token='dashboard', session='refresh')
	available = settings(available_channels_enabled=True, channel_monitor_enabled=True)
	wire(PRICING, httpx.Response(404))
	wire(SETTINGS, available)
	wire(CHANNELS, channels('shared', 'private'), 'Bearer dashboard')
	await monitor.check_once()
	first, = store.model_snapshot()['sources']
	assert (first['source_type'], first['models']) == ('sub2api', ['private', 'shared'])
	for bad in (
		{'code': 0, 'data': []}, {'code': 0, 'data': [{'platforms': [{}]}]},
		{**channels('a'), 'code': 403}, channels(None), httpx.Response(401),
	):
		wire(SETTINGS, available)
		wire(CHANNELS, bad, 'Bearer dashboard')
		await monitor.check_once()
		latest, = store.model_snapshot()['sources']
		assert latest['models'] == first['models'] and latest['last_success_at'] == first['last_success_at']
		assert latest['last_error']
	sample = {'primary_model': 'sample', 'extra_models': [{'model': 'other', 'status': 'down'}]}
	for row in [sample, {**sample, 'extra_models': [{}]}]:
		wire(SETTINGS, settings(channel_monitor_enabled=True))
		wire(SAMPLES, {'code': 0, 'data': {'items': [row]}}, 'Bearer dashboard')
		await monitor.check_once()
		latest, = store.model_snapshot()['sources']
		assert (latest['source_type'], latest['models']) == ('channel_monitor', ['other', 'sample'])
	assert latest['status'] == 'error'
	assert not store.model_snapshot()['items']


async def test_public_fallback_has_no_dashboard_credentials(store, monitor, wire):
	store.create(name='Test', base_url=SITE, access_token='login', password='password', session='session')
	for reply, status in [(httpx.Response(401), 'needs_key'), ({'data': [{'id': 'open'}]}, 'success')]:
		wire(PRICING, httpx.Response(404))
		wire(SETTINGS, settings(available_channels_enabled=False))
		wire(MODELS, reply)
		await monitor.check_once()
		source, = store.model_snapshot()['sources']
		assert source['source_type'] == 'public' and source['status'] == status


async def test_newapi_pool_catalog_and_expired_account_fallback(store, monitor, wire):
	store.create(name='First', base_url=SITE, access_token='expired')
	store.create(name='Second', base_url=SITE, access_token='current')
	for index, ids in enumerate([['shared', 'small'], ['shared', 'large']]):
		wire(PRICING, {'success': True, 'data': {'subscription_plans': []}})
		if not index:
			wire(USER_MODELS, httpx.Response(401, json={'success': False}), 'expired')
		wire(USER_MODELS, {'success': True, 'data': {
			'models': ids, 'items': [{'model_name': name} for name in ids], 'pool_id': 5,
		}}, 'current')
		assert (await monitor.check_once())['new'] == index
	snapshot = store.model_snapshot()
	assert snapshot['sources'][0]['account_name'] == 'Second'
	assert snapshot['items'][0]['removed'] == ['small']


async def test_sub2api_public_plaza_takes_precedence_over_monitor_samples(store, monitor, wire):
	store.create(name='Test', base_url=SITE, access_token='dashboard')
	wire(PRICING, httpx.Response(404))
	wire(SETTINGS, settings(model_plaza_enabled=True, model_plaza_require_auth=False, channel_monitor_enabled=True))
	wire(SITE + '/api/v1/model-plaza', {'code': 0, 'data': {'groups': [
		{'models': [{'name': 'standard'}]}, {'models': [{'name': 'standard'}, {'name': 'fast'}]},
	]}})
	assert (await monitor.check_once())['failed'] == 0
	source, = store.model_snapshot()['sources']
	assert source['source_type'] == 'model_plaza' and source['models'] == ['fast', 'standard']


async def test_sub2api_uses_second_enabled_account_on_expiry_without_rotating_sessions(store, monitor, wire):
	first = store.create(name='First', base_url=SITE, access_token='expired', session='refresh')
	store.create(name='Second', base_url=SITE, access_token='current')
	wire(PRICING, httpx.Response(404))
	wire(SETTINGS, settings(available_channels_enabled=True))
	wire(CHANNELS, httpx.Response(401, json={'code': 'TOKEN_EXPIRED'}), 'Bearer expired')
	wire(CHANNELS, channels('large'), 'Bearer current')
	await monitor.check_once()
	source, = store.model_snapshot()['sources']
	assert source['status'] == 'success' and source['account_name'] == 'Second'
	assert store.get(first.id).session == 'refresh'


async def test_ninek_aliases_share_saved_key_and_rotation_resets_baseline(store, monitor, wire):
	site = 'https://ninek.eu.cc'
	account = store.create(name='Main', base_url=site + '/relay', access_token='dashboard')
	store.create(name='Other', base_url=site + '/api/v1')
	for key, model in [('old-key', 'a'), ('new-key', 'b')]:
		store.update_chat_request_settings(account.id, enabled=False, model='', api_key=key, prompt='test')
		wire(site + '/api/v1/models', {'data': [{'id': model}]}, f'Bearer {key}')
		assert (await monitor.check_once())['checked'] == 1
		source, = store.model_snapshot()['sources']
		assert (source['source_type'], source['models']) == ('gateway', [model])
		assert key not in str(source)
	assert not store.model_snapshot()['items']


async def test_custom_key_overrides_but_does_not_modify_the_scheduled_request(store, monitor, wire):
	site = 'https://ai.chatflowsai.com'
	account = store.create(name='Chatflows', base_url=site)
	store.update_chat_request_settings(account.id, enabled=True, model='scheduled', api_key='chat-key', prompt='test')
	before = store.get(account.id)
	for key, model in [('monitor-key', 'first'), ('replacement-key', 'second'), (None, 'scheduled')]:
		assert store.set_model_key(site, key)
		wire(site + '/v1/models', {'data': [{'id': model}]}, f"Bearer {key or 'chat-key'}")
		assert (await monitor.check_once())['new'] == 0
		source, = store.model_snapshot()['sources']
		assert source['models'] == [model] and source['has_custom_key'] == bool(key)
	assert store.get(account.id) == before


async def test_unrecognized_paths_and_non_https_sites_are_not_polled(store, monitor):
	for url in ['https://relay.test/dashboard', 'http://relay.test']:
		store.create(name='Test', base_url=url, access_token='login')
		with pytest.raises(ValueError):
			store.set_model_key(url, 'model-key')
	assert (await monitor.check_once())['unsupported'] == 2


def test_custom_key_api_checks_one_site_and_acknowledges_changes(store, wire):
	store.create(name='Other', base_url='https://other.test', access_token='login', session='cookie', password='password')
	store.create(name='Test', base_url=SITE)
	app = create_app(store=store, service=CheckInService(store))
	with TestClient(app, base_url='http://127.0.0.1') as client:
		def key(value):
			return client.put(API + '/key', json={'base_url': SITE, 'api_key': value})

		for invalid in ['login', 'password', 'cookie', 'invalid key']:
			assert key(invalid).status_code == 422
		assert client.post(API + '/check', json={'base_url': 'https://unknown.test'}).status_code == 404
		assert key('model-secret').json() == {'saved': True}
		for name in ['a', 'b', 'c']:
			wire(MODELS, {'data': [{'id': name}]}, 'Bearer model-secret')
			assert client.post(API + '/check', json={'base_url': SITE}).json()['checked'] == 1
		wire(MODELS, httpx.Response(307, headers={'location': 'https://other.test/v1/models'}), 'Bearer model-secret')
		assert client.post(API + '/check', json={'base_url': SITE}).json()['failed'] == 1
		response = client.get(API)
		assert 'model-secret' not in response.text
		snapshot = response.json()
		assert snapshot['unread_count'] == 2 and snapshot['interval_minutes'] is None
		source = snapshot['sources'][1]
		assert source['has_custom_key'] and source['models'] == ['c'] and source['status'] == 'error'
		assert client.post(f"{API}/{snapshot['items'][0]['id']}/read").status_code == 200
		assert client.post(API + '/read-all').json() == {'marked_read': 1}
		assert client.get(API).json()['unread_count'] == 0
		assert key(None).status_code == 200
		assert not client.get(API).json()['sources'][1]['has_custom_key']


@pytest.mark.parametrize('change', ['delete', 'disable', 'move', 'rotate', 'newer'])
def test_stale_scan_cannot_replace_a_newer_state(store, change):
	account = store.create(name='Test', base_url=SITE)
	store.set_model_key(SITE, 'old-key')
	target = store.model_targets()[SITE]
	if change == 'delete':
		store.delete(account.id)
	elif change == 'disable':
		store.update(account.id, enabled=False)
	elif change == 'move':
		store.update(account.id, base_url='https://moved.test')
	elif change == 'rotate':
		store.set_model_key(SITE, 'new-key')
	else:
		store.save_model_scan(target, 'custom', 'success', models=('new',))
	before = store.model_snapshot()
	assert store.save_model_scan(target, 'custom', 'success', models=('stale',)) is None
	assert store.model_snapshot() == before
