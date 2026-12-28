"""Daily scheduler — while the panel is running it checks in by itself.

One successful check-in per account per window (ADR-0011), and nothing more: an
account that already collected is skipped until its next window opens. A failure is
retried, but with a widening gap — 15min, 30min, 1h, 2h — because a site that has
nothing to give at 09:00 rarely has something at 09:30, and every retry costs a
browser launch.
"""
import asyncio
import time
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from panel import chatflows, luna_lasso, luna_pot
from panel.service import CheckInService, _today_start, attempt_gate
from panel.store import Account, AccountStore, DEFAULT_CHAT_REQUEST_FIRST_RUN_AT

# ponytail: fixed poll interval, no cron expressions. A per-site window lives on the
# account (`checkin_after`, ADR-0011); this is only how often the loop looks.
TICK_S = 15 * 60
MAX_BACKOFF_S = 2 * 60 * 60
CHAT_REQUEST_TICK_S = 5


def backoff_s(failures: int) -> float:
	"""How long to leave a failing account alone: 15min, 30min, 1h, then 2h.

	An account that cannot check in today usually cannot check in for hours (a dead
	credential, a WAF, a site with nothing to give), and each retry costs a browser
	launch. Success resets the count, and a new window ignores the backoff entirely.
	"""
	return min(TICK_S * 2 ** max(0, failures - 1), MAX_BACKOFF_S)


def lucky_cards_due(account: Account, now: Optional[datetime] = None) -> bool:
	"""Run one automatic Luna draw workflow per configured timezone day."""
	if not (
		account.enabled
		and account.base_url
		and account.lucky_auto_draw_enabled
		and account.access_token
	):
		return False
	from panel import luna_cards
	if not luna_cards.matches_site(account.base_url):
		return False
	now = now or datetime.now(timezone.utc)
	local_now = now.astimezone(ZoneInfo(account.lucky_timezone or 'UTC'))
	if local_now.timestamp() < attempt_gate(account, local_now):
		return False
	if not account.last_lucky_auto_run_at:
		return True
	try:
		last_run = datetime.fromisoformat(account.last_lucky_auto_run_at)
		if last_run.tzinfo is None:
			last_run = last_run.replace(tzinfo=timezone.utc)
		run_day = last_run.astimezone(local_now.tzinfo).date()
	except (ValueError, TypeError):
		return True
	if run_day < local_now.date():
		return True
	if account.last_lucky_auto_success:
		return False
	return (now - last_run.astimezone(timezone.utc)).total_seconds() >= backoff_s(account.lucky_auto_failures)


def luna_lasso_due(account: Account, now: Optional[datetime] = None) -> bool:
	"""Run the opted-in Luna mini-game once per China calendar day."""
	if not (
		account.enabled
		and account.luna_lasso_enabled
		and account.base_url
		and (account.access_token or account.session)
		and luna_lasso.matches_site(account.base_url)
	):
		return False
	now = now or datetime.now(luna_lasso.LASSO_TZ)
	return account.luna_lasso_auto_day != now.astimezone(luna_lasso.LASSO_TZ).date().isoformat()


def chat_request_due(account: Account, now: Optional[datetime] = None) -> bool:
	"""Whether an enabled relay account has reached its saved send/retry time."""
	if not (
		account.enabled
		and account.chat_request_enabled
		and account.chat_request_api_key
		and account.chat_request_model
		and account.chat_request_prompt
		and chatflows.matches_site(account.base_url)
	):
		return False
	now = now or datetime.now(timezone.utc)
	if now.tzinfo is None:
		now = now.replace(tzinfo=timezone.utc)
	try:
		next_at = datetime.fromisoformat(account.chat_request_next_at or DEFAULT_CHAT_REQUEST_FIRST_RUN_AT)
	except (ValueError, TypeError):
		next_at = datetime.fromisoformat(DEFAULT_CHAT_REQUEST_FIRST_RUN_AT)
	if next_at.tzinfo is None:
		next_at = next_at.replace(tzinfo=ZoneInfo('Asia/Shanghai'))
	return next_at.astimezone(timezone.utc) <= now.astimezone(timezone.utc)


def due(account: Account, now: Optional[datetime] = None) -> bool:
	"""Enabled, past its start time today, and not yet succeeded today.

	Two different questions, deliberately kept apart (本机 修正):
	  * 「今天什么时候可以动手」= `attempt_gate()`：`checkin_after` 落到今天的那个时刻，
    不跨天回滚。设 09:10 就绝不在 09:10 之前动它 —— 上游的 `window_start` 会把凌晨
    算成「昨天的窗口」，导致面板每天凌晨抢跑，用户设置形同废纸（实测 relay18）。
	  * 「今天成功过没有」= 上次运行是否发生在今天 0 点之后。
	"""
	if not (account.enabled and account.base_url):
		return False
	if not (account.has_password or account.access_token or account.session):
		return False
	now = now or datetime.now().astimezone()
	# Interpret the account's HH:MM gate in the machine's local timezone even
	# when a caller supplies an aware UTC instant.
	local_now = now.astimezone()
	# 还没到今天的启动时刻：等。这一条就是用户设置生效的地方。
	if local_now.timestamp() < attempt_gate(account, local_now):
		return False
	if not account.last_run_at:
		return True
	try:
		ran_at = datetime.fromisoformat(account.last_run_at).timestamp()
	except ValueError:
		return True
	if account.last_skip_reason == 'window_closed':
		# This site exposes the same status route all day but enables claiming only during
		# its open period. Check again on the next scheduler tick instead of widening the
		# ordinary failure backoff and potentially sleeping through that period.
		return now.timestamp() - ran_at >= TICK_S
	if account.last_success or account.last_checkin_unavailable:
		return ran_at < _today_start(local_now)
	return time.time() - ran_at >= backoff_s(account.failures)


