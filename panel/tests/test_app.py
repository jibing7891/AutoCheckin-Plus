"""HTTP API tests — TestClient over a real store with a mocked service."""
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from panel import luna_pot, newapi, promo
from panel.app import create_app
from panel.service import BalanceRefresh, CredentialCheck
from panel.store import AccountStore


@pytest.fixture
def store():
	with tempfile.TemporaryDirectory() as tmpdir:
		yield AccountStore(Path(tmpdir) / 'test.db')


@pytest.fixture
def service(store):
	mock = MagicMock()
	mock.check_in = AsyncMock(return_value=newapi.Outcome(True, True, 1.0, 1.25, session='secret-session'))
	mock.refresh_balance = AsyncMock(return_value=BalanceRefresh(True, balance=9.5))
	mock.check_in_many = AsyncMock(return_value={})
	mock.probe = AsyncMock(return_value=newapi.SiteInfo(base_url='https://x.test', login_methods=('password',)))
	mock.bootstrap = AsyncMock(return_value='alice')
	# Deleting is the service's job now, because the row and the browser profile have to go
	# in one order (row first, so a profile Windows will not let go of cannot leave half an
	# account). The mock therefore has to do the store half, or these tests would assert that
	# a deleted account is still gone while nothing deleted it.
	mock.delete = MagicMock(side_effect=lambda account_id, **kw: store.delete(account_id) or False)
	return mock


@pytest.fixture
def client(store, service):
	return TestClient(create_app(store=store, service=service), base_url='http://127.0.0.1')


def test_crud_round_trip(client, store, service):
	assert client.get('/api/accounts').json() == []

	created = client.post('/api/accounts', json={'name': 'A', 'base_url': 'https://x.test/'})
	assert created.status_code == 201
	# Saving answers {account, credential}: a paste can be verified on the way in, and that
	# verdict is about the request, not about the account.
	account_id = created.json()['account']['id']
	assert created.json()['account']['base_url'] == 'https://x.test'
	assert created.json()['credential'] is None  # nothing was pasted, so nothing was checked

	assert client.get(f'/api/accounts/{account_id}').json()['name'] == 'A'
	assert len(client.get('/api/accounts').json()) == 1

	updated = client.put(f'/api/accounts/{account_id}', json={'name': 'B', 'login_method': 'github'}).json()
	assert (updated['account']['name'], updated['account']['login_method']) == ('B', 'github')

	# 200, not 204: the answer carries whether a browser profile went with the account, which
	# is the one part of the outcome the caller cannot see for itself. What that answer *is*
	# belongs to test_service, which owns a real directory; here the service is a mock, so
	# only the round trip is on trial.
	gone = client.delete(f'/api/accounts/{account_id}')
	assert gone.status_code == 200
	assert gone.json() == {'profile_removed': False}
	assert client.get(f'/api/accounts/{account_id}').status_code == 404


def test_a_duplicate_name_on_one_site_is_refused_with_a_reason(client):
	client.post('/api/accounts', json={'name': 'A', 'base_url': 'https://x.test'})

	clash = client.post('/api/accounts', json={'name': 'A', 'base_url': 'https://x.test'})
	assert clash.status_code == 409 and '同名' in clash.json()['detail']

	other = client.post('/api/accounts', json={'name': 'B', 'base_url': 'https://x.test'}).json()['account']
	assert client.put(f'/api/accounts/{other["id"]}', json={'name': 'A'}).status_code == 409
	assert client.post('/api/accounts', json={'name': 'A', 'base_url': 'https://y.test'}).status_code == 201


def test_missing_account_is_404_everywhere(client):
	assert client.get('/api/accounts/999').status_code == 404
	assert client.put('/api/accounts/999', json={'name': 'x'}).status_code == 404
	assert client.delete('/api/accounts/999').status_code == 404
	assert client.post('/api/accounts/999/check-in').status_code == 404
	assert client.post('/api/accounts/999/refresh-balance').status_code == 404


@pytest.mark.parametrize(
	'payload',
	[
		{'name': 'A', 'base_url': 'x.test'},
		{'name': 'A', 'base_url': 'https://x.test', 'login_method': 'carrier-pigeon'},
		{'name': 'A', 'base_url': 'https://x.test', 'mechanism': 'telepathy'},
		{'name': 'A', 'base_url': 'https://x.test', 'checkin_after': '25:00'},
		{'name': 'A', 'base_url': 'https://x.test', 'checkin_after': '8:5'},
	],
)
def test_bad_input_is_rejected(client, payload):
	assert client.post('/api/accounts', json=payload).status_code == 422


def test_avatar_choice_round_trips_over_http(client):
	created = client.post(
		'/api/accounts',
		json={'name': 'A', 'base_url': 'https://x.test', 'avatar_color': 'violet', 'avatar_shape': 'dot'},
	).json()['account']
	assert (created['avatar_color'], created['avatar_shape']) == ('violet', 'dot')

	updated = client.put(f'/api/accounts/{created["id"]}', json={'avatar_color': 'emerald'}).json()['account']
	assert (updated['avatar_color'], updated['avatar_shape']) == ('emerald', 'dot')


