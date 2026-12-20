"""Exercise the panel's store, API and service against a synthetic Luna account."""
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from panel import luna_cards, luna_pot, scheduler, service, sub2api
from panel.app import create_app
from panel.service import CheckInService
from panel.store import AccountStore


@pytest.fixture
def pool(tmp_path, monkeypatch):
	db = tmp_path / 'accounts.db'
	store = AccountStore(db)
	account = store.create(name='测试', base_url='https://freeapi.site', login_method='access_token', access_token='demo')
	pool = SimpleNamespace(
		store=store, db=db, id=account.id, service=CheckInService(store),
		now=datetime(2026, 12, 6, 10, 0, tzinfo=luna_pot.POT_TZ), balance=3200,
		draw_at='2026-12-06T12:00:00+08:00', status='open', entries=0,
		timeout=False, timeout_after_debit=False, won=False, posts=0, reads=0,
		on_balance_read=None, balance_unavailable_after_entry=False,
	)
	monkeypatch.setattr(service, '_pot_now', lambda: pool.now)

	def handler(request):
		assert request.url.host == 'freeapi.site'
		assert request.headers['authorization'] == 'Bearer demo'
		if request.url.path == luna_pot.POT_PATH:
			if request.method == 'POST':
				pool.posts += 1
				if pool.timeout:
					raise httpx.ReadTimeout('unconfirmed', request=request)
				pool.entries += 1
				pool.balance -= 1000
				if pool.timeout_after_debit:
					raise httpx.ReadTimeout('receipt lost', request=request)
			else:
				assert request.method == 'GET'
				pool.reads += 1
			data = {
				'status': pool.status, 'draw_at': pool.draw_at, 'my_entry_count': pool.entries,
				'i_won': pool.won, 'total_amount': 9000,
			}
		else:
			assert (request.method, request.url.path) == ('GET', luna_cards.STATUS_PATH)
			if pool.on_balance_read:
				pool.on_balance_read()
			if pool.balance_unavailable_after_entry and pool.posts:
				raise httpx.ReadTimeout('balance unavailable', request=request)
			data = {
				'balance': pool.balance, 'cost': 100, 'daily_limit': 3, 'draws_used': 0,
				'draws_available': 3, 'checked_in': False, 'used_api': False, 'posted_message': False,
			}
		return httpx.Response(200, json={'code': 0, 'data': data})

	def client(base_url, access_token=None):
		return httpx.AsyncClient(
			base_url=base_url, transport=httpx.MockTransport(handler),
			headers={'Authorization': f'Bearer {access_token}'} if access_token else {},
		)

	monkeypatch.setattr(sub2api, '_client', client)
	return pool


async def test_reading_result_never_enters_even_after_enabling(pool):
	pool.store.set_luna_pot_enabled(pool.id, True)
	result = await pool.service.luna_pot(pool.id)
	assert pool.reads > 0 and pool.posts == 0
	assert result['round']['participation'] == 'not_joined'


@pytest.mark.parametrize(
	('hour', 'balance', 'entries', 'status', 'enabled'),
	[
		(12, 1500, 0, 'open', True),
		(13, 1500, 0, 'open', True),
		(10, 999, 0, 'open', True),
		(10, 1500, 1, 'open', True),
		(10, 1500, 0, 'closed', True),
		(10, 1500, 0, 'open', False),
	],
)
async def test_auto_enter_respects_deadline_balance_site_and_opt_in(pool, hour, balance, entries, status, enabled):
	pool.now = pool.now.replace(hour=hour)
	pool.balance, pool.entries, pool.status = balance, entries, status
	pool.store.set_luna_pot_enabled(pool.id, enabled)
	await pool.service.luna_pot(pool.id, auto_enter=True)
	assert pool.posts == 0


async def test_timeout_then_restart_only_checks_status_for_the_same_round(pool):
	pool.store.set_luna_pot_enabled(pool.id, True)
	pool.timeout = True
	await pool.service.luna_pot(pool.id, auto_enter=True)
	assert pool.posts == 1 and pool.entries == 0

	reopened = AccountStore(pool.db)
	reopened.set_luna_pot_enabled(pool.id, False)
	reopened.set_luna_pot_enabled(pool.id, True)
	pool.timeout = False
	await CheckInService(reopened).luna_pot(pool.id, auto_enter=True)
	assert pool.posts == 1


