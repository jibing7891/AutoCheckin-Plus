"""Durable account-scoped renewal settings, reservations and verified outcomes."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from panel.store import AccountStore


NOW = datetime(2026, 12, 24, 8, tzinfo=timezone(timedelta(hours=8)))
INTERVAL_S = 6 * 3600


@pytest.fixture
def store(tmp_path):
	return AccountStore(tmp_path / 'panel.db')


@pytest.fixture
def account(store):
	return store.create(name='Main', base_url='https://api.12zx.net', username='one', api_user='10')


def reserve(store, account, now=NOW, *, manual=False):
	return store.reserve_renewal(account, now, manual=manual, interval_s=INTERVAL_S)


def test_opt_in_and_schedule_survive_restart_and_duplicate_saves(store, account):
	initial = store.renewal_state(account.id)
	assert initial == {
		'auto_enabled': False, 'next_run_at': None, 'last_attempt_at': None,
		'renewal_status': 'idle', 'renewal_message': None,
	}
	assert reserve(store, account) is None
	assert store.set_renewal_enabled(account, True)
	assert store.renewal_state(account.id) == {**initial, 'auto_enabled': True}
	attempt = reserve(store, account)
	assert attempt == '2026-12-24T00:00:00+00:00'
	assert store.finish_renewal(account, attempt, 'success', '已核实有效期')
	reopened = AccountStore(store.db_path)
	assert reopened.set_renewal_enabled(account, True)
	assert reopened.renewal_state(account.id) == {
		'auto_enabled': True, 'next_run_at': '2026-12-24T06:00:00+00:00', 'last_attempt_at': attempt,
		'renewal_status': 'success', 'renewal_message': '已核实有效期',
	}
	assert reserve(reopened, account, NOW + timedelta(seconds=INTERVAL_S - 1)) is None
	assert reserve(reopened, account, NOW + timedelta(seconds=INTERVAL_S))
	assert reopened.get(account.id) == account


def test_manual_attempt_works_without_opt_in_and_moves_next_automatic_run(store, account):
	attempt = reserve(store, account, manual=True)
	assert store.renewal_state(account.id)['next_run_at'] is None
	assert store.set_renewal_enabled(account, False)
	assert store.finish_renewal(account, attempt, 'needs_verification', '请在官网验证')
	assert reserve(store, account) is None
	assert store.set_renewal_enabled(account, True)
	assert reserve(store, account, NOW + timedelta(minutes=1))
	assert reserve(store, account, NOW + timedelta(minutes=2), manual=True) is None
	reclaimed = reserve(store, account, NOW + timedelta(minutes=11), manual=True)
	assert reclaimed
	assert store.renewal_state(account.id)['next_run_at'] == '2026-12-24T06:11:00+00:00'
	assert store.finish_renewal(account, reclaimed, 'partial', '部分已完成')
	assert not store.finish_renewal(account, reclaimed, 'success', '重复回执')


def test_concurrent_ticks_claim_a_single_reservation(store, account):
	store.set_renewal_enabled(account, True)
	with ThreadPoolExecutor(max_workers=4) as executor:
		results = list(executor.map(lambda manual: reserve(store, account, manual=manual), [False, True] * 3))
	assert sum(result is not None for result in results) == 1
	first = store.renewal_state(account.id)['last_attempt_at']
	other = reserve(store, account, NOW + timedelta(minutes=12), manual=True)
	assert not store.finish_renewal(account, first, 'success', '旧预约')
	assert store.finish_renewal(account, other, 'error', '检查失败')


def test_interrupted_run_can_be_retried_without_losing_the_next_slot(store, account):
	now = datetime.now(timezone.utc)
	start = now - timedelta(minutes=11)
	store.set_renewal_enabled(account, True)
	assert reserve(store, account, start)
	state = AccountStore(store.db_path).renewal_state(account.id)
	assert state['renewal_status'] == 'error' and '超时' in state['renewal_message']
	assert state['next_run_at'] == (start + timedelta(seconds=INTERVAL_S)).isoformat()
	assert reserve(store, account, now) is None
	assert reserve(store, account, now, manual=True)
	assert store.renewal_state(account.id)['renewal_status'] == 'running'


def test_turning_off_auto_cancels_the_active_attempt_and_preserves_other_accounts(store, account):
	second = store.create(name='Other', base_url=account.base_url)
	store.set_renewal_enabled(account, True)
	store.set_renewal_enabled(second, True)
	first = reserve(store, account)
	assert store.set_renewal_enabled(account, False)
	state = store.renewal_state(account.id)
	assert not state['auto_enabled'] and state['next_run_at'] is None and state['renewal_status'] == 'skipped'
	assert store.set_renewal_enabled(account, True)
	new = reserve(store, account)
	assert new and new != first
	assert not store.finish_renewal(account, first, 'success', '旧预约')
	assert store.finish_renewal(account, new, 'success', '成功')
	assert store.renewal_state(second.id)['auto_enabled']
	assert store.renewal_state(second.id)['renewal_status'] == 'idle'


@pytest.mark.parametrize('change', [
	{'base_url': 'https://other.test'}, {'username': 'someone'}, {'api_user': '22'}, {'login_method': 'session'},
])
def test_login_changes_clear_consent_and_block_old_results(store, account, change):
	store.set_renewal_enabled(account, True)
	first = reserve(store, account)
	store.update(account.id, **change)
	assert not store.set_renewal_enabled(account, True)
	assert reserve(store, account, manual=True) is None
	assert not store.finish_renewal(account, first, 'success', '旧预约')
	assert store.renewal_state(account.id)['renewal_status'] == 'idle'
	assert not store.renewal_state(account.id)['auto_enabled']
	assert store.renewal_state(account.id)['last_attempt_at'] is None


def test_account_disable_invalidates_pending_work_and_delete_removes_results(store, account):
	store.set_renewal_enabled(account, True)
	first = reserve(store, account)
	store.update(account.id, enabled=False)
	assert not store.finish_renewal(account, first, 'success', '旧预约')
	assert reserve(store, account, manual=True) is None
	store.update(account.id, enabled=True, api_user=10, name='Renamed', session='updated')
	assert not store.finish_renewal(account, first, 'success', '旧预约')
	assert store.renewal_state(account.id)['auto_enabled']
	store.delete(account.id)
	assert not store.renewal_state(account.id)['auto_enabled']
	assert not store.set_renewal_enabled(account, True)
	assert reserve(store, account, manual=True) is None


def test_other_sites_and_invalid_outcomes_are_rejected(store, account):
	other = store.create(name='Other', base_url='https://api.12zx.net.example')
	assert not store.set_renewal_enabled(other, True)
	assert reserve(store, other, manual=True) is None
	attempt = reserve(store, account, datetime.now(timezone.utc), manual=True)
	with pytest.raises(ValueError):
		store.finish_renewal(account, attempt, 'running', '重复预约')
	assert store.renewal_state(account.id)['renewal_message'] is None
