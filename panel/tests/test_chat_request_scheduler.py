from datetime import datetime, timedelta, timezone
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

from panel import chatflows, scheduler
from panel.store import AccountStore, DEFAULT_CHAT_REQUEST_FIRST_RUN_AT


def chatflows_account(store, **settings):
	account = store.create(name='Chatflows', base_url='https://ai.chatflowsai.com')
	store.update_chat_request_settings(
		account.id,
		enabled=True,
		model='model-a',
		prompt='测试请求',
		api_key='gateway-key',
		**settings,
	)
	return store.get(account.id)


def test_new_account_keeps_the_requested_default_prompt_and_first_time(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	account = store.create(name='Chatflows', base_url='https://ai.chatflowsai.com')

	assert account.chat_request_prompt == '你能帮我写一篇计算机导论论文吗'
	assert account.chat_request_next_at == DEFAULT_CHAT_REQUEST_FIRST_RUN_AT
	assert not account.chat_request_enabled


def test_first_request_is_due_at_midnight_china_time(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	account = chatflows_account(store)
	before = datetime(2026, 12, 7, 15, 59, 59, tzinfo=timezone.utc)
	midnight = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)

	assert not scheduler.chat_request_due(account, before)
	assert scheduler.chat_request_due(account, midnight)
	assert not scheduler.chat_request_due(replace(account, enabled=False), midnight)


def test_reservation_prevents_two_overlapping_ticks_and_success_sets_three_day_interval(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	account = chatflows_account(store)
	first_send = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)

	assert store.reserve_chat_request(account.id, first_send - timedelta(seconds=1)) is None
	reserved = store.reserve_chat_request(account.id, first_send)
	assert reserved is not None and reserved.chat_request_status == 'pending'
	assert store.reserve_chat_request(account.id, first_send) is None

	completed = first_send + timedelta(seconds=12)
	store.record_chat_request_result(
		account.id,
		success=True,
		response_id='chatcmpl-123',
		now=completed,
	)
	updated = store.get(account.id)
	assert updated.chat_request_status == 'success'
	assert updated.chat_request_last_response_id == 'chatcmpl-123'
	assert updated.chat_request_last_success_at == completed.isoformat()
	assert updated.chat_request_next_at == '2026-12-11T00:00:00+08:00'


def test_success_after_a_missed_slot_uses_the_next_midnight_anchor(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	account = chatflows_account(store)
	late_success = datetime(2026, 12, 12, 1, 12, tzinfo=timezone.utc)

	store.record_chat_request_result(account.id, success=True, now=late_success)

	assert store.get(account.id).chat_request_next_at == '2026-12-14T00:00:00+08:00'


def test_startup_realigns_old_success_schedule_to_midnight(tmp_path):
	db_path = tmp_path / 'accounts.db'
	store = AccountStore(db_path)
	account = chatflows_account(store)
	completed = datetime(2026, 12, 8, 1, 12, tzinfo=timezone.utc)
	store.record_chat_request_result(account.id, success=True, now=completed)

	with store._conn() as connection:
		connection.execute(
			'UPDATE accounts SET chat_request_next_at = ? WHERE id = ?',
			((completed + timedelta(days=3)).isoformat(), account.id),
		)

	reopened = AccountStore(db_path)

	assert reopened.get(account.id).chat_request_next_at == '2026-12-11T00:00:00+08:00'


def test_failed_request_retries_with_backoff_and_does_not_fake_success(tmp_path):
	store = AccountStore(tmp_path / 'accounts.db')
	account = chatflows_account(store)
	first_send = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)
	store.reserve_chat_request(account.id, first_send)
	store.record_chat_request_result(account.id, success=False, error='401 Invalid API key', now=first_send)

	failed = store.get(account.id)
	assert failed.chat_request_status == 'failed'
	assert failed.chat_request_last_success_at is None
	assert failed.chat_request_last_error == '401 Invalid API key'
	assert failed.chat_request_next_at == (first_send + timedelta(minutes=15)).isoformat()


async def test_scheduler_records_only_the_completion_service_result(tmp_path, monkeypatch):
	store = AccountStore(tmp_path / 'accounts.db')
	account = chatflows_account(store)
	first_send = datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc)
	service = SimpleNamespace(chat_request=AsyncMock(return_value=chatflows.ChatCompletionResult(
		True, response_id='resp-verified', model='model-b', fallback_used=True,
	)))
	original_record = store.record_chat_request_result
	monkeypatch.setattr(
		store,
		'record_chat_request_result',
		lambda account_id, **values: original_record(account_id, now=first_send, **values),
	)

	results = await scheduler.run_chat_requests_once(store, service, first_send)

	service.chat_request.assert_awaited_once()
	assert results[account.id].success
	updated = store.get(account.id)
	assert updated.chat_request_status == 'success'
	assert updated.chat_request_last_model == 'model-b'
	assert updated.chat_request_last_fallback
