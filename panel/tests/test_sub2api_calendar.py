"""Sub2API calendar and dashboard authentication contracts, using an arbitrary site."""
from collections import deque
import json

import httpx
import pytest

from panel import sub2api, sub2api_calendar as calendar
from panel.newapi import Login


ORIGIN = 'https://calendar.example.test:9443'
APIKEY_CASA = 'https://apikey.casa'
STATUS = '/api/checkin/status'
CLAIM = '/api/checkin'
REFRESH = '/api/v1/auth/refresh'
SETTINGS = '/api/v1/settings/public'
LOGIN = '/api/v1/auth/login'
PROFILE = '/api/v1/auth/me'
DASHBOARD = '/api/v1/user/checkin'
HIYO = '/api/v1/checkin'
REDEEM_CHECKIN = '/api/v1/redeem/checkin'


def ok(data):
	return httpx.Response(200, json={'code': 0, 'data': data})


def status(checked=False, **changes):
	return ok({
		'enabled': True, 'can_checkin': not checked, 'checked_in': checked,
		'period_key': '2026-12-03', 'month': '2026-12', 'amount': 1.5, **changes,
	})


def chatflows_status(checked=False, **changes):
	return ok({
		'can_checkin': not checked,
		'checked_in': checked,
		'period_key': '2026-12-06',
		'amount': 50,
		'balance': 130 if not checked else 180,
		'next_reset_at': '2026-12-07T12:00:00+08:00',
		'reset_hour': 12,
		'timezone': 'Asia/Shanghai',
		**changes,
	})


def redeem_status(*, checked=False, enabled=True, date='2026-12-07', reward=50, balance=100, **changes):
	return ok({
		'enabled': enabled,
		'checked_in': checked,
		'date': date,
		'reward': reward,
		'balance': balance,
		**changes,
	})


@pytest.fixture
def origin():
	return ORIGIN


@pytest.fixture
def site(monkeypatch, origin):
	queue = deque()
	requests = []
	unexpected = []

	def handler(request):
		requests.append(request)
		route = (request.method, request.url.path)
		if not queue or queue[0][:2] != route or str(request.url).split('?', 1)[0] != origin + request.url.path:
			unexpected.append(route)
			raise AssertionError(f'Unexpected request: {route}')
		expected = queue.popleft()
		_, _, result = expected[:3]
		if len(expected) > 3:
			assert dict(request.url.params) == {key: str(value) for key, value in expected[3].items()}
		if isinstance(result, Exception):
			raise result
		return result

	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url, transport=httpx.MockTransport(handler), follow_redirects=True,
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		)

	async def no_browser(*args, **kwargs):
		pytest.fail('The calendar must stop if interactive verification is required')

	monkeypatch.setattr(sub2api, '_client', client)
	monkeypatch.setattr(sub2api, 'browser_login', no_browser)

	def expect(*responses):
		queue.extend(responses)
		return requests

	yield expect
	assert not unexpected
	assert not queue, 'Missing expected HTTP requests'


@pytest.mark.parametrize('url', [ORIGIN, ORIGIN + '/', 'https://sub.omniai.cc', 'https://[::1]:8443'])
def test_root_accepted(url):
	assert calendar.is_https_root(url)


@pytest.mark.parametrize('url', [
	'http://example.test', 'https://a:65536', 'https://a:0', 'https://a:bad',
	'https://good.example@other.test', 'https://@other.test', 'https:// /', 'https://bad%2ehost',
	'https://host..name', 'https://[::1]invalid', 'https://a\\b', 'https:///checkin',
	ORIGIN + '/checkin/', ORIGIN + '?source=web', ORIGIN + '/#calendar', ORIGIN + '?',
])
async def test_invalid_origins_and_nonroot_urls_get_no_credentials(site, url):
	assert not calendar.is_https_root(url)
	requests = site()
	result = await calendar.check_in(Login(base_url=url, access_token='saved', username='name', password='pass'))
	assert not result.success
	assert not requests


