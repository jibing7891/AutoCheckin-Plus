from unittest.mock import AsyncMock

import httpx
import pytest

from panel import luna_checkin, newapi, sub2api, vyce
from panel.service import CheckInService
from panel.store import AccountStore


ORIGIN = 'https://freeapi.site'
STATUS = '/api/v1/user/checkin'
PROFILE = '/api/v1/user/profile'
ME = '/api/v1/auth/me'


def response(data, *, code=0, status=200):
	return httpx.Response(status, json={'code': code, 'message': 'success', 'data': data})


def state(*, enabled=True, checked=False, balance=None, amount=None):
	return response({
		'enabled': enabled,
		'checked_in_today': checked,
		'free_balance': balance,
		'amount': amount,
		'min_amount': 999,
		'max_amount': 1000,
	})


def install_transport(monkeypatch, handler):
	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url,
			transport=httpx.MockTransport(handler),
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		)

	monkeypatch.setattr(sub2api, '_client', client)


def test_normalizes_the_current_luna_checkin_fields():
	assert luna_checkin.normalize_status({
		'enabled': True,
		'checked_in_today': False,
		'free_balance': 1200,
		'amount': 999.5,
		'min_amount': 999,
		'max_amount': 1000,
	}) == {
		'enabled': True,
		'checked_in_today': False,
		'balance': 1200,
		'amount': 999.5,
		'min_amount': 999,
		'max_amount': 1000,
	}


@pytest.mark.parametrize(
	'data',
	[
		{'enabled': 1, 'checked_in_today': False},
		{'enabled': True, 'checked_in_today': None},
	],
)
def test_rejects_malformed_luna_checkin_status(data):
	with pytest.raises(ValueError, match='有效的签到状态'):
		luna_checkin.normalize_status(data)


async def test_checkin_uses_the_current_user_route_and_confirms_the_claim(monkeypatch):
	requests = []
	profile_reads = 0

	def handler(request):
		nonlocal profile_reads
		requests.append(request)
		assert request.headers['authorization'] == 'Bearer user-token'
		if request.url.path == STATUS:
			if request.method == 'GET':
				return state(checked=len([r for r in requests if r.method == 'POST']) > 0)
			return response({'amount': 999.5})
		if request.url.path == PROFILE:
			profile_reads += 1
			return response({'user': {'free_balance': 2400 if profile_reads == 1 else 3400}})
		raise AssertionError(f'unexpected request {request.method} {request.url.path}')

	install_transport(monkeypatch, handler)
	result = await luna_checkin.check_in(newapi.Login(
		base_url=ORIGIN, login_method='access_token', access_token='user-token',
	))

	assert result.success is True
	assert result.checked_in is True
	assert result.before_quota == 2400
	assert result.after_quota == 3400
	assert result.awarded == 999.5
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', STATUS), ('GET', PROFILE), ('POST', STATUS), ('GET', STATUS), ('GET', PROFILE),
	]
	assert requests[0].url.params['timezone'] == 'Asia/Shanghai'
	assert requests[2].read() == b''


async def test_already_checked_in_does_not_post(monkeypatch):
	requests = []

	def handler(request):
		requests.append(request)
		if request.url.path == STATUS:
			return state(checked=True, balance=1500)
		if request.url.path == PROFILE:
			return response({'balance': 1500})
		raise AssertionError(f'unexpected request {request.method} {request.url.path}')

	install_transport(monkeypatch, handler)
	result = await luna_checkin.check_in(newapi.Login(
		base_url=ORIGIN, login_method='access_token', access_token='user-token',
	))

	assert result.success is True and result.checked_in is False
	assert result.before_quota == result.after_quota == 1500
	assert all(request.method == 'GET' for request in requests)


async def test_status_read_uses_the_current_route_and_timezone_interceptor_is_not_required(monkeypatch):
	requests = []
	install_transport(monkeypatch, lambda request: requests.append(request) or state(balance=2250))

	async with sub2api._client(ORIGIN, 'user-token') as client:
		result = await luna_checkin.read_status(client, 'user-token')

	assert result['enabled'] is True
	assert requests[0].url.path == STATUS
	assert requests[0].url.params['timezone'] == 'Asia/Shanghai'


async def test_refresh_balance_does_not_call_the_checkin_route(monkeypatch):
	requests = []

	def handler(request):
		requests.append(request)
		assert request.url.path in (PROFILE, ME)
		return response({'user': {'free_balance': 45.25}})

	install_transport(monkeypatch, handler)
	result = await luna_checkin.read_balance(newapi.Login(
		base_url=ORIGIN, login_method='access_token', access_token='user-token',
	))

	assert result.success is True and result.after_quota == 45.25
	assert requests and all(request.method == 'GET' for request in requests)


async def test_refresh_balance_persists_rotated_credentials_and_preserves_zero_balance(monkeypatch):
	requests = []

	def handler(request):
		requests.append(request)
		if request.url.path == PROFILE and request.headers['authorization'] == 'Bearer old-token':
			return httpx.Response(401, json={'code': 401, 'message': 'expired', 'data': {}})
		assert request.url.path == PROFILE
		assert request.headers['authorization'] == 'Bearer fresh-token'
		return response({'user': {'free_balance': 0}})

	install_transport(monkeypatch, handler)
	monkeypatch.setattr(sub2api, '_refresh', AsyncMock(return_value={
		'access_token': 'fresh-token', 'refresh_token': 'rotated-refresh',
	}))
	result = await luna_checkin.read_balance(newapi.Login(
		base_url=ORIGIN, login_method='access_token', access_token='old-token', session='refresh',
	))

	assert result.success is True
	assert result.after_quota == 0
	assert result.access_token == 'fresh-token'
	assert result.session == 'rotated-refresh'
	assert len(requests) == 2


async def test_newapi_probe_recognizes_luna_before_legacy_sub2api_routes(monkeypatch):
	monkeypatch.setattr(vyce, 'looks_like_vyce', AsyncMock(return_value=False))
	legacy_probe = AsyncMock(side_effect=AssertionError('Luna must use its current route'))
	monkeypatch.setattr(sub2api, 'looks_like_sub2api', legacy_probe)

	site = await newapi.probe(ORIGIN)

	assert site.backend == 'sub2api_luna'
	assert site.status_path == STATUS
	assert site.checkin_path == STATUS
	assert site.refresh_path == f'{sub2api.API}/auth/refresh'
	assert site.quota_per_unit == 1
	legacy_probe.assert_not_awaited()


async def test_checkin_service_uses_the_luna_adapter(tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(
		name='露娜', base_url=ORIGIN, login_method='access_token', access_token='user-token',
	)
	service = CheckInService(store)
	site = newapi.SiteInfo(
		base_url=ORIGIN,
		backend='sub2api_luna',
		checkin_path=STATUS,
		status_path=STATUS,
	)
	check_in = AsyncMock(return_value=newapi.Outcome(True, checked_in=False))
	monkeypatch.setattr(newapi, 'probe', AsyncMock(return_value=site))
	monkeypatch.setattr(luna_checkin, 'check_in', check_in)

	result, selected_site = await service._attempt(account)

	assert result.success is True
	assert selected_site is site
	check_in.assert_awaited_once()
	assert check_in.await_args.args[0].base_url == ORIGIN


async def test_non_luna_origins_are_rejected_without_requests(monkeypatch):
	requests = []
	install_transport(monkeypatch, lambda request: requests.append(request) or state())
	async with sub2api._client('https://other.example') as client:
		with pytest.raises(ValueError, match='仅适用于露娜官网'):
			await luna_checkin.read_status(client, 'token')
	assert requests == []
