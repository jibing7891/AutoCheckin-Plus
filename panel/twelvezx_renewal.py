"""Read-only 12ZX status checks and opt-in, verified renewals on the official site."""
from __future__ import annotations

import asyncio
import math
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx

from panel import newapi, twelvezx_browser
from panel.store import Account, AccountStore

ORIGIN = twelvezx_browser.ORIGIN
OFFICIAL_URL = f'{ORIGIN}/tokens'
SUMMARY_PATH = '/api/user/self/public-quota/summary'
TOKENS_PATH = '/api/token'
TICK_S = 6 * 60 * 60
REMIND_BEFORE_EXPIRY_S = 18 * 60 * 60
MAX_CONCURRENT_CHECKS = 4

TOKEN_STATUS_ENABLED = 1
TOKEN_STATUS_DISABLED = 2
TOKEN_STATUS_EXPIRED = 3
TOKEN_STATUS_EXHAUSTED = 4


matches_site = newapi.is_12zx_origin


def _number(value) -> Optional[float]:
	if not isinstance(value, (int, float)) or isinstance(value, bool):
		return None
	try:
		value = float(value)
	except OverflowError:
		return None
	return value if math.isfinite(value) else None


def _timestamp(value) -> Optional[int]:
	if type(value) is not int or not 0 <= value <= 10_000_000_000:
		return None
	return value


def _clean_name(value, token_id: int, account: Account, key) -> str:
	if not isinstance(value, str):
		return f'令牌 #{token_id}'
	name = value.strip()
	secrets = (account.access_token, account.session, account.password, account.chat_request_api_key, key)
	if (
		not name or len(name) > 100 or not name.isprintable()
		or name.startswith('sk-') or any(isinstance(secret, str) and secret and secret in name for secret in secrets)
	):
		return f'令牌 #{token_id}'
	return name


def _token_rows(data, account: Account, *, now: int, key_locked: bool) -> list[dict]:
	if not isinstance(data, list):
		raise ValueError('令牌列表格式异常')
	rows = []
	seen = set()
	owner = str(account.api_user) if account.api_user else None
	for item in data:
		if not isinstance(item, dict):
			raise ValueError('令牌列表格式异常')
		token_id = item.get('id')
		user_id = item.get('user_id')
		status = item.get('status')
		expiry_raw = item.get('expired_time')
		remain = _number(item.get('remain_quota'))
		if (
			not isinstance(token_id, int) or isinstance(token_id, bool) or token_id < 1
			or not isinstance(status, int) or isinstance(status, bool)
			or not isinstance(expiry_raw, int) or isinstance(expiry_raw, bool)
			or expiry_raw < -1 or expiry_raw > 10_000_000_000
			or token_id in seen or type(user_id) is not int or user_id <= 0
			or (owner is not None and str(user_id) != owner)
			or remain is None or (remain < 0 and not (remain == -1 and item.get('unlimited_quota') is True))
			or not isinstance(item.get('unlimited_quota'), bool)
		):
			raise ValueError('令牌列表格式异常')
		seen.add(token_id)
		owner = str(user_id)
		can_renew = (
			status in (TOKEN_STATUS_ENABLED, TOKEN_STATUS_EXPIRED)
			and (item['unlimited_quota'] or remain > 0)
			and not key_locked
		)
		reminder_due = can_renew and expiry_raw != -1 and expiry_raw <= now + REMIND_BEFORE_EXPIRY_S
		rows.append({
			'id': token_id,
			'name': _clean_name(item.get('name'), token_id, account, item.get('key')),
			'status': status,
			'expired_time': expiry_raw,
			'can_renew': can_renew,
			'reminder_due': reminder_due,
		})
	return rows


def _unavailable(account: Account, error: str, checked_at: Optional[str] = None) -> dict:
	return {
		'account_id': account.id,
		'account_name': account.name,
		'base_url': account.base_url,
		'status': 'error',
		'checked_at': checked_at,
		'error': error,
		'balance': None,
		'nearest_expiry_at': None,
		'expiring_quota_24h': None,
		'key_renew_locked': None,
		'quota_renew_locked': None,
		'tokens': [],
		'key_due_count': 0,
		'balance_due': False,
		'reminder_due': False,
	}