async def test_lost_receipt_reconciles_a_debit_with_get_and_updates_balance(pool):
	pool.store.set_luna_pot_enabled(pool.id, True)
	pool.timeout_after_debit = True
	result = await pool.service.luna_pot(pool.id, auto_enter=True)
	assert result['round']['participation'] == 'joined'
	assert result['error'] is None
	assert pool.posts == 1
	assert pool.store.get(pool.id).last_quota == 2200


async def test_failed_balance_refresh_preserves_confirmed_entry(pool):
	pool.store.set_luna_pot_enabled(pool.id, True)
	pool.balance_unavailable_after_entry = True
	result = await pool.service.luna_pot(pool.id, auto_enter=True)
	assert result['round']['participation'] == 'joined'
	assert result['error'] == '官网已确认投入，余额暂未更新'
	assert pool.posts == 1


@pytest.mark.parametrize('change', ['deadline', 'disabled', 'manual_entry'])
async def test_rechecks_eligibility_after_reading_balance(pool, change):
	pool.store.set_luna_pot_enabled(pool.id, True)

	def change_before_submission():
		if change == 'deadline':
			pool.now = pool.now.replace(hour=12)
		elif change == 'disabled':
			pool.store.set_luna_pot_enabled(pool.id, False)
		else:
			pool.entries = 1

	pool.on_balance_read = change_before_submission
	await pool.service.luna_pot(pool.id, auto_enter=True)
	assert pool.posts == 0


async def test_one_entry_per_day_and_a_settled_result_remains_visible_next_day(pool):
	pool.store.set_luna_pot_enabled(pool.id, True)
	day_one = await pool.service.luna_pot(pool.id, auto_enter=True)
	await pool.service.luna_pot(pool.id, auto_enter=True)
	assert pool.posts == 1
	assert day_one['round']['participation'] == 'joined'

	pool.now = pool.now.replace(hour=12)
	pool.status, pool.won = 'drawn', True
	settled = await pool.service.luna_pot(pool.id, auto_enter=True)
	assert (settled['round']['result'], settled['round']['prize']) == ('won', 9000)
	assert pool.posts == 1

	pool.status, pool.entries, pool.won = 'open', 0, False
	pool.now = pool.now.replace(day=7, hour=10)
	pool.draw_at = '2026-12-07T12:00:00+08:00'
	day_two = await pool.service.luna_pot(pool.id, auto_enter=True)
	assert pool.posts == 2
	assert day_two['previous']['day'] == '2026-12-06' and day_two['previous']['result'] == 'won'


def test_enabling_route_effective_immediately_and_reading_results_never_spends(pool):
	app = create_app(store=pool.store, service=pool.service)
	with TestClient(app, base_url='http://127.0.0.1') as client:
		url = f'/api/accounts/{pool.id}/luna-pot'
		assert client.get(url).json()['enabled'] is False
		assert pool.posts == 0
		assert client.put(url, json={'enabled': True}).json()['enabled'] is True
		assert pool.posts == 1
		assert client.get(url).json()['round']['participation'] == 'joined'
		assert pool.posts == 1
		assert client.put(url, json={'enabled': False}).json()['enabled'] is False
		assert pool.posts == 1


async def test_scheduler_enters_once_and_checks_result_after_noon_even_after_opt_out(pool, monkeypatch):
	class Clock(datetime):
		@classmethod
		def now(cls, tz=None):
			return pool.now.astimezone(tz)

	monkeypatch.setattr(scheduler, 'datetime', Clock)
	monkeypatch.setattr(scheduler, 'due', lambda account: False)
	monkeypatch.setattr(scheduler, 'lucky_cards_due', lambda account: False)
	pool.store.set_luna_pot_enabled(pool.id, True)
	await scheduler.run_once(pool.store, pool.service)
	await scheduler.run_once(pool.store, pool.service)
	assert pool.posts == 1

	pool.store.set_luna_pot_enabled(pool.id, False)
	pool.now = pool.now.replace(hour=12)
	pool.status = 'drawn'
	await scheduler.run_once(pool.store, pool.service)
	settled, _ = pool.store.luna_pot_rounds(pool.id, '2026-12-06')
	assert settled['result'] == 'lost' and pool.posts == 1
