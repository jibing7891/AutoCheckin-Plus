"""Scheduling, consent, and expiry confirmation with a simulated 12ZX site."""
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from panel import twelvezx_browser as browser, twelvezx_renewal as renewal
from panel.store import AccountStore


@pytest.fixture
def setup(tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'panel.db')
	account = store.create(name='Main', base_url=renewal.ORIGIN, api_user='42', access_token='private-key')
	monitor = renewal.RenewalMonitor(store)
	read = AsyncMock()
	submit = AsyncMock()
	opened = []

	@asynccontextmanager
	async def page(a, *, interactive):
		opened.append((a.id, interactive))
		yield object()

	monkeypatch.setattr(renewal, 'fetch_status', read)
	monkeypatch.setattr(browser, 'open_page', page)
	monkeypatch.setattr(browser, 'submit', submit)
	return monitor, account, read, submit, opened


def status(*, tokens=(True,), balance=True):
	now = int(time.time())
	return dict(
		status='success', checked_at=datetime.now(timezone.utc).isoformat(), balance=1.5,
		balance_due=balance, nearest_expiry_at=now + (3600 if balance else 86400),
		reminder_due=balance or any(tokens), key_due_count=sum(tokens),
		tokens=[dict(id=i+3, status=1, reminder_due=due, expired_time=now + (100 if due else 86400))
				for i, due in enumerate(tokens)],
	)


async def wait_for_job(monitor, account):
	await monitor._jobs[account.id]
	return monitor.store.renewal_state(account.id)


async def test_six_hour_check_survives_restart_and_refresh_cannot_launch_a_browser(setup):
	monitor, account, read, submit, opened = setup
	read.return_value = status()
	await monitor.tick()
	await monitor.tick()
	assert read.await_count == 1
	assert not opened
	assert monitor.store.set_renewal_enabled(account, True)
	await monitor.check_once()
	assert not opened
	read.side_effect = [status(), status(tokens=[False], balance=False)]
	await monitor.tick()
	assert not monitor.start(account, manual=True)
	state = await wait_for_job(monitor, account)
	assert state['renewal_status'] == 'success'
	assert datetime.fromisoformat(state['next_run_at']) >= datetime.fromisoformat(state['last_attempt_at']) + timedelta(hours=6)
	assert opened == [(account.id, False)]
	assert submit.await_args.args[2]['id'] == 3 and submit.await_args.args[3]
	assert not monitor.snapshot(enabled=True)['items'][0]['reminder_due']
	other = renewal.RenewalMonitor(monitor.store)
	read.side_effect = None
	await other.tick()
	await other.tick()
	submit.assert_awaited_once()
	assert read.await_count == 5


async def test_overdue_schedule_is_claimed_once_and_no_work_skips_browser(setup):
	monitor, account, read, submit, opened = setup
	store = monitor.store
	store.set_renewal_enabled(account, True)
	stamp = store.reserve_renewal(account, datetime.now(timezone.utc)-timedelta(hours=7),
								   manual=False, interval_s=renewal.TICK_S)
	store.finish_renewal(account, stamp, 'success', '上次成功')
	read.return_value = status(tokens=(False,), balance=False)
	await monitor.tick()
	await monitor.tick()
	assert (await wait_for_job(monitor, account))['renewal_status'] == 'skipped'
	assert not opened
	read.assert_awaited_once()
	submit.assert_not_awaited()


async def test_manual_balance_only_uses_visible_dashboard(setup):
	monitor, account, read, submit, opened = setup
	read.side_effect = [status(tokens=[]), status(tokens=[], balance=False)]
	assert monitor.start(account, manual=True)
	state = await wait_for_job(monitor, account)
	assert state['renewal_status'] == 'success' and not state['auto_enabled']
	assert submit.await_args.args[2:] == (None, True)
	assert submit.await_args.kwargs['interactive']
	assert opened == [(account.id, True)]


async def test_user_can_request_a_background_attempt_without_enabling_the_schedule(setup):
	monitor, account, read, submit, opened = setup
	read.side_effect = [status(), status(tokens=[False], balance=False)]
	assert monitor.start(account, manual=True, interactive=False)
	state = await wait_for_job(monitor, account)
	assert state['renewal_status'] == 'success' and not state['auto_enabled']
	assert state['next_run_at'] is None
	assert opened == [(account.id, False)]
	assert submit.await_args.kwargs['interactive'] is False