@pytest.mark.parametrize('response', [
	status(checked_in='false'), status(can_checkin=None),
	httpx.Response(200, json={'code': False, 'data': {'enabled': True}}),
	httpx.Response(403, text='interactive verification'),
	httpx.Response(307, headers={'Location': 'https://other.test/'}),
])
async def test_invalid_status_stops_before_submit_or_profile(site, response):
	site(('GET', STATUS, response))
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved', username='name', password='pass'))
	assert not result.success
	assert result.after_quota is None


@pytest.mark.parametrize(('response', 'succeeds'), [
	(status(True), True), (status(enabled=False), False), (status(can_checkin=False), False),
])
async def test_no_claim_still_reads_balance(site, response, succeeds):
	requests = site(('GET', STATUS, response), ('GET', PROFILE, ok({'balance': 0, 'frozen_balance': 77})))
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'))
	assert result.success is succeeds
	assert requests[-1].headers['authorization'] == 'Bearer saved'
	assert result.after_quota == 0
	if succeeds:
		assert result.checked_in is False
		assert result.awarded is None


async def test_chatflows_custom_calendar_status_and_claim(site):
	requests = site(
		('GET', STATUS, chatflows_status()),
		('POST', CLAIM, ok({'amount': 50})),
		('GET', STATUS, chatflows_status(checked=True)),
		('GET', PROFILE, ok({'balance': 180})),
	)

	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'))

	assert result.success and result.checked_in is True
	assert (result.before_quota, result.after_quota, result.gain) == (130, 180, 50)
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', STATUS), ('POST', CLAIM), ('GET', STATUS), ('GET', PROFILE),
	]


async def test_chatflows_status_without_enable_flag_can_report_already_claimed(site):
	requests = site(
		('GET', STATUS, chatflows_status(checked=True)),
		('GET', PROFILE, ok({'balance': 180})),
	)

	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'))

	assert result.success and result.checked_in is False
	assert result.before_quota == result.after_quota == 180
	assert [request.method for request in requests] == ['GET', 'GET']


async def test_manual_balance_refresh_only_reads_auth_me(site):
	requests = site(('GET', PROFILE, ok({'balance': 0, 'frozen_balance': 77})))
	result = await calendar.read_balance(Login(base_url=ORIGIN, access_token='saved'))

	assert result.success and result.after_quota == 0
	assert [(request.method, request.url.path) for request in requests] == [('GET', PROFILE)]


@pytest.mark.parametrize('response', [
	ok({'frozen_balance': 77}), ok({'balance': True}), ok({'balance': '12.34'}),
	httpx.Response(200, content=b'{"code":0,"data":{"balance":1e999}}'),
	httpx.Response(503), httpx.ReadTimeout('profile unavailable'),
	httpx.Response(307, headers={'Location': 'https://other.test/'}),
])
async def test_profile_failure_preserves_checkin_result(site, response):
	site(('GET', STATUS, status(True)), ('GET', PROFILE, response))
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'))
	assert result.success and result.checked_in is False
	assert result.after_quota is None


@pytest.mark.parametrize(('reply', 'final_checked', 'succeeds', 'new_claim'), [
	(ok({'amount': 1.5}), True, True, True),
	(ok({'amount': 1.5}), False, False, False),
	(httpx.Response(409), True, True, False),
	(httpx.Response(409), False, False, False),
	(httpx.ReadTimeout('response lost'), True, True, False),
	(httpx.ReadTimeout('response lost'), False, False, False),
])
async def test_submit_once_then_verify(site, reply, final_checked, succeeds, new_claim):
	requests = site(
		('GET', STATUS, status()), ('POST', CLAIM, reply), ('GET', STATUS, status(final_checked)),
		('GET', PROFILE, ok({'balance': 12.34})),
	)
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'))
	assert all(r.headers.get('authorization') == 'Bearer saved' for r in requests)
	assert requests[1].content == b''
	assert result.success is succeeds
	assert result.after_quota == 12.34
	if succeeds:
		assert result.checked_in is new_claim
	assert result.awarded == (1.5 if new_claim else None)


