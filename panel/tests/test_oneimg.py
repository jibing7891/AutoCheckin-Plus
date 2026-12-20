"""The OneImg portal's login and check-in contract, without an account or live calls."""
from collections import deque
import json

import httpx
import pytest

from panel import oneimg, sub2api
from panel.newapi import Login


ORIGIN = 'https://oneimg.example.test'
LOGIN_PATH = '/api/backend/api/users/login'
STATUS_PATH = '/api/backend/api/checkins/status'
CLAIM_PATH = '/api/backend/api/checkins'
PROFILE_PATH = '/api/backend/api/users/user-1/profile'


def ok(data):
	return httpx.Response(200, json={'data': data})


def status(checked=False, **changes):
	return ok({
		'enabled': True, 'checkedIn': checked, 'today': '2026-12-04',
		'rewardOptions': [], 'month': '2026-12', **changes,
	})


@pytest.fixture
def site(monkeypatch):
	queue = deque()
	requests = []
	unexpected = []

	def handler(request):
		requests.append(request)
		route = (request.method, request.url.path)
		if not queue or queue[0][:2] != route or str(request.url) != ORIGIN + request.url.path:
			unexpected.append(route)
			raise AssertionError(f'Unexpected request: {route}')
		_, _, result = queue.popleft()
		if isinstance(result, Exception):
			raise result
		return result

	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url, transport=httpx.MockTransport(handler), follow_redirects=False,
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		)

	monkeypatch.setattr(sub2api, '_client', client)

	def expect(*responses):
		queue.extend(responses)
		return requests

	yield expect
	assert not unexpected
	assert not queue, 'Missing expected HTTP requests'


def test_official_routes_are_the_only_routes_used():
	assert oneimg.LOGIN_PATH == LOGIN_PATH
	assert oneimg.STATUS_PATH == STATUS_PATH
	assert oneimg.CLAIM_PATH == CLAIM_PATH
	assert oneimg.PROFILE_PATH.format(user_id='user-1') == PROFILE_PATH


@pytest.mark.parametrize('url', [
	'http://oneimg.example.test', 'https://oneimg.example.test/checkin',
	'https://oneimg.example.test?x=1', 'https://user@oneimg.example.test',
])
async def test_non_https_roots_are_rejected_before_request(site, url):
	requests = site()
	result = await oneimg.check_in(Login(base_url=url, access_token='saved'))
	assert not result.success and result.error
	assert requests == []


@pytest.mark.parametrize('response', [
	status(checked=True),
	ok({'enabled': False, 'checkedIn': False, 'today': '2026-12-04'}),
	httpx.Response(307, headers={'Location': 'https://other.test/'}),
	httpx.Response(200, json={'data': {'enabled': True, 'checked_in_today': True}}),
])
async def test_status_reads_never_claim(site, response):
	site(('GET', STATUS_PATH, response))
	result = await oneimg.check_in(Login(base_url=ORIGIN, access_token='saved'))
	try:
		data = response.json().get('data', {})
	except ValueError:
		data = {}
	expected_success = (
		response.status_code == 200 and data.get('enabled') is True and data.get('checkedIn') is True
	)
	assert result.success is expected_success
	assert result.checked_in is False if result.success else result.checked_in is None


async def test_saved_token_checks_status_without_logging_in(site):
	requests = site(
		('GET', STATUS_PATH, status(checked=True)),
		('GET', PROFILE_PATH, ok({'credits': 32})),
	)
	result = await oneimg.check_in(Login(
		base_url=ORIGIN, login_method='access_token', access_token='saved', api_user='user-1',
	))
	assert result.success and result.checked_in is False
	assert result.after_quota == 32
	assert [request.url.path for request in requests] == [STATUS_PATH, PROFILE_PATH]
	assert all(request.headers['authorization'] == 'Bearer saved' for request in requests)


async def test_balance_refresh_reads_profile_without_claiming(site):
	requests = site(
		('GET', STATUS_PATH, status(checked=True)),
		('GET', PROFILE_PATH, ok({'credits': 32})),
	)
	result = await oneimg.read_balance(Login(
		base_url=ORIGIN, login_method='access_token', access_token='saved', api_user='user-1',
	))

	assert result.success and result.after_quota == 32
	assert [request.url.path for request in requests] == [STATUS_PATH, PROFILE_PATH]
	assert all(request.method == 'GET' for request in requests)


async def test_profile_read_failure_does_not_fail_an_already_signed_check(site):
	requests = site(
		('GET', STATUS_PATH, status(checked=True)),
		('GET', PROFILE_PATH, httpx.Response(503, json={'message': 'unavailable'})),
	)
	result = await oneimg.check_in(Login(
		base_url=ORIGIN, access_token='saved', api_user='user-1',
	))
	assert result.success and result.checked_in is False
	assert result.after_quota is None
	assert len(requests) == 2


