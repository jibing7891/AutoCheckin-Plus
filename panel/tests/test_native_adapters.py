"""Native daily-reward contracts against MockTransport; no browser or live network."""
import json

import httpx
import pytest

from panel import sub2api, vyce
from panel.newapi import Login


SITE = 'https://native.test'


@pytest.fixture
def wire_transport(monkeypatch):
	"""Keep each adapter's real headers/cookies; replace only HTTP transport."""
	real_client = httpx.AsyncClient

	def wire(handler):
		def client(*args, **kwargs):
			kwargs['transport'] = httpx.MockTransport(handler)
			kwargs['proxy'] = None
			kwargs['trust_env'] = False
			return real_client(*args, **kwargs)
		monkeypatch.setattr(httpx, 'AsyncClient', client)

	return wire


@pytest.mark.parametrize('already_claimed', [True, False], ids=['already-today-no-post', 'claim-updates-balance'])
async def test_vyce_daily_reward_uses_native_status_and_balance(wire_transport, already_claimed):
	requests = []
	balance = 12.50
	claimed = already_claimed

	def handler(request):
		nonlocal balance, claimed
		assert request.url.host == 'native.test'
		assert request.headers['cookie'] == 'session=test-session'
		assert request.headers['origin'] == SITE
		step = (request.method, request.url.path)
		requests.append(step)
		if step == ('GET', '/user/daily-reward'):
			return httpx.Response(200, json={'canClaim': not claimed, 'rewardAmount': 2.25})
		if step == ('GET', '/user/balance'):
			return httpx.Response(200, json={'totalBalance': balance})
		if step == ('POST', '/user/daily-reward/claim'):
			assert not claimed, 'must not claim again after the server says today is done'
			assert request.content == b''
			claimed = True
			balance += 2.25
			return httpx.Response(200, json={'success': True})
		raise AssertionError(f'unexpected native request: {step}')

	wire_transport(handler)
	result = await vyce.check_in(Login(base_url=SITE, session='test-session'))

	assert result.success is True
	assert result.checked_in is (not already_claimed)
	assert result.error is None
	assert result.session == 'test-session'
	assert result.before_quota == 12.50
	assert result.after_quota == (12.50 if already_claimed else 14.75)
	assert result.delta == (0.0 if already_claimed else 2.25)
	assert result.awarded == (None if already_claimed else 2.25)
	expected = [('GET', '/user/daily-reward'), ('GET', '/user/balance')]
	if not already_claimed:
		expected += [('POST', '/user/daily-reward/claim'), ('GET', '/user/balance')]
	assert requests == expected


async def test_vyce_balance_refresh_never_reads_or_claims_daily_reward(wire_transport):
	requests = []

	def handler(request):
		requests.append((request.method, request.url.path))
		assert request.headers['cookie'] == 'session=test-session'
		if request.url.path == '/user/balance':
			return httpx.Response(200, json={'totalBalance': 12.5})
		raise AssertionError(f'unexpected native request: {request.url.path}')

	wire_transport(handler)
	result = await vyce.read_balance(Login(base_url=SITE, session='test-session'))

	assert result.success and result.after_quota == 12.5
	assert requests == [('GET', '/user/balance')]


@pytest.mark.parametrize('already_claimed', [True, False], ids=['already-today-no-post', 'claim-updates-balance'])
async def test_sub2api_checkin_uses_native_status_and_balance(wire_transport, already_claimed):
	requests = []
	balance = 8.25
	claimed = already_claimed

	def handler(request):
		nonlocal balance, claimed
		assert request.url.host == 'native.test'
		assert request.headers['authorization'] == 'Bearer test-access'
		assert request.headers['x-user-ui-request'] == '1'
		step = (request.method, request.url.path)
		requests.append(step)
		if step == ('GET', '/api/v1/check-in/status'):
			return httpx.Response(200, json={'data': {
				'enabled': True, 'checked_in_today': claimed, 'turnstile_required': False,
				'free_balance': balance, 'today_reward': 1.50 if claimed else 0, 'user_id': 7,
			}})
		if step == ('POST', '/api/v1/check-in'):
			assert not claimed, 'must not claim again after the server says today is done'
			assert json.loads(request.content) == {'turnstile_token': ''}
			claimed = True
			balance += 1.50
			# The fresh balance must come from the follow-up status, not a fabricated POST value.
			return httpx.Response(200, json={'data': {'reward_amount': 1.50}})
		raise AssertionError(f'unexpected native request: {step}')

	wire_transport(handler)
	result = await sub2api.check_in(Login(base_url=SITE, access_token='test-access', session='test-refresh'))

	assert result.success is True
	assert result.checked_in is (not already_claimed)
	assert result.error is None
	assert result.session == 'test-refresh'
	assert result.access_token == 'test-access'
	assert result.before_quota == 8.25
	assert result.after_quota == (8.25 if already_claimed else 9.75)
	assert result.delta == (0.0 if already_claimed else 1.50)
	assert result.awarded == (None if already_claimed else 1.50)
	expected = [('GET', '/api/v1/check-in/status')]
	if not already_claimed:
		expected += [('POST', '/api/v1/check-in'), ('GET', '/api/v1/check-in/status')]
	else:
		assert result.api_user == '7'
	assert requests == expected