async def test_expired_credentials_then_password(site):
	requests = site(
		('GET', STATUS, httpx.Response(401)), ('POST', REFRESH, httpx.Response(401)),
		('GET', SETTINGS, ok({'turnstile_enabled': False, 'totp_enabled': False})),
		('POST', LOGIN, ok({'access_token': 'new-access', 'refresh_token': 'new-refresh'})),
		('GET', STATUS, status(True)), ('GET', PROFILE, ok({'balance': 5})),
	)
	result = await calendar.check_in(Login(
		base_url=ORIGIN, access_token='old-access', session='old-refresh', username='email', password='pass',
	))
	assert result.success and result.checked_in is False
	assert (result.access_token, result.session) == ('new-access', 'new-refresh')
	assert json.loads(requests[1].content) == {'refresh_token': 'old-refresh'}
	assert json.loads(requests[3].content)['password'] == 'pass'
	assert requests[4].headers['authorization'] == 'Bearer new-access'
	assert requests[5].headers['authorization'] == 'Bearer new-access'
	assert result.after_quota == 5


async def test_access_token_account_can_opt_into_password_recovery(site):
	requests = site(
		('GET', STATUS, httpx.Response(401)),
		('POST', REFRESH, httpx.Response(401)),
		('GET', SETTINGS, ok({'turnstile_enabled': False, 'totp_enabled': False})),
		('POST', LOGIN, ok({
			'access_token': 'new-access', 'refresh_token': 'new-refresh',
			'user': {'id': 42},
		})),
		('GET', STATUS, status(True)),
		('GET', PROFILE, ok({'balance': 5})),
	)

	result = await calendar.check_in(Login(
		base_url=ORIGIN, login_method='access_token', auto_recover=True,
		access_token='old-access', session='old-refresh', username='email', password='pass',
	))

	assert result.success and result.checked_in is False
	assert (result.access_token, result.session) == ('new-access', 'new-refresh')
	assert json.loads(requests[3].content)['password'] == 'pass'
	assert requests[4].headers['authorization'] == 'Bearer new-access'


async def test_successful_relogin_without_refresh_token_clears_the_stale_value(site):
	site(
		('GET', STATUS, httpx.Response(401)),
		('POST', REFRESH, httpx.Response(401)),
		('GET', SETTINGS, ok({'turnstile_enabled': False, 'totp_enabled': False})),
		('POST', LOGIN, ok({'access_token': 'new-access'})),
		('GET', STATUS, status(True)),
		('GET', PROFILE, ok({'balance': 5})),
	)
	result = await calendar.check_in(Login(
		base_url=ORIGIN, login_method='access_token', auto_recover=True,
		access_token='old-access', session='spent-refresh', username='email', password='pass',
	))

	assert result.success
	assert result.access_token == 'new-access'
	assert result.session == ''


async def test_recovery_refuses_tokens_for_a_different_account(site):
	site(
		('GET', STATUS, httpx.Response(401)),
		('POST', REFRESH, httpx.Response(401)),
		('GET', SETTINGS, ok({'turnstile_enabled': False, 'totp_enabled': False})),
		('POST', LOGIN, ok({
			'access_token': 'other-access', 'refresh_token': 'other-refresh',
			'user': {'id': 99},
		})),
	)
	result = await calendar.check_in(Login(
		base_url=ORIGIN, login_method='access_token', auto_recover=True, api_user='42',
		access_token='old-access', session='old-refresh', username='email', password='pass',
	))

	assert not result.success and '其他账号' in result.error
	assert (result.access_token, result.session) == ('old-access', 'old-refresh')


async def test_access_token_password_recovery_stays_off_by_default(site):
	requests = site(('GET', STATUS, httpx.Response(401)), ('POST', REFRESH, httpx.Response(401)))
	result = await calendar.check_in(Login(
		base_url=ORIGIN, login_method='access_token', access_token='old-access',
		session='old-refresh', username='email', password='pass',
	))

	assert not result.success
	assert result.error == '站点登录状态已过期，请更新登录凭据'
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', STATUS), ('POST', REFRESH),
	]