async def test_updated_credential_invalidates_snapshot_and_stays_private(setup):
	monitor, account, read, submit, _ = setup
	read.return_value = dict(status(), account_id=account.id)
	await monitor.check_once()
	assert monitor.snapshot(enabled=True)['items'][0]['status'] == 'success'
	monitor.store.update(account.id, access_token='replacement-secret')
	snapshot = monitor.snapshot(enabled=True)
	assert snapshot['items'][0]['status'] == 'pending'
	assert 'private-key' not in str(snapshot) and 'replacement-secret' not in str(snapshot)
	submit.assert_not_awaited()


async def test_multiple_tokens_attach_balance_once_and_verify_each_submission(setup):
	monitor, account, read, submit, opened = setup
	read.side_effect = [status(tokens=[True, True]), status(tokens=[False, True], balance=False),
						status(tokens=[False, False], balance=False)]
	assert monitor.start(account, manual=True)
	assert (await wait_for_job(monitor, account))['renewal_status'] == 'success'
	assert [(call.args[2]['id'], call.args[3]) for call in submit.await_args_list] == [(3, True), (4, False)]
	assert read.await_count == 3
	assert len(opened) == 1


@pytest.mark.parametrize('after,expected', [
	(status(), 'error'),
	(status(tokens=[False]), 'partial'),
	(status(tokens=[], balance=False), 'partial'),
	({'status': 'error'}, 'error'),
])
async def test_successful_click_alone_cannot_confirm_renewal(setup, after, expected):
	monitor, account, read, submit, _ = setup
	read.side_effect = [status(), after]
	assert monitor.start(account, manual=True)
	state = await wait_for_job(monitor, account)
	assert state['renewal_status'] == expected
	submit.assert_awaited_once()


async def test_verification_pending_halts_without_retries(setup):
	monitor, account, read, submit, _ = setup
	read.return_value = status(tokens=[True, True])
	submit.side_effect = browser.NeedsVerification('需要本人验证')
	monitor.store.set_renewal_enabled(account, True)
	await monitor.tick()
	state = await wait_for_job(monitor, account)
	assert state['renewal_status'] == 'needs_verification'
	await monitor.tick()
	read.assert_awaited_once()
	submit.assert_awaited_once()


@pytest.mark.parametrize('success', [True, False])
async def test_uncertain_outcome_is_rechecked_without_leaking_or_repeating(setup, success):
	monitor, account, read, submit, _ = setup
	read.side_effect = [status(), status(tokens=[not success], balance=not success)]
	submit.side_effect = RuntimeError(account.access_token)
	assert monitor.start(account, manual=True)
	state = await wait_for_job(monitor, account)
	assert state['renewal_status'] == ('success' if success else 'error')
	assert account.access_token not in str(monitor.snapshot(enabled=True))
	submit.assert_awaited_once()
	assert read.await_count == 2


@pytest.mark.parametrize('change', ['disable', 'new-login', 'new-key', 'off', 'delete'])
async def test_authorization_is_rechecked_before_submit(setup, change):
	monitor, account, read, submit, _ = setup
	store = monitor.store
	store.set_renewal_enabled(account, True)
	read.return_value = status()
	checks = []

	async def waiting(*args, current, **kwargs):
		checks.append(current())
		if change == 'disable':
			store.update(account.id, enabled=False)
		elif change == 'new-login':
			store.update(account.id, api_user='99')
		elif change == 'new-key':
			store.update(account.id, access_token='new')
		elif change == 'off':
			store.set_renewal_enabled(account, False)
		else:
			store.delete(account.id)
		checks.append(current())
		raise browser.RenewalError('已取消')

	submit.side_effect = waiting
	await monitor.tick()
	state = await wait_for_job(monitor, account)
	assert checks == [True, False] and state['renewal_status'] not in ('running', 'success')
	read.assert_awaited_once()
	if change == 'new-login':
		assert monitor.snapshot(enabled=True)['items'][0]['status'] == 'pending'


async def test_cancellation_immediately_after_start_does_not_leave_running_job(setup):
	monitor, account, read, submit, _ = setup
	assert monitor.start(account, manual=True)
	await monitor.close()
	assert monitor.store.renewal_state(account.id)['renewal_status'] == 'skipped'
	submit.assert_not_awaited()
