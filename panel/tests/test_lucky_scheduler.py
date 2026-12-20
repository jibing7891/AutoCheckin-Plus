from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

from panel import scheduler
from panel.store import AccountStore


def luna_account(**changes):
	values = {
		'id': 1,
		'name': '露娜',
		'base_url': 'https://freeapi.site',
		'access_token': 'token',
		'enabled': True,
		'lucky_auto_draw_enabled': True,
		'lucky_timezone': 'Asia/Shanghai',
	}
	values.update(changes)
	from panel.store import Account

	return Account(**values)


def test_automatic_draw_waits_for_the_configured_checkin_time():
	account = luna_account(checkin_after='09:30')

	assert not scheduler.lucky_cards_due(account, datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc))
	assert scheduler.lucky_cards_due(account, datetime(2026, 12, 4, 2, 0, tzinfo=timezone.utc))


def test_automatic_draw_runs_once_per_configured_timezone_day():
	account = luna_account(
		last_lucky_auto_run_at='2026-12-03T16:05:00+00:00',
		last_lucky_auto_success=True,
	)

	assert not scheduler.lucky_cards_due(account, datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc))
	assert scheduler.lucky_cards_due(account, datetime(2026, 12, 4, 16, 1, tzinfo=timezone.utc))


def test_failed_automatic_draw_observes_backoff():
	account = luna_account(
		last_lucky_auto_run_at='2026-12-04T01:00:00+00:00',
		last_lucky_auto_success=False,
		lucky_auto_failures=1,
	)

	assert not scheduler.lucky_cards_due(account, datetime(2026, 12, 4, 1, 14, tzinfo=timezone.utc))
	assert scheduler.lucky_cards_due(account, datetime(2026, 12, 4, 1, 15, tzinfo=timezone.utc))


def test_automatic_draw_only_runs_for_enabled_luna_access_token_accounts():
	assert not scheduler.lucky_cards_due(luna_account(lucky_auto_draw_enabled=False))
	assert not scheduler.lucky_cards_due(luna_account(enabled=False))
	assert not scheduler.lucky_cards_due(luna_account(access_token=None))
	assert not scheduler.lucky_cards_due(luna_account(base_url='https://other.site'))


async def test_scheduler_runs_lucky_draw_in_place_of_a_separate_checkin(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	store.create(
		name='露娜',
		base_url='https://freeapi.site',
		login_method='access_token',
		access_token='token',
	)
	service = SimpleNamespace(
		check_in_many=AsyncMock(return_value={}),
		lucky_cards=AsyncMock(return_value={
			'success': True,
			'draws': [{'card_name': '测试卡'}],
			'draws_available': 0,
			'error': None,
		}),
	)

	await scheduler.run_once(store, service)

	service.check_in_many.assert_not_awaited()
	service.lucky_cards.assert_awaited_once_with(1, timezone='UTC')