async def test_access_token_recovery_can_use_the_existing_browser_login(site, monkeypatch):
	requests = site(
		('GET', STATUS, httpx.Response(401)),
		('POST', REFRESH, httpx.Response(401)),
		('GET', SETTINGS, ok({'turnstile_enabled': True, 'totp_enabled': False})),
		('GET', STATUS, status(True)),
		('GET', PROFILE, ok({'balance': 5})),
	)
	opened = []

	async def browser_login(base_url, username, password, profile_name):
		opened.append((base_url, username, password, profile_name))
		return {'access_token': 'browser-access', 'refresh_token': 'browser-refresh', 'user': {'id': 42}}

	monkeypatch.setattr(sub2api, 'browser_login', browser_login)
	result = await calendar.check_in(Login(
		base_url=ORIGIN, login_method='access_token', auto_recover=True,
		access_token='old-access', session='old-refresh', username='email', password='pass',
	))

	assert result.success and (result.access_token, result.session) == ('browser-access', 'browser-refresh')
	assert opened and opened[0][1:3] == ('email', 'pass')
	assert requests[3].headers['authorization'] == 'Bearer browser-access'


async def test_refresh_rotation_persisted_after_later_failure(site):
	site(
		('POST', REFRESH, ok({'access_token': 'new-access', 'refresh_token': 'new-refresh'})),
		('GET', STATUS, httpx.Response(503)),
	)
	result = await calendar.check_in(Login(base_url=ORIGIN, session='old-refresh', username='email', password='pass'))
	assert not result.success and result.error
	assert (result.access_token, result.session) == ('new-access', 'new-refresh')


async def test_refresh_redirect_does_not_forward_credentials(site):
	site(('POST', REFRESH, httpx.Response(307, headers={'Location': 'https://other.test/elsewhere'})))
	result = await calendar.check_in(Login(base_url=ORIGIN, session='old-refresh', username='email', password='pass'))
	assert not result.success


@pytest.mark.parametrize('settings', [{'turnstile_enabled': True}, {}])
async def test_unknown_or_enabled_challenge_never_submits_password(site, settings):
	site(('GET', SETTINGS, ok(settings)))
	result = await calendar.check_in(Login(base_url=ORIGIN, username='email', password='pass'))
	assert not result.success and result.error


@pytest.mark.parametrize('response', [
	ok({'requires_2fa': True}), httpx.Response(403, text='pass-should-not-leak'),
	httpx.Response(307, headers={'Location': 'https://other.test/'}),
])
async def test_login_rejected_or_interactive(site, response):
	site(('GET', SETTINGS, ok({'turnstile_enabled': False, 'totp_enabled': False})), ('POST', LOGIN, response))
	result = await calendar.check_in(Login(base_url=ORIGIN, username='email', password='pass-should-not-leak'))
	assert not result.success and result.error
	assert 'pass-should-not-leak' not in result.error


@pytest.mark.parametrize(('reply', 'valid'), [(status(), True), (httpx.Response(401), False)])
async def test_verify_token_reads_status_only(site, reply, valid):
	requests = site(('GET', STATUS, reply))
	assert await calendar.verify_access_token(ORIGIN, 'saved') is valid
	assert requests[0].headers['authorization'] == 'Bearer saved'


@pytest.mark.parametrize(('url', 'token'), [('http://other.test', 'saved'), (ORIGIN, '')])
async def test_verify_token_rejects_invalid_input_locally(site, url, token):
	requests = site()
	assert not await calendar.verify_access_token(url, token)
	assert not requests


@pytest.mark.parametrize(('response', 'succeeds'), [
	(ok({'enabled': True, 'claimed_today': True}), True),
	(ok({'enabled': True, 'checked_in_today': True, 'today_amount': 999}), True),
	(ok({'enabled': False, 'claimed_today': False}), False),
	(ok({'enabled': True, 'claimed_today': False, 'turnstile_required': True}), False),
])
async def test_dashboard_skips_claim_and_still_reads_balance(site, response, succeeds):
	site(('GET', DASHBOARD, response), ('GET', PROFILE, ok({'balance': 0.12})))
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'), dashboard=True)
	assert result.success is succeeds
	assert result.awarded is None and result.after_quota == 0.12
	if succeeds:
		assert result.checked_in is False


@pytest.mark.parametrize('data', [
	{'enabled': True, 'checked_in': False, 'can_checkin': True},
	{'claimed_today': True}, {'enabled': True, 'claimed_today': 0},
	{'enabled': True, 'checked_in_today': 'true'},
])
async def test_dashboard_rejects_unsupported_status_before_any_claim(site, data):
	site(('GET', DASHBOARD, ok(data)))
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'), dashboard=True)
	assert not result.success


