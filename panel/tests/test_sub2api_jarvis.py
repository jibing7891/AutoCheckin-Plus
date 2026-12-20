import json

import httpx
import pytest

from panel import sub2api, sub2api_calendar, sub2api_jarvis as jarvis
from panel.newapi import Login

ORIGIN = 'https://jarvisai.to'
TODAY = '20261213'


def status_body(*, done=False, banned=False, today=TODAY, amount=300, streak=1, user_id=7):
	return {
		'user': {'id': user_id, 'name': 'member', 'banned': banned},
		'checkin': {
			'done': done, 'amount': amount, 'streak': streak, 'tomorrow': 320,
			'ladder': [300, 320, 340, 360, 380, 400, 420], 'month': [], 'today': today,
		},
	}


@pytest.fixture
def wire(monkeypatch):
	def install(handler):
		def make_client(base_url, access_token=None):
			return httpx.AsyncClient(
				base_url=base_url,
				transport=httpx.MockTransport(handler),
			)
		monkeypatch.setattr(sub2api, '_client', make_client)
	return install


def test_jarvis_requires_its_advertised_perks_page():
	public = {'custom_menu_items': [{'id': 'perks', 'url': f'{ORIGIN}/perks/'}]}
	assert jarvis.paths_from_public_menu(ORIGIN, public) == (jarvis.STATUS_PATH, jarvis.CLAIM_PATH)
	assert jarvis.paths_from_public_menu(ORIGIN + '/', public) == (jarvis.STATUS_PATH, jarvis.CLAIM_PATH)
	assert jarvis.paths_from_public_menu('http://jarvisai.to', public) is None
	assert jarvis.paths_from_public_menu('https://other.test', public) is None
	assert jarvis.paths_from_public_menu(ORIGIN, {'custom_menu_items': [
		{'id': 'other', 'url': f'{ORIGIN}/perks/'},
	]}) is None


@pytest.mark.parametrize('message', ['请先登录', 'Login required'])
async def test_status_route_is_confirmed_by_the_unauthenticated_json_response(wire, message):
	requests = []

	def handler(request):
		requests.append(request)
		assert request.method == 'GET'
		assert 'Authorization' not in request.headers
		return httpx.Response(401, json={'error': message})

	wire(handler)
	async with sub2api._client(ORIGIN) as client:
		assert await jarvis.route_is_available(client)
	assert requests[0].url.path == jarvis.STATUS_PATH


async def test_transient_status_probe_does_not_mark_the_site_unavailable(wire):
	wire(lambda request: httpx.Response(503, json={'error': 'try again'}))
	async with sub2api._client(ORIGIN) as client:
		with pytest.raises(RuntimeError, match='Sub2API.*503'):
			await jarvis.route_is_available(client)


async def test_claim_confirms_status_and_records_reward_and_balance(wire):
	state = {'done': False, 'balance': 500}
	requests = []

	def handler(request):
		requests.append(request)
		if request.url.path == jarvis.STATUS_PATH:
			assert request.method == 'GET'
			assert request.headers['Authorization'] == 'Bearer access'
			return httpx.Response(200, json=status_body(done=state['done'], streak=2))
		if request.url.path == f'{sub2api.API}/auth/me':
			assert request.headers['Authorization'] == 'Bearer access'
			return httpx.Response(200, json={'code': 0, 'data': {'balance': state['balance']}})
		if request.url.path == jarvis.CLAIM_PATH:
			assert request.method == 'POST'
			assert request.headers['Authorization'] == 'Bearer access'
			assert request.content == b''
			state.update(done=True, balance=800)
			return httpx.Response(200, json={'amount': 300, 'streak': 3})
		pytest.fail(f'Unexpected request {request.method} {request.url.path}')

	wire(handler)
	outcome = await jarvis.check_in(Login(base_url=ORIGIN, access_token='access'))

	assert outcome.success and outcome.checked_in
	assert (outcome.before_quota, outcome.after_quota, outcome.awarded) == (500, 800, 300)
	assert [request.url.path for request in requests].count(jarvis.CLAIM_PATH) == 1