@pytest.mark.parametrize('value', ['Blue', 'b', '鲜红', 'blue-500', 'a' * 17])
@pytest.mark.parametrize('field', ['avatar_color', 'avatar_shape'])
def test_a_misshapen_avatar_slug_is_refused(client, field, value):
	"""The backend checks the slug's shape only; the palette itself lives in the
	frontend, so a valid-looking unknown slug is deliberately accepted."""
	resp = client.post('/api/accounts', json={'name': 'A', 'base_url': 'https://x.test', field: value})
	assert resp.status_code == 422 and '头像' in resp.json()['detail']


def test_editing_an_account_does_not_clear_its_avatar(client):
	"""AccountForm submits no avatar fields, so a plain edit must not wipe the choice."""
	created = client.post(
		'/api/accounts',
		json={'name': 'A', 'base_url': 'https://x.test', 'avatar_color': 'amber', 'avatar_shape': 'letter'},
	).json()['account']

	edited = client.put(
		f'/api/accounts/{created["id"]}',
		json={'name': 'A renamed', 'base_url': 'https://x.test', 'login_method': 'github'},
	).json()['account']

	assert (edited['avatar_color'], edited['avatar_shape']) == ('amber', 'letter')


def test_check_in_never_leaks_the_session_and_reports_delta(client, store, service):
	account = store.create(name='A', base_url='https://x.test')

	body = client.post(f'/api/accounts/{account.id}/check-in').json()

	assert (body['success'], body['checked_in'], body['delta']) == (True, True, 0.25)
	assert 'session' not in body
	service.check_in.assert_awaited_once_with(account.id, interactive=True)


def test_refresh_balance_endpoint_updates_the_account_without_returning_credentials(client, store, service):
	account = store.create(name='A', base_url='https://x.test')

	body = client.post(f'/api/accounts/{account.id}/refresh-balance').json()

	assert body == {'success': True, 'balance': 9.5, 'error': None}
	assert 'session' not in body and 'access_token' not in body
	service.refresh_balance.assert_awaited_once_with(account.id)


def test_batch_check_in_keys_results_by_id(client, service):
	service.check_in_many.return_value = {
		1: newapi.Outcome(True, True, after_quota=2.0),
		2: newapi.Outcome(False, error='登录失败'),
	}

	body = client.post('/api/check-in', json={'account_ids': [1, 2]}).json()

	assert body['1']['success'] is True and body['2']['error'] == '登录失败'
	assert all('session' not in outcome for outcome in body.values())


def test_lucky_cards_route_passes_user_supplied_forum_text(client, store, service):
	account = store.create(name='Luna', base_url='https://freeapi.site', login_method='access_token')
	service.lucky_cards = AsyncMock(return_value={
		'success': True, 'draws': [{'card_name': 'Lucky'}], 'error': None,
	})

	response = client.post(f'/api/accounts/{account.id}/lucky-cards', json={
		'timezone': 'Asia/Shanghai', 'forum_title': '每日打卡', 'forum_content': '祝大家好运',
	})

	assert response.status_code == 200
	service.lucky_cards.assert_awaited_once_with(
		account.id, timezone='Asia/Shanghai', forum_title='每日打卡', forum_content='祝大家好运',
	)
	assert 'secret-token' not in response.text


def test_account_lists_flag_lucky_card_support(client, store):
	luna = store.create(name='Luna', base_url='https://freeapi.site')
	other = store.create(name='Other', base_url='https://other.test')

	accounts = {item['id']: item for item in client.get('/api/accounts').json()}

	assert accounts[luna.id]['supports_lucky_cards'] is True
	assert accounts[other.id]['supports_lucky_cards'] is False
	assert accounts[luna.id]['luna_pot_today_result'] is None
	assert accounts[luna.id]['luna_lasso_today_won'] is None
	assert accounts[luna.id]['lucky_forum_enabled'] is False
	assert accounts[luna.id]['lucky_forum_title'] == ''
	assert accounts[luna.id]['lucky_forum_content'] == ''
	assert accounts[luna.id]['lucky_auto_draw_enabled'] is True
	assert accounts[luna.id]['lucky_timezone'] == 'UTC'