@pytest.mark.parametrize(('reply', 'confirmed', 'succeeds', 'award'), [
	(ok({'status': {'claimed_today': True}, 'amount': 0.05}), True, True, 0.05),
	(ok({'amount': 999.94}), True, True, 999.94),
	(ok({'status': {'checked_in_today': True}, 'amount': 999.94}), True, True, 999.94),
	(ok({'status': {'claimed_today': True}, 'amount': 0.05}), False, False, None),
	(ok({'status': {'checked_in_today': False}, 'amount': 999.94}), True, True, None),
	(ok({'status': {'claimed_today': False}, 'amount': 0.05}), True, True, None),
	(ok({'amount': 0.05}), True, True, 0.05),
	(httpx.ReadTimeout('outcome unknown'), True, True, None),
])
async def test_dashboard_claim_once_then_confirm(site, reply, confirmed, succeeds, award):
	requests = site(
		('GET', DASHBOARD, ok({'enabled': True, 'claimed_today': False, 'amount': 123})),
		('POST', DASHBOARD, reply),
		('GET', DASHBOARD, ok({'enabled': True, 'claimed_today': confirmed, 'amount': 123})),
		('GET', PROFILE, ok({'balance': 15})),
	)
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'), dashboard=True)
	assert result.success is succeeds
	assert result.awarded == award
	assert result.after_quota == 15
	assert requests[1].content == b''
	assert all(request.headers['Authorization'] == 'Bearer saved' for request in requests)
	if succeeds:
		assert result.checked_in is (award is not None)


async def test_dashboard_verify_token_only_reads_dashboard(site):
	site(('GET', DASHBOARD, ok({'enabled': True, 'claimed_today': False})))
	assert await calendar.verify_access_token(ORIGIN, 'saved', dashboard=True)


def hiyo_status(**changes):
	return {
		'enabled': True, 'daily_claimed': False, 'daily_available': True, 'can_claim': True,
		'amount_min': 3, 'amount_max': 3, 'bonus_available': 0, **changes,
	}


def hiyo_profile(**changes):
	return ok({'id': 42, 'email': 'member@example.test', 'username': 'member', 'balance': 23.36, **changes})


