"""12ZX renewal reminders use authenticated GETs only and never submit a renewal."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient

from panel import twelvezx_renewal as renewal
from panel.app import create_app
from panel.store import AccountStore


ORIGIN = 'https://api.12zx.net'
NOW = 1_800_000_000
TOKEN = 'private-login-token'
SESSION = 'private-session-cookie'


def summary(**changes):
	return {
		'success': True,
		'data': {
			'balance': 6_250_000,
			'nearest_expiry_at': NOW + 18 * 3600,
			'expiring_quota_24h': 1_625_000,
			'key_renew_locked': False,
			'quota_renew_locked': False,
			**changes,
		},
	}


def tokens(*rows):
	return {'success': True, 'data': list(rows)}


def token(token_id=7, name='Main', status=renewal.TOKEN_STATUS_ENABLED, expiry=NOW + 18 * 3600,
		 remain=10, unlimited=False, **changes):
	return {
		'id': token_id, 'name': name, 'status': status, 'expired_time': expiry,
		'remain_quota': remain, 'unlimited_quota': unlimited, 'user_id': 42, **changes,
	}


def wire(monkeypatch, replies, *, expected_access=TOKEN, expected_session=SESSION):
	calls = []

	def handler(request):
		calls.append(request)
		# fetch_status handles ordinary exceptions. A mock mismatch must fail the test
		# even when the test expects an error response.
		if request.method != 'GET' or request.url.host != 'api.12zx.net':
			pytest.fail('expected read-only requests to 12ZX')
		if request.headers.get('authorization') != expected_access:
			pytest.fail('unexpected authorization header')
		if expected_session and expected_session not in request.headers.get('cookie', ''):
			pytest.fail('missing session cookie')
		try:
			return replies[request.url.path].pop(0)
		except (KeyError, IndexError):
			pytest.fail(f'unexpected request {request.method} {request.url.path}')

	def make_client(base_url, **kwargs):
		if base_url != ORIGIN or kwargs.get('access_token') != expected_access or kwargs.get('session') != expected_session:
			pytest.fail('unexpected 12ZX client parameters')
		return httpx.AsyncClient(
			base_url=base_url,
			headers={'Authorization': expected_access} if expected_access else {},
			cookies={'session': expected_session} if expected_session else None,
			transport=httpx.MockTransport(handler), follow_redirects=False,
		)

	monkeypatch.setattr(renewal.newapi, '_client', make_client)
	return calls


@pytest.mark.parametrize('url,expected', [
	(ORIGIN, True), (ORIGIN + '/', True), ('https://api.12zx.net:443', True),
	('http://api.12zx.net', False), ('https://ai.12zx.net', False),
	('https://api.12zx.net/other', False), ('https://user@api.12zx.net', False),
])
def test_exact_official_origin_only(url, expected):
	assert renewal.matches_site(url) is expected


async def test_reads_summary_and_tokens_and_marks_six_hour_window_due(monkeypatch, tmp_path):
	replies = {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=summary())],
		renewal.TOKENS_PATH: [httpx.Response(200, json=tokens(
			token(7, 'Main', key='do-not-return-this-token-key'),
			token(8, 'Permanent', expiry=-1, status=renewal.TOKEN_STATUS_ENABLED, unlimited=True),
			token(9, 'Disabled', status=renewal.TOKEN_STATUS_DISABLED),
			token(10, 'Empty', status=renewal.TOKEN_STATUS_EXPIRED, remain=0),
		))],
	}
	calls = wire(monkeypatch, replies)
	account = AccountStore(tmp_path / 'panel.db').create(
		name='12ZX', base_url=ORIGIN, access_token=TOKEN, session=SESSION,
	)

	result = await renewal.fetch_status(account, now=NOW)

	assert result['status'] == 'success'
	assert result['key_due_count'] == 1 and result['balance_due'] is True
	assert result['reminder_due'] is True
	assert result['balance'] == 12.5 and result['nearest_expiry_at'] == NOW + 18 * 3600
	assert result['expiring_quota_24h'] == 3.25
	assert [item['can_renew'] for item in result['tokens']] == [True, True, False, False]
	assert [request.url.path for request in calls] == [renewal.SUMMARY_PATH, renewal.TOKENS_PATH]
	assert all(request.method == 'GET' for request in calls)
	assert TOKEN not in str(result) and SESSION not in str(result)
	assert 'do-not-return-this-token-key' not in str(result)


@pytest.mark.parametrize('expiry', [0, NOW - 1, NOW, NOW + 18 * 3600 + 1])
async def test_only_unexpired_public_balance_in_the_window_is_due(monkeypatch, tmp_path, expiry):
	wire(monkeypatch, {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=summary(
			nearest_expiry_at=expiry, balance=1, expiring_quota_24h=int(expiry > NOW),
		))],
		renewal.TOKENS_PATH: [httpx.Response(200, json=tokens())],
	}, expected_session=None)
	account = AccountStore(tmp_path / 'panel.db').create(name='12ZX', base_url=ORIGIN, access_token=TOKEN)

	result = await renewal.fetch_status(account, now=NOW)

	assert result['status'] == 'success'
	if expiry == 0:
		assert result['nearest_expiry_at'] is None
	assert not result['balance_due'] and not result['reminder_due']
	assert result['balance'] == 0.000002
	assert result['expiring_quota_24h'] == (0.000002 if expiry > NOW else 0)


async def test_unlimited_tokens_accept_minus_one_remaining_quota(monkeypatch, tmp_path):
	wire(monkeypatch, {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=summary(balance=0, nearest_expiry_at=0, expiring_quota_24h=0))],
		renewal.TOKENS_PATH: [httpx.Response(200, json=tokens(
			token(7, remain=-1, unlimited=True),
			token(8, status=renewal.TOKEN_STATUS_EXPIRED, expiry=NOW - 1, remain=-1, unlimited=True),
			token(9, expiry=-1, remain=-1, unlimited=True),
		))],
	}, expected_session=None)
	account = AccountStore(tmp_path / 'panel.db').create(name='12ZX', base_url=ORIGIN, access_token=TOKEN, api_user='42')

	result = await renewal.fetch_status(account, now=NOW)

	assert result['status'] == 'success'
	assert result['key_due_count'] == 2 and not result['balance_due']
	assert [row['reminder_due'] for row in result['tokens']] == [True, True, False]


async def test_renewal_locks_are_respected(monkeypatch, tmp_path):
	replies = {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=summary(
			nearest_expiry_at=NOW + 18 * 3600, key_renew_locked=True,
			quota_renew_locked=True,
		))],
		renewal.TOKENS_PATH: [httpx.Response(200, json=tokens(token(expiry=NOW + 18 * 3600)))],
	}
	wire(monkeypatch, replies)
	account = AccountStore(tmp_path / 'panel.db').create(name='12ZX', base_url=ORIGIN, access_token=TOKEN, session=SESSION)

	result = await renewal.fetch_status(account, now=NOW)

	assert result['key_renew_locked'] is True and result['quota_renew_locked'] is True
	assert result['key_due_count'] == 0 and result['balance_due'] is False
	assert result['tokens'][0]['can_renew'] is False and result['reminder_due'] is False


@pytest.mark.parametrize('bad_summary', [
	{'success': True, 'data': {'balance': 10}},
	{'success': False, 'data': {}},
	{'success': True, 'data': {'balance': 'invalid', 'nearest_expiry_at': 0,
		'expiring_quota_24h': 0, 'key_renew_locked': False, 'quota_renew_locked': False}},
])
async def test_incomplete_summary_fails_closed(monkeypatch, tmp_path, bad_summary):
	replies = {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=bad_summary)],
		renewal.TOKENS_PATH: [httpx.Response(200, json=tokens())],
	}
	calls = wire(monkeypatch, replies, expected_session=None)
	account = AccountStore(tmp_path / 'panel.db').create(name='12ZX', base_url=ORIGIN, access_token=TOKEN)

	result = await renewal.fetch_status(account, now=NOW)

	assert calls and calls[0].url.path == renewal.SUMMARY_PATH
	assert result['status'] == 'error' and not result['reminder_due']


@pytest.mark.parametrize('bad_tokens', [
	tokens(token(status='enabled')),
	tokens(token(remain=-1)),
	tokens(token(remain=-2, unlimited=True)),
	tokens(token(7), token(7)),
	tokens(token(7), token(8, user_id=43)),
], ids=['status', 'limited-negative', 'unlimited-invalid-negative', 'duplicate-id', 'wrong-user'])
async def test_malformed_token_list_does_not_manufacture_a_reminder(monkeypatch, tmp_path, bad_tokens):
	replies = {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=summary())],
		renewal.TOKENS_PATH: [httpx.Response(200, json=bad_tokens)],
	}
	calls = wire(monkeypatch, replies, expected_session=None)
	account = AccountStore(tmp_path / 'panel.db').create(name='12ZX', base_url=ORIGIN, access_token=TOKEN, api_user='42')

	result = await renewal.fetch_status(account, now=NOW)

	assert [request.url.path for request in calls] == [renewal.SUMMARY_PATH, renewal.TOKENS_PATH]
	assert result['status'] == 'error' and result['key_due_count'] == 0
	assert not result['tokens'] and not result['reminder_due']


async def test_missing_credential_and_wrong_site_never_make_http_requests(monkeypatch, tmp_path):
	def forbidden(*args, **kwargs):
		pytest.fail('requests without an exact 12ZX origin and credential are forbidden')

	monkeypatch.setattr(renewal.newapi, '_client', forbidden)
	store = AccountStore(tmp_path / 'panel.db')
	no_credential = store.create(name='12ZX', base_url=ORIGIN)
	other_site = store.create(name='Other', base_url='https://other.test', access_token=TOKEN)

	assert '保存' in (await renewal.fetch_status(no_credential))['error']
	assert '仅支持' in (await renewal.fetch_status(other_site))['error']


async def test_monitor_snapshot_and_manual_refresh_contract(monkeypatch, tmp_path):
	store = AccountStore(tmp_path / 'panel.db')
	account = store.create(name='12ZX', base_url=ORIGIN, access_token=TOKEN)
	replies = {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=summary())],
		renewal.TOKENS_PATH: [httpx.Response(200, json=tokens(token()))],
	}
	wire(monkeypatch, replies, expected_session=None)
	monitor = renewal.RenewalMonitor(store)

	assert monitor.snapshot(enabled=True)['items'][0]['status'] == 'pending'
	assert await monitor.check_once(now=NOW) == {'checked': 1, 'due_count': 1, 'failed': 0}
	snapshot = monitor.snapshot(enabled=True)
	assert snapshot['interval_hours'] == 6
	assert snapshot['official_url'] == renewal.OFFICIAL_URL
	assert snapshot['items'][0]['account_id'] == account.id
	assert monitor.snapshot(enabled=False)['interval_hours'] is None


async def test_scheduler_checks_local_deadlines_on_start_and_every_thirty_seconds(monkeypatch):
	monitor = MagicMock()
	monitor.tick = AsyncMock()

	async def stop_after_sleep(seconds):
		assert seconds == 30
		raise RuntimeError('stop test loop')

	monkeypatch.setattr(asyncio, 'sleep', stop_after_sleep)
	with pytest.raises(RuntimeError, match='stop test loop'):
		await renewal.loop(monitor)
	monitor.tick.assert_awaited_once_with()


def test_api_exposes_status_and_check_only_through_read_only_upstream_calls(tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'panel.db')
	store.create(name='12ZX', base_url=ORIGIN, access_token=TOKEN)
	replies = {
		renewal.SUMMARY_PATH: [httpx.Response(200, json=summary())],
		renewal.TOKENS_PATH: [httpx.Response(200, json=tokens(token()))],
	}
	calls = wire(monkeypatch, replies, expected_session=None)
	monkeypatch.setattr(renewal.time, 'time', lambda: NOW)
	service = MagicMock()
	service.delete.side_effect = lambda account_id, **kwargs: store.delete(account_id) or False

	with TestClient(create_app(store=store, service=service), base_url='http://127.0.0.1') as panel:
		assert panel.get('/api/12zx-renewal').json()['items'][0]['status'] == 'pending'
		response = panel.post('/api/12zx-renewal/check')

	assert response.status_code == 200
	assert response.json() == {'checked': 1, 'due_count': 1, 'failed': 0}
	assert len(calls) == 2 and all(call.method == 'GET' for call in calls)