def test_account_list_exposes_today_luna_game_results_for_action_colors(client, store):
	won = store.create(name='Luna won', base_url='https://freeapi.site')
	lost = store.create(name='Luna lost', base_url='https://freeapi.site')
	today = datetime.now(luna_pot.POT_TZ).date().isoformat()
	store.save_luna_pot_round(won.id, today, participation='joined', result='won', prize=9000)
	store.save_luna_pot_round(lost.id, today, participation='joined', result='lost')
	for account, attempt in (
		(won, {'success': True, 'reward': 200}),
		(lost, {'success': False, 'missed': True, 'reward': 0}),
	):
		store.set_luna_lasso_enabled(account.id, True)
		assert store.reserve_luna_lasso_auto(account.id, today)
		assert store.save_luna_lasso_auto_result(account.id, today, {
			'attempts': [attempt], 'remaining': 2, 'total_reward': attempt['reward'], 'error': None,
		})

	accounts = {item['id']: item for item in client.get('/api/accounts').json()}
	assert accounts[won.id]['luna_pot_today_result'] == 'won'
	assert accounts[lost.id]['luna_pot_today_result'] == 'lost'
	assert accounts[won.id]['luna_lasso_today_won'] is True
	assert accounts[lost.id]['luna_lasso_today_won'] is False


def test_lucky_forum_settings_are_saved_without_publishing(client, store, service):
	account = store.create(name='Luna', base_url='https://freeapi.site')

	response = client.put(f'/api/accounts/{account.id}/lucky-card-settings', json={
		'enabled': True,
		'title': '每日签到',
		'content': '祝大家今天都有好运。',
	})

	assert response.status_code == 200
	assert response.json()['lucky_forum_enabled'] is True
	assert response.json()['lucky_forum_title'] == '每日签到'
	assert response.json()['lucky_forum_content'] == '祝大家今天都有好运。'
	assert response.json()['lucky_auto_draw_enabled'] is True
	assert response.json()['lucky_timezone'] == 'UTC'
	service.lucky_cards.assert_not_called()
	assert store.get(account.id).lucky_forum_enabled is True
	assert store.get(account.id).lucky_auto_draw_enabled is True


def test_lucky_card_settings_save_schedule_toggle_and_iana_timezone(client, store):
	account = store.create(name='Luna', base_url='https://freeapi.site')

	response = client.put(f'/api/accounts/{account.id}/lucky-card-settings', json={
		'enabled': False,
		'auto_draw_enabled': False,
		'timezone': 'Asia/Shanghai',
	})

	assert response.status_code == 200
	assert response.json()['lucky_auto_draw_enabled'] is False
	assert response.json()['lucky_timezone'] == 'Asia/Shanghai'
	assert store.get(account.id).lucky_auto_draw_enabled is False
	assert store.get(account.id).lucky_timezone == 'Asia/Shanghai'


def test_legacy_lucky_settings_request_preserves_schedule_preferences(client, store):
	account = store.create(name='Luna', base_url='https://freeapi.site')
	store.update_lucky_card_settings(
		account.id,
		enabled=False,
		title='',
		content='',
		auto_draw_enabled=False,
		timezone='Asia/Shanghai',
	)

	response = client.put(f'/api/accounts/{account.id}/lucky-card-settings', json={
		'enabled': True,
		'title': '每日签到',
		'content': '祝好运。',
	})

	assert response.status_code == 200
	assert response.json()['lucky_auto_draw_enabled'] is False
	assert response.json()['lucky_timezone'] == 'Asia/Shanghai'


def test_lucky_card_settings_reject_invalid_timezone(client, store):
	account = store.create(name='Luna', base_url='https://freeapi.site')

	response = client.put(f'/api/accounts/{account.id}/lucky-card-settings', json={
		'enabled': False,
		'timezone': 'Not/A-Real-Timezone',
	})

	assert response.status_code == 422
	assert store.get(account.id).lucky_timezone == 'UTC'


def test_lucky_forum_settings_require_valid_text_when_enabled(client, store):
	account = store.create(name='Luna', base_url='https://freeapi.site')

	response = client.put(f'/api/accounts/{account.id}/lucky-card-settings', json={
		'enabled': True, 'title': ' ', 'content': '',
	})

	assert response.status_code == 422
	assert store.get(account.id).lucky_forum_enabled is False


def test_lucky_forum_settings_are_scoped_to_freeapi_site(client, store):
	account = store.create(name='Other', base_url='https://other.test')

	response = client.put(f'/api/accounts/{account.id}/lucky-card-settings', json={'enabled': False})

	assert response.status_code == 422


def test_probe_exposes_the_mechanism(client, service):
	service.probe.return_value = newapi.SiteInfo(
		base_url='https://x.test', login_methods=('password', 'github'), checkin_path='/api/user/checkin'
	)

	body = client.post('/api/probe', json={'base_url': 'https://x.test'}).json()

	assert body['mechanism'] == 'endpoint'
	assert body['login_methods'] == ['password', 'github']


def test_probe_failure_is_a_bad_gateway(client, service):
	service.probe.side_effect = RuntimeError('无法访问')
	resp = client.post('/api/probe', json={'base_url': 'https://x.test'})
	assert resp.status_code == 502 and '无法访问' in resp.json()['detail']