@pytest.mark.parametrize('origin', ['https://free.hiyo.top'])
class TestHiyoDashboard:
	async def test_password_login_then_one_daily_claim_and_balance(self, site, origin):
		done = hiyo_status(daily_claimed=True, daily_available=False, bonus_available=1)
		requests = site(
			('GET', SETTINGS, ok({'turnstile_enabled': False})),
			('POST', LOGIN, ok({'access_token': 'fresh', 'refresh_token': 'refresh'})),
			('GET', HIYO, ok(hiyo_status())),
			('GET', PROFILE, hiyo_profile()),
			('POST', HIYO, ok({'amount': 3, 'status': done, 'balance': 26.36})),
			('GET', HIYO, ok(done)),
			('GET', PROFILE, hiyo_profile(balance=26.36)),
		)
		result = await calendar.check_in(Login(
			base_url=origin, username='member@example.test', password='pass',
		), dashboard=True)
		assert result.success and result.checked_in is True
		assert (result.awarded, result.after_quota, result.session, result.api_user) == (3, 26.36, 'refresh', '42')
		assert json.loads(requests[4].content) == {}
		assert all(r.headers['Authorization'] == 'Bearer fresh' for r in requests[2:])

	@pytest.mark.parametrize(('changes', 'success'), [
		({'daily_claimed': True, 'daily_available': False, 'bonus_available': 1}, True),
		({'daily_available': False, 'bonus_available': 1}, False),
		({'can_claim': False, 'tokens_met': False, 'min_tokens': 5000}, False),
		({'enabled': False}, False), ({'turnstile_required': True}, False),
	])
	async def test_no_bonus_or_ineligible_submission(self, site, origin, changes, success):
		site(('GET', HIYO, ok(hiyo_status(**changes))), ('GET', PROFILE, hiyo_profile()),
		     ('GET', PROFILE, hiyo_profile()))
		result = await calendar.check_in(Login(base_url=origin, access_token='saved'), dashboard=True)
		assert result.success is success and not result.checked_in
		assert result.awarded is None and result.after_quota == 23.36
		if changes.get('tokens_met') is False:
			assert '活跃度不足' in result.error

	@pytest.mark.parametrize('changes', [
		{'daily_claimed': 0}, {'daily_available': 'true'}, {'can_claim': 1}, {'enabled': None},
	])
	async def test_malformed_flags_stop_before_claim(self, site, origin, changes):
		site(('GET', HIYO, ok(hiyo_status(**changes))))
		result = await calendar.check_in(Login(base_url=origin, access_token='saved'), dashboard=True)
		assert not result.success

	@pytest.mark.parametrize('confirmed', [False, True])
	async def test_timeout_requires_daily_confirmation_and_never_reposts(self, site, origin, confirmed):
		site(
			('GET', HIYO, ok(hiyo_status())), ('GET', PROFILE, hiyo_profile()),
			('POST', HIYO, httpx.ReadTimeout('lost')),
			('GET', HIYO, ok(hiyo_status(daily_claimed=confirmed, daily_available=not confirmed, bonus_claimed_today=1))),
			('GET', PROFILE, hiyo_profile(balance=26.36)),
		)
		result = await calendar.check_in(Login(base_url=origin, access_token='saved'), dashboard=True)
		assert result.success is confirmed and not result.checked_in and result.awarded is None

	async def test_token_check_only_reads_hiyo_status(self, site, origin):
		site(('GET', HIYO, ok(hiyo_status())))
		assert await calendar.verify_access_token(origin, 'saved', dashboard=True)

	async def test_hiyo_identity_mismatch_stops_before_daily_claim(self, site, origin):
		requests = site(
			('GET', HIYO, ok(hiyo_status())),
			('GET', PROFILE, hiyo_profile(email='someone-else@example.test')),
		)
		result = await calendar.check_in(
			Login(base_url=origin, access_token='saved', username='member@example.test'), dashboard=True,
		)
		assert not result.success and '账号' in result.error
		assert [(request.method, request.url.path) for request in requests] == [
			('GET', HIYO), ('GET', PROFILE),
		]

	async def test_hiyo_refresh_identity_mismatch_does_not_claim_or_replace_tokens(self, site, origin):
		requests = site(
			('GET', HIYO, httpx.Response(401, json={'code': 'UNAUTHORIZED'})),
			('POST', REFRESH, ok({
				'access_token': 'wrong-account-token', 'refresh_token': 'wrong-account-refresh',
				'user': {'id': 84, 'email': 'someone-else@example.test'},
			})),
		)
		result = await calendar.check_in(Login(
			base_url=origin, login_method='github', access_token='expired', session='saved-refresh',
			username='member@example.test',
		), dashboard=True)
		assert not result.success and '邮箱' in result.error
		assert [(request.method, request.url.path) for request in requests] == [
			('GET', HIYO), ('POST', REFRESH),
		]
		assert (result.access_token, result.session) == ('expired', 'saved-refresh')

	async def test_public_verification_setting_stops_daily_claim(self, site, origin):
		site(('GET', HIYO, ok(hiyo_status())), ('GET', PROFILE, hiyo_profile()),
		     ('GET', PROFILE, hiyo_profile()))
		result = await calendar.check_in(
			Login(base_url=origin, access_token='saved'), dashboard=True, turnstile_enabled=True,
		)
		assert not result.success and '人机验证' in result.error


async def test_redeem_checkin_waits_until_site_opens_and_rechecks_status(site):
	params = calendar.redeem_checkin_params()
	requests = site(
		('GET', REDEEM_CHECKIN, redeem_status(enabled=False), params),
		('GET', PROFILE, ok({'balance': 100})),
	)
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'), redeem_checkin=True)

	assert result.success and result.checked_in is False
	assert result.skip_reason == 'window_closed'
	assert '继续自动检测' in result.error
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', REDEEM_CHECKIN), ('GET', PROFILE),
	]
	assert requests[0].headers['Authorization'] == 'Bearer saved'