async def fetch_status(account: Account, now: Optional[float] = None) -> dict:
	"""Read the summary and token metadata, omitting all credentials and API keys."""
	if not matches_site(account.base_url):
		return _unavailable(account, '仅支持 12ZX 官方站点')
	if not (account.access_token or account.session):
		return _unavailable(account, '请先保存此账号的访问令牌或登录 Cookie')
	checked_at = datetime.now(timezone.utc).isoformat()
	now_seconds = int(now if now is not None else time.time())
	try:
		async with newapi._client(
			ORIGIN,
			access_token=account.access_token,
			session=account.session,
			api_user=account.api_user,
		) as client:
			summary_response = await client.get(SUMMARY_PATH, follow_redirects=False)
			if summary_response.status_code != 200:
				return _unavailable(account, '12ZX 登录凭据无效或无权读取续期状态', checked_at)
			summary_body = newapi._body(summary_response)
			if summary_body.get('success') is not True or not isinstance(summary_body.get('data'), dict):
				return _unavailable(account, '12ZX 续期状态响应格式异常', checked_at)
			token_response = await client.get(TOKENS_PATH, follow_redirects=False)
			if token_response.status_code != 200:
				return _unavailable(account, '12ZX 令牌列表无法读取', checked_at)
			token_body = newapi._body(token_response)
			if token_body.get('success') is not True:
				return _unavailable(account, '12ZX 令牌列表响应异常', checked_at)
	except (httpx.HTTPError, asyncio.TimeoutError):
		return _unavailable(account, '连接 12ZX 失败，请稍后重试', checked_at)
	except Exception as exc:
		return _unavailable(account, f'续期状态读取异常（{type(exc).__name__}）', checked_at)

	data = summary_body['data']
	key_locked = data.get('key_renew_locked')
	quota_locked = data.get('quota_renew_locked')
	balance = _number(data.get('balance'))
	nearest_expiry = _timestamp(data.get('nearest_expiry_at'))
	expiring_quota = _number(data.get('expiring_quota_24h'))
	if (
		not isinstance(key_locked, bool) or not isinstance(quota_locked, bool)
		or balance is None or balance < 0 or expiring_quota is None or expiring_quota < 0
		or nearest_expiry is None
	):
		return _unavailable(account, '12ZX 续期状态字段不完整', checked_at)
	try:
		tokens = _token_rows(token_body.get('data'), account, now=now_seconds, key_locked=key_locked)
	except ValueError as exc:
		return _unavailable(account, str(exc), checked_at)
	key_due_count = sum(token['reminder_due'] for token in tokens)
	balance_due = (
		not quota_locked and balance > 0 and nearest_expiry > now_seconds
		and nearest_expiry <= now_seconds + REMIND_BEFORE_EXPIRY_S
	)
	return {
		'account_id': account.id,
		'account_name': account.name,
		'base_url': account.base_url,
		'status': 'success',
		'checked_at': checked_at,
		'error': None,
		'balance': round(balance / newapi.DEFAULT_QUOTA_PER_UNIT, 6),
		'nearest_expiry_at': nearest_expiry or None,
		'expiring_quota_24h': round(expiring_quota / newapi.DEFAULT_QUOTA_PER_UNIT, 6),
		'key_renew_locked': key_locked,
		'quota_renew_locked': quota_locked,
		'tokens': tokens,
		'key_due_count': key_due_count,
		'balance_due': balance_due,
		'reminder_due': bool(key_due_count or balance_due),
	}


def _identity(account: Account) -> tuple:
	# Private cache key. Changed credentials must invalidate the old account
	# snapshot even before the next scheduled check.
	return (
		account.base_url, account.username, account.api_user, account.login_method,
		account.access_token, account.session,
	)


def _confirmed(before: dict, after: dict, token: Optional[dict], balance: bool) -> int:
	"""A successful click or receipt alone is not proof of a new expiry."""
	if after['status'] != 'success':
		return 0
	now = int(time.time())
	count = 0
	if token:
		updated = next((row for row in after['tokens'] if row['id'] == token['id']), None)
		if (updated and updated['status'] == TOKEN_STATUS_ENABLED
				and updated['expired_time'] > max(now, token['expired_time'])):
			count += 1
	if (balance and after['balance'] > 0
			and (after['nearest_expiry_at'] or 0) > max(now, before['nearest_expiry_at'])):
		count += 1
	return count