async def test_sub2api_balance_refresh_reads_auth_me_without_checkin(wire_transport):
	requests = []

	def handler(request):
		step = (request.method, request.url.path)
		requests.append(step)
		assert request.headers['authorization'] == 'Bearer test-access'
		if step == ('GET', '/api/v1/auth/me'):
			return httpx.Response(200, json={'data': {'balance': 5.0, 'free_balance': 4.5}})
		raise AssertionError(f'unexpected native request: {step}')

	wire_transport(handler)
	result = await sub2api.read_balance(Login(base_url=SITE, access_token='test-access'))

	assert result.success and result.after_quota == 4.5
	assert requests == [('GET', '/api/v1/auth/me')]


async def test_sub2api_balance_refresh_persists_rotated_refresh_credentials(wire_transport):
	requests = []

	def handler(request):
		step = (request.method, request.url.path)
		requests.append(step)
		if step == ('GET', '/api/v1/auth/me') and request.headers.get('authorization') == 'Bearer expired':
			return httpx.Response(401, json={'message': 'expired'})
		if step == ('POST', '/api/v1/auth/refresh'):
			assert json.loads(request.content) == {'refresh_token': 'old-refresh'}
			return httpx.Response(200, json={'data': {
				'access_token': 'fresh', 'refresh_token': 'rotated-refresh',
			}})
		if step == ('GET', '/api/v1/auth/me') and request.headers.get('authorization') == 'Bearer fresh':
			return httpx.Response(200, json={'data': {'free_balance': 6.25}})
		raise AssertionError(f'unexpected native request: {step}')

	wire_transport(handler)
	result = await sub2api.read_balance(Login(
		base_url=SITE, access_token='expired', session='old-refresh',
	))

	assert result.success and result.after_quota == 6.25
	assert (result.access_token, result.session) == ('fresh', 'rotated-refresh')
	assert requests == [
		('GET', '/api/v1/auth/me'), ('POST', '/api/v1/auth/refresh'), ('GET', '/api/v1/auth/me'),
	]


async def test_sub2api_plain_password_login_reuses_returned_tokens(wire_transport):
	steps = []
	def handler(request):
		steps.append((request.method, request.url.path))
		assert request.url.host == 'native.test'
		if request.url.path.endswith('/settings/public'):
			return httpx.Response(200, json={'data': {'turnstile_enabled': False}})
		if request.url.path.endswith('/auth/login'):
			assert json.loads(request.content) == {'email': 'demo@example.test', 'password': 'test-password', 'turnstile_token': ''}
			return httpx.Response(200, json={'data': {'access_token': 'access', 'refresh_token': 'refresh'}})
		assert request.headers['authorization'] == 'Bearer access'
		return httpx.Response(200, json={'data': {'checked_in_today': True}})

	wire_transport(handler)
	result = await sub2api.check_in(Login(base_url=SITE, username='demo@example.test', password='test-password'))
	assert result.success and not result.checked_in
	assert (result.access_token, result.session) == ('access', 'refresh')
	assert steps == [('GET', '/api/v1/settings/public'), ('POST', '/api/v1/auth/login'), ('GET', '/api/v1/check-in/status')]


@pytest.mark.parametrize('stage', ['settings-redirect', 'login-redirect', 'login-rejected'])
async def test_sub2api_plain_password_login_errors(wire_transport, stage):
	def handler(request):
		assert request.url.host == 'native.test'
		if request.method == 'GET' and stage != 'settings-redirect':
			return httpx.Response(200, json={'data': {'turnstile_enabled': False}})
		if stage == 'login-rejected':
			return httpx.Response(401)
		return httpx.Response(307, headers={'location': 'https://other.test/redirected'})

	wire_transport(handler)
	result = await sub2api.check_in(Login(base_url=SITE, username='user', password='test-password'))
	assert not result.success
	assert ('401' if stage == 'login-rejected' else '重定向') in result.error


@pytest.mark.parametrize('settings', [{}, {'turnstile_enabled': True}, {'turnstile_enabled': 0}, {'turnstile_enabled': 'false'}])
async def test_sub2api_needs_explicit_permission_for_plain_password(wire_transport, settings):
	def handler(request):
		assert request.method == 'GET'
		return httpx.Response(200, json={'data': settings})

	wire_transport(handler)
	assert await sub2api._password_login(SITE, 'user', 'test-password') is None
	with pytest.raises(ValueError, match='HTTPS'):
		await sub2api._password_login('http://native.test', 'user', 'test-password')
