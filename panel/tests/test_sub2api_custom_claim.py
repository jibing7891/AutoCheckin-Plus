"""OpenMinds claim integration contract, exercised without a live account."""
from collections import deque

import httpx
import pytest

from panel import sub2api, sub2api_custom_claim as claim
from panel.newapi import Login

ORIGIN = 'https://openminds.one'
STATUS = '/claim/api/status'
DAILY = '/claim/api/daily'
REFRESH = '/api/v1/auth/refresh'


def response(data, status_code=200):
	return httpx.Response(status_code, json=data)


def status(*, claimed=False, balance=100.0, available=200.0, **changes):
	return response({
		'enabled': True,
		'claimed_today': claimed,
		'claimed_amount': 200 if claimed else 0,
		'balance': balance,
		'available': available,
		'target_usd': 200,
		'period_key': '2026-12-07',
		**changes,
	})


@pytest.fixture
def site(monkeypatch):
	queue = deque()
	requests = []

	def handler(request):
		requests.append(request)
		route = (request.method, request.url.path)
		assert str(request.url).startswith(ORIGIN)
		assert queue and queue[0][:2] == route, f'Unexpected request {route}'
		_, _, result = queue.popleft()
		if isinstance(result, Exception):
			raise result
		return result

	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url,
			transport=httpx.MockTransport(handler),
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		)

	monkeypatch.setattr(sub2api, '_client', client)

	def expect(*responses):
		queue.extend(responses)
		return requests

	yield expect
	assert not queue, 'Missing expected requests'


async def test_claims_once_and_confirms_status_afterward(site):
	requests = site(
		('GET', STATUS, status(balance=100, available=200)),
		('POST', DAILY, response({'amount': 200})),
		('GET', STATUS, status(claimed=True, balance=300)),
	)
	outcome = await claim.check_in(Login(base_url=ORIGIN, access_token='live-token'), STATUS, DAILY)

	assert outcome.success and outcome.checked_in is True
	assert (outcome.before_quota, outcome.after_quota, outcome.awarded) == (100, 300, 200)
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', STATUS), ('POST', DAILY), ('GET', STATUS),
	]
	assert all(request.headers['authorization'] == 'Bearer live-token' for request in requests)


async def test_already_claimed_only_reads_status(site):
	requests = site(('GET', STATUS, status(claimed=True, balance=300)))
	outcome = await claim.check_in(Login(base_url=ORIGIN, access_token='live-token'), STATUS, DAILY)

	assert outcome.success and outcome.checked_in is False
	assert outcome.after_quota == 300
	assert len(requests) == 1 and requests[0].method == 'GET'


async def test_balance_at_daily_cap_is_successful_skip_without_claim_post(site):
	requests = site(('GET', STATUS, status(balance=200, available=0)))
	outcome = await claim.check_in(Login(base_url=ORIGIN, access_token='live-token'), STATUS, DAILY)

	assert outcome.success is True
	assert outcome.checked_in is False
	assert outcome.skip_reason == 'balance_full'
	assert outcome.before_quota == outcome.after_quota == 200
	assert '余额已满' in outcome.error
	assert requests[0].method == 'GET'
	assert len(requests) == 1


async def test_balance_below_a_site_specific_cap_can_still_be_claimed(site):
	requests = site(
		('GET', STATUS, status(balance=199, available=1, target_usd=200)),
		('POST', DAILY, response({'amount': 1})),
		('GET', STATUS, status(claimed=True, balance=200, target_usd=200)),
	)
	outcome = await claim.check_in(Login(base_url=ORIGIN, access_token='live-token'), STATUS, DAILY)

	assert outcome.success and outcome.checked_in is True
	assert outcome.skip_reason is None
	assert [request.method for request in requests] == ['GET', 'POST', 'GET']


@pytest.mark.parametrize('changes', [
	{'enabled': False}, {'available': 0}, {'claimed_today': 'yes'}, {'balance': float('inf')},
])
async def test_invalid_or_ineligible_state_never_posts(site, changes):
	if changes.get('claimed_today') == 'yes':
		request = ('GET', STATUS, response({
			'enabled': True, 'claimed_today': 'yes', 'available': 200, 'balance': 50,
			'period_key': '2026-12-07',
		}))
	if changes.get('balance') == float('inf'):
		request = ('GET', STATUS, httpx.Response(200, content=b'{"enabled":true,"claimed_today":false,"available":200,"balance":1e999}'))
	else:
		request = ('GET', STATUS, status(**changes))
	site(request)
	outcome = await claim.check_in(Login(base_url=ORIGIN, access_token='live-token'), STATUS, DAILY)
	assert not outcome.success


async def test_post_timeout_is_reconciled_with_get_without_a_second_post(site):
	site(
		('GET', STATUS, status()),
		('POST', DAILY, httpx.ReadTimeout('claim response lost')),
		('GET', STATUS, status()),
	)
	outcome = await claim.check_in(Login(base_url=ORIGIN, access_token='live-token'), STATUS, DAILY)

	assert not outcome.success
	assert '尚未确认' in outcome.error


async def test_rotated_refresh_token_is_used_to_read_claim_state(site):
	requests = site(
		('GET', STATUS, httpx.Response(401, json={'error': '登录过期'})),
		('POST', REFRESH, response({'code': 0, 'data': {
			'access_token': 'fresh-token', 'refresh_token': 'rotated-refresh',
		}})),
		('GET', STATUS, status(claimed=True, balance=300)),
	)
	outcome = await claim.check_in(Login(
		base_url=ORIGIN, access_token='stale-token', session='refresh-token',
	), STATUS, DAILY)

	assert outcome.success and outcome.checked_in is False
	assert outcome.access_token == 'fresh-token'
	assert outcome.session == 'rotated-refresh'
	assert requests[-1].headers['authorization'] == 'Bearer fresh-token'