async def test_redeem_checkin_claims_only_while_open_and_confirms_reward(site):
	params = calendar.redeem_checkin_params()
	requests = site(
		('GET', REDEEM_CHECKIN, redeem_status(), params),
		('POST', REDEEM_CHECKIN, ok({'reward': 50})),
		('GET', REDEEM_CHECKIN, redeem_status(checked=True, balance=150), params),
		('GET', PROFILE, ok({'balance': 150})),
	)
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'), redeem_checkin=True)

	assert result.success and result.checked_in is True
	assert result.awarded == 50
	assert (result.before_quota, result.after_quota) == (100, 150)
	assert [(request.method, request.url.path) for request in requests] == [
		('GET', REDEEM_CHECKIN), ('POST', REDEEM_CHECKIN),
		('GET', REDEEM_CHECKIN), ('GET', PROFILE),
	]
	assert requests[1].content == b''


async def test_redeem_checkin_already_claimed_does_not_post(site):
	params = calendar.redeem_checkin_params()
	requests = site(
		('GET', REDEEM_CHECKIN, redeem_status(checked=True), params),
		('GET', PROFILE, ok({'balance': 150})),
	)
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'), redeem_checkin=True)

	assert result.success and result.checked_in is False
	assert [request.method for request in requests] == ['GET', 'GET']


@pytest.mark.parametrize('origin', [APIKEY_CASA])
@pytest.mark.parametrize(('checked', 'reward', 'skip_reason'), [
	(True, 20, None), (True, 0, None), (False, 0, 'window_closed'), (False, -1, 'window_closed'),
])
async def test_apikey_casa_already_checked_or_closed_never_posts(site, origin, checked, reward, skip_reason):
	requests = site(
		('GET', REDEEM_CHECKIN, ok({'checked_in': checked, 'date': '2026-12-17', 'reward': reward})),
		('GET', PROFILE, ok({'balance': 40})),
	)
	result = await calendar.check_in(Login(base_url=origin, access_token='saved'), redeem_checkin=True)
	assert result.success and result.checked_in is False
	assert result.skip_reason == skip_reason
	assert result.awarded is None and result.after_quota == 40
	assert [r.method for r in requests] == ['GET', 'GET']


@pytest.mark.parametrize('origin', [APIKEY_CASA])
@pytest.mark.parametrize('confirmed_date', ['2026-12-17', '2026-12-18'])
async def test_apikey_casa_claims_once_and_checks_same_day(site, origin, confirmed_date):
	status = {'checked_in': False, 'date': '2026-12-17', 'reward': 20}
	receipt = {**status, 'checked_in': True}
	requests = site(
		('GET', REDEEM_CHECKIN, ok(status)),
		('POST', REDEEM_CHECKIN, ok(receipt)),
		('GET', REDEEM_CHECKIN, ok({**receipt, 'date': confirmed_date})),
		('GET', PROFILE, ok({'balance': 40})),
	)
	result = await calendar.check_in(Login(base_url=origin, access_token='saved'), redeem_checkin=True)
	same_day = confirmed_date == status['date']
	assert result.success is same_day
	assert result.checked_in is (True if same_day else None)
	assert result.awarded == (20 if same_day else None)
	assert result.after_quota == 40
	assert requests[1].content == b''


@pytest.mark.parametrize(('origin', 'changes'), [
	(ORIGIN, {}), (APIKEY_CASA + ':9443', {}), (APIKEY_CASA, {'enabled': None}),
	(APIKEY_CASA, {'enabled': 1}), (APIKEY_CASA, {'reward': True}),
	(APIKEY_CASA, {'reward': '20'}), (APIKEY_CASA, {'reward': None}),
	(APIKEY_CASA, {'checked_in': 0}), (APIKEY_CASA, {'date': None}),
])
async def test_redeem_rejects_unrecognized_or_malformed_status(site, origin, changes):
	site(('GET', REDEEM_CHECKIN, ok({'checked_in': False, 'date': '2026-12-17', 'reward': 20, **changes})))
	result = await calendar.check_in(Login(base_url=origin, access_token='saved'), redeem_checkin=True)
	assert not result.success and result.error


async def test_calendar_verification_requirement_stops_claim(site):
	site(('GET', STATUS, status(captcha_required=True)), ('GET', PROFILE, ok({'balance': 2})))
	result = await calendar.check_in(Login(base_url=ORIGIN, access_token='saved'))
	assert not result.success and '人机验证' in result.error
	assert result.after_quota == 2