async def test_password_login_then_claim_and_confirm(site):
	requests = site(
		('POST', LOGIN_PATH, ok({'id': 'user-1', 'token': 'fresh-token', 'credits': 100})),
		('GET', STATUS_PATH, status()),
		('POST', CLAIM_PATH, ok({
			'alreadyClaimed': False,
			'record': {'date': '2026-12-04', 'rewardCredits': 15},
			'credits': 115,
		})),
		('GET', STATUS_PATH, status(checked=True)),
	)
	result = await oneimg.check_in(Login(
		base_url=ORIGIN, login_method='password', username='user@example.test', password='secret',
	))
	assert result.success and result.checked_in is True
	assert result.awarded == 15
	assert result.access_token == 'fresh-token'
	assert result.api_user == 'user-1'
	assert result.after_quota == 115
	assert json.loads(requests[0].content) == {'email': 'user@example.test', 'password': 'secret'}
	assert requests[1].headers['authorization'] == 'Bearer fresh-token'
	assert requests[2].headers['authorization'] == 'Bearer fresh-token'
	assert json.loads(requests[2].content) == {}


async def test_password_account_with_saved_token_refreshes_missing_identity(site):
	requests = site(
		('POST', LOGIN_PATH, ok({'id': 'user-1', 'token': 'fresh-token', 'credits': 115})),
		('GET', STATUS_PATH, status(checked=True)),
		('GET', PROFILE_PATH, ok({'credits': 112})),
	)
	result = await oneimg.check_in(Login(
		base_url=ORIGIN, login_method='password', username='user@example.test', password='secret',
		access_token='saved-token',
	))
	assert result.success and result.checked_in is False
	assert result.access_token == 'fresh-token'
	assert result.api_user == 'user-1'
	assert result.after_quota == 112
	assert [request.method for request in requests] == ['POST', 'GET', 'GET']
	assert requests[1].headers['authorization'] == 'Bearer fresh-token'
	assert requests[2].headers['authorization'] == 'Bearer fresh-token'


async def test_rejected_saved_token_falls_back_to_saved_password(site):
	requests = site(
		('GET', STATUS_PATH, httpx.Response(401, json={'message': '请先登录'})),
		('POST', LOGIN_PATH, ok({'id': 'user-1', 'token': 'fresh-token', 'credits': 100})),
		('GET', STATUS_PATH, status(checked=True)),
		('GET', PROFILE_PATH, ok({'credits': 91})),
	)
	result = await oneimg.check_in(Login(
		base_url=ORIGIN, login_method='access_token', username='user@example.test',
		password='secret', access_token='expired-token',
	))
	assert result.success and result.checked_in is False
	assert result.access_token == 'fresh-token'
	assert result.after_quota == 91
	assert requests[0].headers['authorization'] == 'Bearer expired-token'
	assert all(request.headers['authorization'] == 'Bearer fresh-token' for request in requests[2:])


async def test_site_confirmation_that_was_already_claimed_is_not_double_claimed(site):
	requests = site(
		('GET', STATUS_PATH, status(checked=True)),
	)
	result = await oneimg.check_in(Login(base_url=ORIGIN, access_token='saved'))
	assert result.success and result.checked_in is False
	assert len(requests) == 1


async def test_claim_response_already_claimed_is_confirmed_by_status(site):
	requests = site(
		('GET', STATUS_PATH, status()),
		('POST', CLAIM_PATH, ok({'alreadyClaimed': True, 'record': None, 'credits': 100})),
		('GET', STATUS_PATH, status(checked=True)),
	)
	result = await oneimg.check_in(Login(base_url=ORIGIN, access_token='saved'))
	assert result.success and result.checked_in is False
	assert result.awarded is None
	assert result.after_quota == 100
	assert len([request for request in requests if request.method == 'POST']) == 1


async def test_lost_claim_response_is_reconciled_without_retrying_post(site):
	requests = site(
		('GET', STATUS_PATH, status()),
		('POST', CLAIM_PATH, httpx.ReadTimeout('response lost')),
		('GET', STATUS_PATH, status(checked=True)),
		('GET', PROFILE_PATH, ok({'credits': 115})),
	)
	result = await oneimg.check_in(Login(base_url=ORIGIN, access_token='saved', api_user='user-1'))
	assert result.success and result.checked_in is False
	assert result.after_quota == 115
	assert len([request for request in requests if request.method == 'POST']) == 1


async def test_email_verification_requirement_does_not_retry_or_claim(site):
	requests = site(('POST', LOGIN_PATH, httpx.Response(
		403, json={'message': '邮箱验证', 'data': {'verificationRequired': True}},
	)))
	result = await oneimg.check_in(Login(
		base_url=ORIGIN, login_method='password', username='user@example.test', password='secret',
	))
	assert not result.success and result.error
	assert 'secret' not in result.error
	assert all(request.method != 'POST' or request.url.path == LOGIN_PATH for request in requests)


async def test_missing_credentials_does_not_attempt_login_or_claim(site):
	requests = site()
	result = await oneimg.check_in(Login(base_url=ORIGIN))
	assert not result.success and result.error
	assert requests == []


async def test_verify_access_token_reads_status_only(site):
	requests = site(('GET', STATUS_PATH, status(checked=False)))
	assert await oneimg.verify_access_token(ORIGIN, 'saved')
	assert requests[0].headers['authorization'] == 'Bearer saved'


async def test_verify_access_token_rejects_non_json_and_unauthorized(site):
	for response in (httpx.Response(401, json={'message': '请先登录'}), httpx.Response(200, text='<html>')):
		site(('GET', STATUS_PATH, response))
		assert not await oneimg.verify_access_token(ORIGIN, 'saved')
