"""12ZX scheduling and manual actions through the local panel API."""
import asyncio
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from panel import announcements, model_monitor, scheduler, twelvezx_renewal as renewal
from panel.app import create_app
from panel.store import AccountStore


API = '/api/12zx-renewal'
TOKEN = 'private-12zx-dashboard-token'
SESSION = 'private-12zx-session'


@pytest.fixture
def store(tmp_path):
	return AccountStore(tmp_path / 'panel.db')


@pytest.fixture
def account(store):
	return store.create(name='Main', base_url=renewal.ORIGIN, api_user='42', access_token=TOKEN, session=SESSION)


@pytest.fixture(autouse=True)
def blocked_read(monkeypatch):
	# Stop before any site interaction so an in-flight job can be inspected
	# deterministically, including when the application shuts down.
	async def pending(account, now=None):
		await asyncio.wait_for(asyncio.Event().wait(), timeout=5)

	read = AsyncMock(side_effect=pending)
	monkeypatch.setattr(renewal, 'fetch_status', read)
	return read


def panel(store, *, scheduler_on=False):
	app = create_app(store=store, service=MagicMock(), enable_scheduler=scheduler_on)
	return TestClient(app, base_url='http://127.0.0.1')


def snapshot(client):
	response = client.get(API)
	assert response.status_code == 200
	assert TOKEN not in response.text and SESSION not in response.text
	return response.json()


def test_scheduler_off_preserves_settings_and_allows_turning_off(store, account, blocked_read):
	settings = f'{API}/{account.id}/settings'
	with panel(store) as client:
		status = snapshot(client)
		assert status['interval_hours'] is None
		item, = status['items']
		assert item['auto_enabled'] is False and item['renewal_status'] == 'idle'
		assert item['next_run_at'] is item['last_attempt_at'] is item['renewal_message'] is None
		assert client.put(settings, json={'enabled': True}).status_code == 409
		assert not store.renewal_state(account.id)['auto_enabled']

		# Saved preferences can outlive the server's global scheduler setting.
		assert store.set_renewal_enabled(account, True)
		assert snapshot(client)['items'][0]['auto_enabled'] is True
		assert client.put(settings, json={'enabled': False}).json() == {'enabled': False}
		assert not store.renewal_state(account.id)['auto_enabled']
	blocked_read.assert_not_awaited()


@pytest.mark.parametrize('payload', [{}, {'enabled': 'false'}, {'enabled': 1}, {'enabled': None}])
def test_settings_require_a_boolean(store, account, payload, blocked_read):
	with panel(store) as client:
		assert client.put(f'{API}/{account.id}/settings', json=payload).status_code == 422
		assert not store.renewal_state(account.id)['auto_enabled']
	blocked_read.assert_not_awaited()


def test_manual_run_is_exclusive_even_when_scheduler_is_off(store, account, blocked_read):
	run = f'{API}/{account.id}/run'
	with panel(store) as client:
		assert client.post(run).json() == {'started': True}
		item, = snapshot(client)['items']
		assert item['renewal_status'] == 'running' and item['last_attempt_at']
		assert item['auto_enabled'] is False and item['next_run_at'] is None
		assert client.post(run).status_code == 409
	blocked_read.assert_awaited_once()
	assert store.renewal_state(account.id)['renewal_status'] != 'running'


@pytest.mark.parametrize('payload', [{'interactive': 'false'}, {'interactive': 1}, {'interactive': None}])
def test_run_requires_a_real_boolean_for_the_browser_mode(store, account, payload, blocked_read):
	with panel(store) as client:
		assert client.post(f'{API}/{account.id}/run', json=payload).status_code == 422
	blocked_read.assert_not_awaited()


def test_run_can_explicitly_request_background_without_changing_automatic_settings(monkeypatch, store, account):
	started = []
	def start(self, current, **options):
		started.append((current.id, options))
		return True
	monkeypatch.setattr(renewal.RenewalMonitor, 'start', start)
	with panel(store) as client:
		assert client.post(f'{API}/{account.id}/run', json={'interactive': False}).json() == {'started': True}
	assert started == [(account.id, {'manual': True, 'interactive': False})]
	assert not store.renewal_state(account.id)['auto_enabled']


def test_enabling_starts_one_check_and_reserves_the_next_six_hour_slot(monkeypatch, store, account, blocked_read):
	# Exercise the settings handler without any unrelated scheduler startup work.
	for module in (scheduler, announcements, model_monitor, renewal):
		monkeypatch.setattr(module, 'loop', AsyncMock())
	monkeypatch.setattr(scheduler, 'chat_request_loop', AsyncMock())
	settings = f'{API}/{account.id}/settings'
	with panel(store, scheduler_on=True) as client:
		assert client.put(settings, json={'enabled': True}).json() == {'enabled': True}
		assert client.put(settings, json={'enabled': True}).json() == {'enabled': True}
		status = snapshot(client)
		assert status['interval_hours'] == 6
		item, = status['items']
		assert item['auto_enabled'] is True and item['renewal_status'] == 'running'
		next_at = datetime.fromisoformat(item['next_run_at'])
		assert next_at - datetime.fromisoformat(item['last_attempt_at']) == timedelta(hours=6)
		assert client.post(f'{API}/{account.id}/run').status_code == 409
		assert client.put(settings, json={'enabled': False}).json() == {'enabled': False}
		item, = snapshot(client)['items']
		assert not item['auto_enabled'] and item['next_run_at'] is None
		assert item['renewal_status'] != 'running'
	blocked_read.assert_awaited_once()


def test_invalid_targets_are_rejected_before_launch(store, blocked_read):
	disabled = store.create(name='Off', base_url=renewal.ORIGIN, enabled=False, access_token=TOKEN)
	other = store.create(name='Other', base_url=renewal.ORIGIN + '.example', access_token=TOKEN)
	with panel(store) as client:
		assert snapshot(client)['items'] == []
		for account_id, code in ((disabled.id, 400), (other.id, 400), (9999, 404)):
			assert client.put(f'{API}/{account_id}/settings', json={'enabled': False}).status_code == code
			assert client.post(f'{API}/{account_id}/run').status_code == code
			assert store.renewal_state(account_id)['last_attempt_at'] is None
	blocked_read.assert_not_awaited()


def test_cross_origin_requests_cannot_change_settings_or_open_a_window(store, account, blocked_read):
	assert store.set_renewal_enabled(account, True)
	headers = {'Origin': 'https://other.example'}
	with panel(store) as client:
		settings = f'{API}/{account.id}/settings'
		assert client.put(settings, json={'enabled': False}, headers=headers).status_code == 403
		assert client.post(f'{API}/{account.id}/run', headers=headers).status_code == 403
		item, = snapshot(client)['items']
		assert item['auto_enabled'] and item['last_attempt_at'] is None
	blocked_read.assert_not_awaited()