async def run_once(store: AccountStore, service: CheckInService) -> dict:
	accounts = store.list_enabled()
	now = datetime.now(luna_pot.POT_TZ)
	for account in accounts:
		if not luna_pot.matches_site(account.base_url):
			continue
		current, _ = store.luna_pot_rounds(account.id, now.date().isoformat())
		if current and current['result'] in ('won', 'lost', 'not_entered'):
			continue
		participation = current['participation'] if current else 'unknown'
		if not account.luna_pot_enabled and participation not in ('pending', 'joined'):
			continue
		if now.hour < 12 and participation == 'joined':
			continue
		try:
			await service.luna_pot(account.id, auto_enter=account.luna_pot_enabled and now.hour < 12)
		except Exception as exc:
			print(f'[SCHED] #{account.id} LUNA_POT FAIL: {type(exc).__name__}')
	for account in accounts:
		if not luna_lasso_due(account, now):
			continue
		try:
			result = await service.luna_lasso(account.id, auto_play=True)
			status = result.get('status') or {}
			last_auto = result.get('last_auto') or {}
			attempts = (last_auto.get('result') or {}).get('attempts', [])
			print(
				f'[SCHED] #{account.id} LUNA_LASSO attempts={len(attempts)} '
				f"remaining={status.get('remaining')} {result.get('error') or ''}".rstrip()
			)
		except Exception as exc:
			print(f'[SCHED] #{account.id} LUNA_LASSO FAIL: {type(exc).__name__}')
	lucky_due_ids = {a.id for a in accounts if lucky_cards_due(a)}
	account_ids = [a.id for a in accounts if due(a) and a.id not in lucky_due_ids]
	if not account_ids:
		results = {}
	else:
		results = await service.check_in_many(account_ids)
	for account_id, outcome in results.items():
		state = 'UNAVAILABLE' if outcome.checkin_unavailable else ('OK' if outcome.success else 'FAIL')
		print(
			f'[SCHED] #{account_id} {state} checked_in={outcome.checked_in} '
			f'quota={outcome.after_quota} {outcome.error or ""}'.rstrip()
		)
	for account in accounts:
		if not lucky_cards_due(account):
			continue
		try:
			result = await service.lucky_cards(
				account.id,
				timezone=account.lucky_timezone or 'UTC',
			)
			print(
				f'[SCHED] #{account.id} LUCKY_CARDS '
				f"success={result.get('success')} draws={len(result.get('draws', []))} "
				f"remaining={result.get('draws_available')} {result.get('error') or ''}".rstrip()
			)
		except Exception as exc:
			print(f'[SCHED] #{account.id} LUCKY_CARDS FAIL: {type(exc).__name__}: {exc}')
	return results


async def run_chat_requests_once(
	store: AccountStore,
	service: CheckInService,
	now: Optional[datetime] = None,
) -> dict[int, chatflows.ChatCompletionResult]:
	"""Send due relay prompts sequentially and persist a confirmed result or retry."""
	now = now or datetime.now(timezone.utc)
	results = {}
	for account in store.list_enabled():
		if not chat_request_due(account, now):
			continue
		reserved = store.reserve_chat_request(account.id, now)
		if reserved is None:
			continue
		try:
			result = await service.chat_request(reserved)
		except Exception as exc:
			result = chatflows.ChatCompletionResult(False, error=f'自动请求异常（{type(exc).__name__}）')
		store.record_chat_request_result(
			account.id,
			expected_attempt_at=reserved.chat_request_last_attempt_at,
			success=result.success,
			error=result.error,
			response_id=result.response_id,
			model=result.model,
			fallback_used=result.fallback_used,
		)
		results[account.id] = result
		state = 'OK' if result.success else 'FAIL'
		print(
			f'[SCHED] #{account.id} CHAT_REQUEST {state} '
			f'model={result.model or reserved.chat_request_model} fallback={result.fallback_used} '
			f'{result.error or ""}'.rstrip()
		)
	return results


async def loop(store: AccountStore, service: CheckInService, interval_s: int = TICK_S) -> None:
	while True:
		try:
			await run_once(store, service)
		except Exception as e:  # a scheduler that dies silently is worse than a noisy one
			print(f'[SCHED] tick failed: {type(e).__name__}: {e}')
		await asyncio.sleep(interval_s)


async def chat_request_loop(
	store: AccountStore,
	service: CheckInService,
	interval_s: int = CHAT_REQUEST_TICK_S,
) -> None:
	"""Poll independently from daily check-ins so midnight schedules run promptly."""
	while True:
		try:
			await run_chat_requests_once(store, service)
		except Exception as exc:
			print(f'[SCHED] chat-request tick failed: {type(exc).__name__}: {exc}')
		await asyncio.sleep(interval_s)