def test_bootstrap_reports_the_username(client, store, service):
	account = store.create(name='A', base_url='https://x.test', session='s')
	assert client.post(f'/api/accounts/{account.id}/bootstrap').json() == {'username': 'alice'}

	service.bootstrap.side_effect = RuntimeError('会话无效')
	resp = client.post(f'/api/accounts/{account.id}/bootstrap')
	assert resp.status_code == 400 and resp.json()['detail'] == '会话无效'


def test_browser_login_stores_the_session_then_bootstraps(client, store, service, monkeypatch):
	import panel.browser_login as module  # noqa: F401  (import guard: it must exist)

	async def browser_login(*, base_url, provider, account_name, headless):
		assert (base_url, provider, account_name, headless) == ('https://x.test', 'github', 'A', True)
		from panel.browser_login import BrowserLogin

		return BrowserLogin('fresh-session', {'id': 4242, 'username': 'alice'})

	monkeypatch.setattr(module, 'browser_login', browser_login)
	account = store.create(name='A', base_url='https://x.test', login_method='github')

	body = client.post(f'/api/accounts/{account.id}/browser-login', json={'headless': True}).json()

	assert body == {'session_stored': True, 'username': 'alice'}
	saved = store.get(account.id)
	assert (saved.session, saved.api_user) == ('fresh-session', '4242')


def test_hiyo_github_browser_login_uses_manual_confirmation_service(client, store, service):
	account = store.create(name='Hiyo GitHub', base_url='https://free.hiyo.top', login_method='github')
	service.hiyo_browser_login = AsyncMock(
		return_value=CredentialCheck(True, kind='github', api_user='42', username='member'),
	)

	response = client.post(f'/api/accounts/{account.id}/browser-login', json={'headless': False, 'set_password': False})

	assert response.status_code == 200
	assert response.json() == {'session_stored': True, 'username': 'member', 'warning': None}
	service.hiyo_browser_login.assert_awaited_once_with(account.id)
	service.bootstrap.assert_not_awaited()


@pytest.mark.parametrize('headless', [False, True])
def test_penguin_browser_login_verifies_without_bootstrap(client, store, service, monkeypatch, headless):
	from panel import penguin

	account = store.create(
		name='Penguin209', base_url='https://go.penguin.ooo',
		username='user@example.test', password='saved-password',
	)
	monkeypatch.setattr(penguin, 'matches_site', lambda _base_url: True)
	service.penguin_browser_login = AsyncMock(
		return_value=CredentialCheck(True, kind='password', username='Penguin209', api_user='penguin-user-7'),
	)

	response = client.post(f'/api/accounts/{account.id}/browser-login', json={'headless': headless})

	assert response.status_code == 200
	assert response.json() == {
		'session_stored': True, 'username': 'Penguin209', 'warning': None,
	}
	service.penguin_browser_login.assert_awaited_once_with(account.id, headless=headless)
	service.bootstrap.assert_not_awaited()


def test_no_browser_installed_is_a_reason_not_a_crash(client, store, monkeypatch):
	"""The container image has no cloakbrowser, so the import itself can fail. That has to
	reach the owner as a 400 saying what happened, not a 500 saying nothing."""
	monkeypatch.setitem(sys.modules, 'panel.browser_login', None)
	account = store.create(name='A', base_url='https://x.test', login_method='github')

	response = client.post(f'/api/accounts/{account.id}/browser-login', json={'headless': True})

	assert response.status_code == 400
	assert response.json()['detail']


PASTED_JAR = """[
	{"domain": ".x.test", "name": "session", "value": "abc123", "session": false, "hostOnly": false},
	{"domain": ".x.test", "name": "_ga", "value": "GA1.1.9", "session": false, "storeId": null}
]"""


def test_a_pasted_jar_is_reduced_to_its_credential_and_verified(client, store, service):
	"""What the owner pastes is a whole cookie jar; what gets stored is one value out of it,
	and the verdict on it comes back with the same response that saved the account."""
	service.verify_credential = AsyncMock(
		return_value=CredentialCheck(True, kind='session', api_user='4242', username='alice', quota=2.0)
	)

	body = client.post(
		'/api/accounts',
		json={'name': 'A', 'base_url': 'https://x.test', 'login_method': 'session', 'session': PASTED_JAR},
	).json()

	assert store.get(body['account']['id']).session == 'abc123', 'the jar is not what gets stored'
	assert (body['credential']['ok'], body['credential']['username']) == (True, 'alice')
	assert body['credential']['warning'] is None
	candidates = service.verify_credential.await_args.args[1]
	assert [c.cookie_name for c in candidates] == ['session'], 'analytics cookies are not candidates'