async def test_already_claimed_or_banned_account_does_not_post(wire):
	for body, banned in ((status_body(done=True), False), (status_body(banned=True), True)):
		requests = []

		def handler(request):
			requests.append(request)
			if request.url.path == jarvis.STATUS_PATH:
				return httpx.Response(200, json=body)
			if request.url.path == f'{sub2api.API}/auth/me':
				return httpx.Response(200, json={'code': 0, 'data': {'balance': 500}})
			pytest.fail(f'Unexpected request {request.method} {request.url.path}')

		wire(handler)
		outcome = await jarvis.check_in(Login(base_url=ORIGIN, access_token='access'))
		assert outcome.success is (not banned)
		assert not outcome.checked_in
		assert (outcome.error is not None) is banned
		assert all(request.url.path != jarvis.CLAIM_PATH for request in requests)


async def test_a_lost_claim_response_is_confirmed_without_repeating_post(wire):
	state = {'done': False}
	posts = 0

	def handler(request):
		nonlocal posts
		if request.url.path == jarvis.STATUS_PATH:
			return httpx.Response(200, json=status_body(done=state['done']))
		if request.url.path == f'{sub2api.API}/auth/me':
			return httpx.Response(200, json={'code': 0, 'data': {'balance': 500}})
		if request.url.path == jarvis.CLAIM_PATH:
			posts += 1
			state['done'] = True
			raise httpx.ReadTimeout('claim response lost', request=request)
		pytest.fail(f'Unexpected request {request.method} {request.url.path}')

	wire(handler)
	outcome = await jarvis.check_in(Login(base_url=ORIGIN, access_token='access'))

	assert outcome.success and not outcome.checked_in
	assert posts == 1


async def test_refresh_token_rotation_is_returned_for_service_to_save(wire, monkeypatch):
	state = {'done': False, 'balance': 500}
	requests = []

	def handler(request):
		requests.append(request)
		if request.url.path == jarvis.STATUS_PATH:
			if request.headers['Authorization'] == 'Bearer old':
				return httpx.Response(401, json={'error': '令牌已过期'})
			assert request.headers['Authorization'] == 'Bearer fresh'
			return httpx.Response(200, json=status_body(done=state['done']))
		if request.url.path == f'{sub2api.API}/auth/refresh':
			assert request.method == 'POST'
			assert json.loads(request.content) == {'refresh_token': 'refresh-old'}
			return httpx.Response(200, json={'code': 0, 'data': {
				'access_token': 'fresh', 'refresh_token': 'refresh-new',
				'user': {'id': 7, 'email': 'member@example.test'},
			}})
		if request.url.path == f'{sub2api.API}/auth/me':
			return httpx.Response(200, json={'code': 0, 'data': {'balance': state['balance']}})
		if request.url.path == jarvis.CLAIM_PATH:
			state.update(done=True, balance=800)
			return httpx.Response(200, json={'amount': 300, 'streak': 2})
		pytest.fail(f'Unexpected request {request.method} {request.url.path}')

	wire(handler)
	outcome = await jarvis.check_in(Login(
		base_url=ORIGIN, access_token='old', session='refresh-old', username='member@example.test',
	))

	assert outcome.success and outcome.access_token == 'fresh' and outcome.session == 'refresh-new'
	assert requests[0].url.path == jarvis.STATUS_PATH


async def test_password_login_uses_the_existing_browser_fallback(wire, monkeypatch):
	state = {'done': False}
	requests = []

	async def login_with_password(login, *, browser_fallback=True):
		assert browser_fallback is True
		return {
			'access_token': 'new-access', 'refresh_token': 'new-refresh',
			'user': {'id': 7, 'email': login.username},
		}

	monkeypatch.setattr(sub2api, 'login_with_password', login_with_password)

	def handler(request):
		requests.append(request)
		if request.url.path == jarvis.STATUS_PATH:
			if request.headers['Authorization'] == 'Bearer new-access':
				return httpx.Response(200, json=status_body(done=state['done']))
			return httpx.Response(401, json={'error': '请先登录'})
		if request.url.path == f'{sub2api.API}/auth/me':
			return httpx.Response(200, json={'code': 0, 'data': {'balance': 500}})
		if request.url.path == jarvis.CLAIM_PATH:
			state['done'] = True
			return httpx.Response(200, json={'amount': 300, 'streak': 2})
		pytest.fail(f'Unexpected request {request.method} {request.url.path}')

	wire(handler)
	outcome = await jarvis.check_in(Login(
		base_url=ORIGIN, login_method='password', username='member@example.test', password='pw',
	))

	assert outcome.success and outcome.access_token == 'new-access' and outcome.session == 'new-refresh'
	assert outcome.api_user == '7'
	assert requests[-1].url.path == f'{sub2api.API}/auth/me'