class RenewalMonitor:
	"""A refresh only reads metadata. Only reserved jobs may open a renewal dialog."""

	def __init__(self, store: AccountStore):
		self.store = store
		self._items: dict[int, tuple[tuple, dict]] = {}
		self._jobs: dict[int, asyncio.Task] = {}
		self._read_locks: dict[int, asyncio.Lock] = {}
		self._read_limit = asyncio.Semaphore(MAX_CONCURRENT_CHECKS)
		self._browser_limit = asyncio.Semaphore(2)

	def _accounts(self) -> list[Account]:
		return [account for account in self.store.list_enabled() if matches_site(account.base_url)]

	def _same_login(self, account: Account) -> bool:
		saved = self.store.get(account.id)
		return bool(
			saved and saved.enabled and _identity(saved) == _identity(account)
			and saved.access_token == account.access_token and saved.session == account.session
		)

	async def _read(self, account: Account, now: Optional[float] = None) -> dict:
		# Serialize reads for the same account so an older refresh can never
		# overwrite the post-submission confirmation.
		lock = self._read_locks.setdefault(account.id, asyncio.Lock())
		async with lock, self._read_limit:
			item = await fetch_status(account, now=now)
			if not self._same_login(account):
				return _unavailable(account, '账号已变更，请重新检查')
			self._items[account.id] = (_identity(account), item)
			return item

	async def check_once(self, now: Optional[float] = None) -> dict:
		results = await asyncio.gather(*(self._read(account, now) for account in self._accounts()))
		return {
			'checked': sum(item['status'] == 'success' for item in results),
			'due_count': sum(item['reminder_due'] for item in results),
			'failed': sum(item['status'] != 'success' for item in results),
		}

	def _cached(self, account: Account) -> Optional[dict]:
		cached = self._items.get(account.id)
		return cached[1] if cached and cached[0] == _identity(account) else None

	def snapshot(self, *, enabled: bool) -> dict:
		items = []
		for account in self._accounts():
			item = self._cached(account)
			if item is None:
				item = _unavailable(account, '等待首次状态检查')
				item['status'] = 'pending'
			items.append({**item, 'account_name': account.name, **self.store.renewal_state(account.id)})
		return {
			'items': items,
			'interval_hours': TICK_S // 3600 if enabled else None,
			'official_url': OFFICIAL_URL,
		}

	def start(self, account: Account, *, manual: bool, interactive: Optional[bool] = None) -> bool:
		job = self._jobs.get(account.id)
		if job and not job.done():
			return False
		stamp = self.store.reserve_renewal(account, datetime.now(timezone.utc), manual=manual, interval_s=TICK_S)
		if not stamp:
			return False
		task = asyncio.create_task(self._run(
			account, stamp, manual, interactive=manual if interactive is None else interactive,
		))
		self._jobs[account.id] = task

		def finished(done: asyncio.Task):
			if self._jobs.get(account.id) is done:
				self._jobs.pop(account.id)
			if done.cancelled():
				# A job may have been cancelled before its coroutine even started.
				self.store.finish_renewal(account, stamp, 'skipped', '任务已中断，请刷新核对有效期')
			elif done.exception():
				print(f'[12ZX] renewal job failed ({type(done.exception()).__name__})')

		task.add_done_callback(finished)
		return True

	async def cancel_if_inactive(self, account_id: int) -> None:
		task = self._jobs.get(account_id)
		if task and self.store.renewal_state(account_id)['renewal_status'] != 'running':
			task.cancel()
			await asyncio.gather(task, return_exceptions=True)

	async def close(self) -> None:
		tasks = list(self._jobs.values())
		for task in tasks:
			task.cancel()
		await asyncio.gather(*tasks, return_exceptions=True)

	async def _run(self, account: Account, stamp: str, manual: bool, *, interactive: bool) -> None:
		def current() -> bool:
			state = self.store.renewal_state(account.id)
			return (state['last_attempt_at'] == stamp and state['renewal_status'] == 'running'
					and (manual or state['auto_enabled']) and self._same_login(account))

		try:
			status, message = await asyncio.wait_for(self._attempt(account, interactive, current), timeout=480)
		except asyncio.TimeoutError:
			status, message = 'error', '续期任务超时，请刷新核对有效期'
		except twelvezx_browser.RenewalError as exc:
			status, message = 'error', str(exc)
		except Exception:
			status, message = 'error', '无法完成官网续期，请检查登录状态和浏览器'
		# The 24-hour validity period starts at the site, after browser startup
		# and any human verification. Anchor the next check after confirmation.
		next_at = None
		if status in ('success', 'partial'):
			next_at = datetime.now(timezone.utc) + timedelta(seconds=TICK_S)
		self.store.finish_renewal(account, stamp, status, message, next_at=next_at)

	async def _attempt(self, account: Account, interactive: bool, current) -> tuple[str, str]:
		if not current():
			return 'skipped', '账号或续期设置已变化'
		before = await self._read(account)
		if before['status'] != 'success':
			return 'error', before['error']
		if not before['reminder_due']:
			return 'skipped', '当前没有需要续期的可用令牌或公益余额'
		total = before['key_due_count'] + int(before['balance_due'])
		ids = [row['id'] for row in before['tokens'] if row['reminder_due']]
		confirmed = 0
		failure = '未能确认有效期已延长，请刷新核对'
		outcome = 'error'
		async with self._browser_limit:
			if not current():
				return 'skipped', '账号或续期设置已变化'
			async with twelvezx_browser.open_page(account, interactive=interactive) as page:
				# Combine balance renewal with the first token, or use the
				# dashboard when only the public balance is due.
				for index, token_id in enumerate(ids or [None]):
					token = next((row for row in before['tokens'] if row['id'] == token_id and row['reminder_due']), None)
					balance = index == 0 and before['balance_due']
					if not current() or (token_id is not None and token is None):
						break
					try:
						await twelvezx_browser.submit(
							page, account, token, balance, interactive=interactive,
							current=lambda: current() and (not balance or before['nearest_expiry_at'] > time.time()),
						)
					except twelvezx_browser.NeedsVerification as exc:
						outcome, failure = 'needs_verification', str(exc)
						break
					except twelvezx_browser.RenewalError as exc:
						failure = str(exc)
					except Exception as exc:
						# The official request may have succeeded even if the tab
						# closed or the response was lost. Re-read, never retry.
						print(f'[12ZX] renewal page or receipt unavailable ({type(exc).__name__})')
						failure = '官网页面或响应异常，请刷新核对有效期'
					if not current():
						break
					after = await self._read(account)
					count = _confirmed(before, after, token, balance)
					confirmed += count
					if count < int(token is not None) + int(balance):
						break
					before = after
		if confirmed == total:
			return 'success', f'已核实 {total} 项有效期延长'
		if confirmed:
			return 'partial', f'已核实 {confirmed}/{total} 项有效期延长。{failure}'
		return outcome, failure

	async def tick(self) -> None:
		"""Only check local deadlines on short ticks. No extra scheduled HTTP polling."""
		now = datetime.now(timezone.utc)
		accounts = self._accounts()
		active = {account.id for account in accounts}
		for account_id in self._items.keys() - active:
			self._items.pop(account_id)
			self._read_locks.pop(account_id, None)
		refresh = []
		for account in accounts:
			state = self.store.renewal_state(account.id)
			if state['renewal_status'] == 'running':
				continue
			due_at = state['next_run_at']
			if state['auto_enabled'] and (not due_at or datetime.fromisoformat(due_at) <= now):
				self.start(account, manual=False)
				continue
			item = self._cached(account)
			if not item or (not state['auto_enabled'] and (
				not item['checked_at'] or (now - datetime.fromisoformat(item['checked_at'])).total_seconds() >= TICK_S
			)):
				refresh.append(account)
		await asyncio.gather(*(self._read(account) for account in refresh))


async def loop(monitor: RenewalMonitor, interval_s: int = 30) -> None:
	while True:
		try:
			await monitor.tick()
		except Exception as exc:
			print(f'[12ZX] renewal scheduler failed ({type(exc).__name__})')
		await asyncio.sleep(interval_s)