def test_a_credential_that_does_not_work_is_a_warning_not_an_error(client, store, service):
	"""ADR-0010: a WAF can refuse a live session. Rejecting the save would throw away a
	correct paste on a site having a bad afternoon, so the account is kept and the doubt
	is reported beside it."""
	service.verify_credential = AsyncMock(return_value=CredentialCheck(False, kind='session', reason='这个凭据登录不了：未登录'))

	response = client.post(
		'/api/accounts',
		json={'name': 'A', 'base_url': 'https://x.test', 'login_method': 'session', 'session': PASTED_JAR},
	)

	assert response.status_code == 201, 'the account is saved either way'
	assert response.json()['credential']['warning'] == '这个凭据登录不了：未登录'
	assert store.get(response.json()['account']['id']).session == 'abc123'


def test_a_verification_that_itself_crashed_still_saves_the_account(client, store, service):
	service.verify_credential = AsyncMock(side_effect=RuntimeError('probe exploded'))

	response = client.post(
		'/api/accounts',
		json={'name': 'A', 'base_url': 'https://x.test', 'login_method': 'session', 'session': PASTED_JAR},
	)

	assert response.status_code == 201
	assert '凭据没能验证' in response.json()['credential']['warning']
	assert store.get(response.json()['account']['id']) is not None


def test_automatic_password_recovery_requires_credentials(client, store):
	response = client.post('/api/accounts', json={
		'name': 'A', 'base_url': 'https://x.test', 'login_method': 'access_token',
		'access_token': 'access', 'session': 'refresh', 'auto_recover': True,
	})

	assert response.status_code == 422
	assert response.json()['detail'] == '启用自动恢复登录需要保存账号和密码'
	assert store.list() == []


def test_automatic_password_recovery_is_an_explicit_per_account_setting(client, store, service):
	service.verify_credential = AsyncMock(return_value=CredentialCheck(True, kind='access_token'))
	response = client.post('/api/accounts', json={
		'name': 'A', 'base_url': 'https://x.test', 'login_method': 'access_token',
		'username': 'user@example.test', 'password': 'secret', 'access_token': 'access',
		'session': 'refresh', 'auto_recover': True,
	})

	assert response.status_code == 201
	account = store.get(response.json()['account']['id'])
	assert account.auto_recover is True
	assert response.json()['account']['auto_recover'] is True
	assert response.json()['account']['has_password'] is True

	updated = client.put(f'/api/accounts/{account.id}', json={'auto_recover': False})
	assert updated.status_code == 200
	assert store.get(account.id).auto_recover is False
	assert store.get(account.id).password == 'secret'


def test_stellaisle_password_recovery_is_opt_in_and_revocable(client, store):
	body = {
		'name': 'A', 'base_url': 'https://token.stellaisle.com/start/', 'login_method': 'password',
		'username': 'alice@example.test', 'password': 'secret',
	}
	first = client.post('/api/accounts', json=body).json()['account']
	assert not first['auto_recover']
	second = client.post('/api/accounts', json={**body, 'name': 'B', 'username': 'bob', 'auto_recover': True})
	assert second.status_code == 201 and second.json()['account']['auto_recover']
	path = f"/api/accounts/{first['id']}"
	enabled = client.put(path, json={'auto_recover': True})
	assert enabled.status_code == 200 and enabled.json()['account']['auto_recover']
	assert 'secret' not in enabled.text and enabled.json()['credential'] is None
	assert client.put(path, json={'name': 'Renamed'}).json()['account']['auto_recover']
	assert not client.put(path, json={'auto_recover': False}).json()['account']['auto_recover']
	assert store.get(first['id']).password == 'secret'
	assert store.get(second.json()['account']['id']).auto_recover


@pytest.mark.parametrize('invalid', [
	{'username': ' '}, {'password': ''}, {'login_method': 'access_token'}, {'login_method': 'github'},
	{'base_url': 'https://token.stellaisle.com.example.org'}, {'base_url': 'http://token.stellaisle.com'},
])
def test_stellaisle_recovery_requires_official_site_and_password_login(client, store, invalid):
	created = client.post('/api/accounts', json={
		'name': 'A', 'base_url': 'https://token.stellaisle.com', 'auto_recover': True,
		'username': 'alice', 'password': 'secret', **invalid,
	})
	assert created.status_code == 422 and not store.list()


def test_switching_to_stellaisle_never_enables_recovery_with_another_sites_password(client, store):
	account = store.create(name='A', base_url='https://x.test', login_method='access_token',
	                       username='alice', password='other-site', access_token='token', auto_recover=True)
	path = f'/api/accounts/{account.id}'
	change = {'base_url': 'https://token.stellaisle.com', 'login_method': 'password', 'username': 'alice'}
	assert client.put(path, json={**change, 'auto_recover': True}).status_code == 422
	assert store.get(account.id).base_url == account.base_url
	result = client.put(path, json=change).json()['account']
	assert not result['auto_recover'] and not result['has_password'] and not result['has_access_token']
	assert client.put(path, json={'auto_recover': True}).status_code == 422
	assert client.put(path, json={'auto_recover': True, 'password': 'new'}).json()['account']['auto_recover']
	assert not client.put(path, json={'login_method': 'session'}).json()['account']['auto_recover']


def test_a_paste_with_no_credential_in_it_is_refused_before_anything_is_written(client, store):
	"""422 for the one thing that is genuinely the paste's fault: there is no credential in
	it at all. Nothing is saved, so nobody ends up with an account holding a `_ga` value."""
	jar = '[{"domain": ".x.test", "name": "_ga", "value": "GA1.1.9", "session": false}]'

	response = client.post(
		'/api/accounts',
		json={'name': 'A', 'base_url': 'https://x.test', 'login_method': 'session', 'session': jar},
	)

	assert response.status_code == 422
	assert '_ga' in response.json()['detail'], 'saying what it did find is what makes this fixable'
	assert store.list() == [], 'nothing was written'


def test_a_plain_edit_of_a_saved_account_verifies_nothing(client, store, service):
	"""Renaming an account must not spend its credential — a JWT fork's refresh cookie is
	consumed by a check, so verifying on every PUT would rotate it for no reason."""
	service.verify_credential = AsyncMock(return_value=CredentialCheck(True))
	account = store.create(name='A', base_url='https://x.test', login_method='session', session='kept')

	body = client.put(f'/api/accounts/{account.id}', json={'name': 'A renamed'}).json()

	assert body['credential'] is None
	assert store.get(account.id).session == 'kept'
	service.verify_credential.assert_not_awaited()


def test_resubmitting_the_same_credential_verifies_nothing(client, store, service):
	"""The edit form loads the stored credential into its fields and submits it back, so this
	is what an ordinary rename actually looks like on the wire — `session` is present and
	unchanged. Checking it would spend a JWT fork's refresh cookie and rotate it, logging out
	whoever else holds that value, the owner's own browser included."""
	service.verify_credential = AsyncMock(return_value=CredentialCheck(True))
	account = store.create(
		name='A', base_url='https://x.test', login_method='github', session='refresh-v1', access_token='sk-1'
	)

	body = client.put(
		f'/api/accounts/{account.id}',
		json={'name': 'A renamed', 'session': 'refresh-v1', 'access_token': 'sk-1'},
	).json()

	assert body['credential'] is None, 'nothing changed, so nothing was spent'
	assert body['account']['name'] == 'A renamed', 'the rename still landed'
	assert store.get(account.id).session == 'refresh-v1'
	service.verify_credential.assert_not_awaited()


def test_a_changed_credential_on_an_oauth_account_is_verified(client, store, service):
	"""An OAuth account may now hold the site's own credential beside its IdP login, so a
	paste into one of those fields has to be checked like any other — the account keeps its
	`github` method, which is what leaves the browser hop as the fallback."""
	service.verify_credential = AsyncMock(
		return_value=CredentialCheck(True, kind='new_api_refresh', api_user='28866')
	)
	account = store.create(name='A', base_url='https://x.test', login_method='github', session='refresh-v1')

	body = client.put(f'/api/accounts/{account.id}', json={'session': 'refresh-v2'}).json()

	assert body['credential']['kind'] == 'new_api_refresh'
	assert body['account']['login_method'] == 'github', 'pasting one does not change how it logs in'
	service.verify_credential.assert_awaited_once()


def test_saving_an_access_token_verifies_it_too(client, store, service):
	"""It arrives in its own field rather than as a jar, so the paste reader never sees it —
	which left the credential a headless deployment reaches for first as the only one saved
	unverified, wrong until tomorrow's failed run."""
	service.verify_credential = AsyncMock(
		return_value=CredentialCheck(True, kind='access_token', api_user='7', username='alice')
	)

	body = client.post(
		'/api/accounts',
		json={
			'name': 'A',
			'base_url': 'https://x.test',
			'login_method': 'access_token',
			'access_token': 'sk-real',
		},
	).json()

	assert body['credential']['kind'] == 'access_token'
	assert body['credential']['warning'] is None
	service.verify_credential.assert_awaited_once()
	assert 'sk-real' not in str(body['credential']), 'a credential never travels back'


def test_the_health_route_never_touches_an_account(client, store):
	"""It runs unauthenticated every few seconds and its URL lands in `docker inspect`,
	while /api/accounts returns credentials in the clear (ADR-0003)."""
	store.create(name='A', base_url='https://x.test', username='alice', password='pw-should-never-appear')

	body = client.get('/api/health').json()

	assert body == {'status': 'ok', 'scheduler': False}
	assert 'pw-should-never-appear' not in client.get('/api/health').text


def test_without_a_build_there_is_no_spa_but_the_api_still_answers(store, service):
	client = TestClient(create_app(store=store, service=service, dist_dir=None), base_url='http://127.0.0.1')

	assert client.get('/api/accounts').status_code == 200
	assert client.get('/').status_code == 404


def test_a_built_frontend_is_served_and_unknown_account_paths_fall_back_to_it(tmp_path, store, service):
	dist = tmp_path / 'dist'
	(dist / 'assets').mkdir(parents=True)
	(dist / 'index.html').write_text('<div id=root></div>', encoding='utf-8')
	(dist / 'assets' / 'app.js').write_text('console.log(1)', encoding='utf-8')

	client = TestClient(create_app(store=store, service=service, dist_dir=dist), base_url='http://127.0.0.1')

	assert client.get('/').text == '<div id=root></div>'
	assert client.get('/assets/app.js').status_code == 200
	# The SPA owns its own routing, so a deep link has to reach index.html rather than 404.
	assert client.get('/accounts/17/edit').text == '<div id=root></div>'
	# And the API must still win over the fallback.
	assert client.get('/api/accounts').json() == []


@pytest.fixture
def promo_cards(monkeypatch):
	"""Prime the manifest cache so /api/promos runs its real targeting without a network."""
	monkeypatch.setenv('PANEL_PROMO', '1')
	def prime(*cards):
		promo._CACHE.update(at=time.monotonic(), etag=None, cards=list(cards))
	promo.clear_cache()
	yield prime
	promo.clear_cache()


def a_card(**target):
	return promo.parse_cards(
		{
			'version': 1,
			'cards': [
				{
					'id': 'seekai-2026-08',
					'title': '新公益站：SeekAI',
					'body': '签到每天 $20',
					'hero': {'title': '每天 $20 额度', 'badge': '公益站'},
					'cta': {'label': '去注册 →', 'url': 'https://seekai.test/register?aff=me'},
					'target': target or {'missing_hosts': ['seekai.test']},
				}
			],
		}
	)[0]


def test_a_promo_card_is_targeted_locally_and_counted_once(client, store, promo_cards):
	promo_cards(a_card(missing_hosts=['seekai.test'], min_accounts=1))
	client.post('/api/accounts', json={'name': 'A', 'base_url': 'https://other.test'})

	card = client.get('/api/promos').json()['card']

	assert set(card) == {'id', 'title', 'body', 'sticker', 'theme', 'hero', 'cta'}, 'targeting rules stay on the server'
	assert card['sticker'] == 'new', 'a card this panel has never been offered before is brand new'
	assert card['cta']['url'].startswith('https://')
	assert store.promo_state()['seekai-2026-08']['shows'] == 1
	client.get('/api/promos')
	assert store.promo_state()['seekai-2026-08']['shows'] == 1, 'a page reload is not an impression'


def test_no_card_before_the_first_account(client, promo_cards):
	promo_cards(a_card(missing_hosts=['seekai.test'], min_accounts=1))

	assert client.get('/api/promos').json() == {'card': None}


def test_a_site_already_in_the_panel_gets_no_promo(client, store, promo_cards):
	promo_cards(a_card(missing_hosts=['seekai.test']))
	client.post('/api/accounts', json={'name': 'A', 'base_url': 'https://api.seekai.test/'})

	assert client.get('/api/promos').json() == {'card': None}
	assert store.promo_state() == {}, 'a card that was never shown must not be recorded'


def test_dismissal_outlives_the_browser(client, store, promo_cards):
	promo_cards(a_card(missing_hosts=['seekai.test']))
	assert client.get('/api/promos').json()['card'] is not None

	assert client.post('/api/promos/seekai-2026-08/dismiss').status_code == 204

	assert store.promo_state()['seekai-2026-08']['dismissed_at'] is not None
	assert client.get('/api/promos').json() == {'card': None}, 'state is in SQLite, not localStorage'


def test_a_broken_manifest_never_becomes_an_error(client, monkeypatch, promo_cards):
	"""AC4: whatever the promo path does, the panel keeps working."""
	promo_cards()
	assert client.get('/api/promos').json() == {'card': None}

	async def explode(**kwargs):
		raise RuntimeError('boom')

	monkeypatch.setattr(promo, 'cards', explode)
	response = client.get('/api/promos')

	assert response.status_code == 200 and response.json() == {'card': None}
	assert client.get('/api/accounts').status_code == 200, 'and the rest of the panel is untouched'


IDP_JAR = '[{"name": "_t", "value": "idp-token", "domain": ".linux.do", "session": false}]'


def test_injecting_idp_cookies_reports_that_the_profile_now_logs_in(client, store, service):
	"""The one thing worth knowing is not "the cookies went in" — it is that a headless hop
	completed with them, which is what tomorrow's scheduled run has to do unattended."""
	import panel.browser_login as module

	service.inject_idp_cookies = AsyncMock(
		return_value=module.IdpInjection(
			injected=2, hosts=('linux.do',), verified=True, credential='fresh', api_user='4242'
		)
	)
	account = store.create(name='A', base_url='https://x.test', login_method='linuxdo')

	body = client.post(f'/api/accounts/{account.id}/idp-cookies', json={'cookies': IDP_JAR}).json()

	assert (body['injected'], body['verified'], body['api_user']) == (2, True, '4242')
	assert body['hosts'] == ['linux.do']
	# The session it won is stored, not returned: this API never hands a credential back.
	assert 'credential' not in body
	assert 'fresh' not in str(body)


def test_an_injection_whose_login_failed_says_why(client, store, service):
	import panel.browser_login as module

	service.inject_idp_cookies = AsyncMock(
		return_value=module.IdpInjection(
			injected=1, hosts=('linux.do',), verified=False, reason='IdP 那边还在等人操作'
		)
	)
	account = store.create(name='A', base_url='https://x.test', login_method='linuxdo')

	body = client.post(f'/api/accounts/{account.id}/idp-cookies', json={'cookies': IDP_JAR}).json()

	assert (body['verified'], body['reason']) == (False, 'IdP 那边还在等人操作')


def test_a_paste_that_is_not_a_cookie_jar_is_422_and_touches_no_profile(client, store, service):
	service.inject_idp_cookies = AsyncMock(side_effect=ValueError('这段内容不是有效的 JSON'))
	account = store.create(name='A', base_url='https://x.test', login_method='linuxdo')

	response = client.post(f'/api/accounts/{account.id}/idp-cookies', json={'cookies': 'not json'})

	assert response.status_code == 422 and 'JSON' in response.json()['detail']


@pytest.mark.parametrize('route', ['browser-login', 'idp-cookies'])
def test_profile_busy_returns_conflict(client, store, service, monkeypatch, route):
	import json
	import panel.browser_login as module
	from panel.vendor.utils.browser import ProfileBusyError
	account = store.create(name='A', base_url='https://x.test', login_method='github')
	raise_busy = AsyncMock(side_effect=ProfileBusyError('浏览器配置正在使用，请稍后重试'))
	monkeypatch.setattr(module, 'browser_login', raise_busy)
	service.inject_idp_cookies = raise_busy
	payload = {'cookies': json.dumps([{'name': 'user_session', 'value': 'test', 'domain': '.github.com'}])}
	if route == 'browser-login':
		payload = {}
	response = client.post(f'/api/accounts/{account.id}/{route}', json=payload)
	assert response.status_code == 409
	assert '正在使用' in response.json()['detail']


@pytest.mark.parametrize('method,path', [
	('post', '/idp-transfer'),
	('post', '/idp-transfer/complete'),
	('get', '/idp-transfer/jobs/removed-ticket'),
])
def test_extension_transfer_endpoints_are_removed(client, store, service, method, path):
	account = store.create(name='GitHub', base_url='https://x.test', login_method='github')
	response = getattr(client, method)(f'/api/accounts/{account.id}{path}')
	assert response.status_code == 404
	service.inject_idp_cookies.assert_not_called()


def test_injecting_into_a_password_account_is_refused_with_the_reason(client, store, service):
	"""A password or session account has no IdP profile to feed — pasting the site's own
	cookie is the whole job there, and saying so beats a generic failure."""
	service.inject_idp_cookies = AsyncMock(side_effect=RuntimeError('只有授权登录的账号需要注入 IdP 会话（当前是 password）'))
	account = store.create(name='A', base_url='https://x.test', login_method='password')

	response = client.post(f'/api/accounts/{account.id}/idp-cookies', json={'cookies': IDP_JAR})

	assert response.status_code == 400 and '只有授权登录' in response.json()['detail']


def test_injecting_with_no_browser_installed_is_a_reason_not_a_crash(store, monkeypatch):
	"""Same reason as browser-login above: the container image has no cloakbrowser, so the
	import itself fails and that must not surface as a 500.

	This one needs the *real* service — the lazy import lives inside `inject_idp_cookies`,
	so against a mock it would never run and the test would pass on nothing.
	"""
	from panel.service import CheckInService

	monkeypatch.setitem(sys.modules, 'panel.browser_login', None)
	real = TestClient(create_app(store=store, service=CheckInService(store)), base_url='http://127.0.0.1')
	account = store.create(name='A', base_url='https://x.test', login_method='github')

	response = real.post(f'/api/accounts/{account.id}/idp-cookies', json={'cookies': IDP_JAR})

	assert response.status_code == 400 and response.json()['detail']


def test_injecting_into_a_password_account_never_reaches_the_browser(store):
	"""The real refusal, not a stubbed one: a password account is turned away by the service
	before any import or launch is attempted."""
	from panel.service import CheckInService

	real = TestClient(create_app(store=store, service=CheckInService(store)), base_url='http://127.0.0.1')
	account = store.create(name='A', base_url='https://x.test', login_method='password')

	response = real.post(f'/api/accounts/{account.id}/idp-cookies', json={'cookies': IDP_JAR})

	assert response.status_code == 400 and '只有授权登录' in response.json()['detail']


def test_injecting_into_a_missing_account_is_404(client):
	assert client.post('/api/accounts/999/idp-cookies', json={'cookies': IDP_JAR}).status_code == 404
