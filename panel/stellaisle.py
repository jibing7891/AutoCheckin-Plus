"""飓星 API daily calendar. Let /start handle its own login and check-in verification."""
from __future__ import annotations

import asyncio
import hashlib
import math
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from urllib.parse import urlsplit

from panel import newapi
from panel.store import Account
from panel.vendor.utils.browser import launch_login_context, load_browser_login_settings

ORIGIN = 'https://token.stellaisle.com'
START = ORIGIN + '/start'
CHECKIN_PATH = '/api/user/checkin'
SELF_PATH = '/api/user/self'
LOGIN_URL = ORIGIN + '/api/user/login'
LOGIN_HINT = '请单独点击「签到」，在飓星官网窗口确认条款、适用地区并完成登录验证。'
VERIFY_HINT = '飓星签到需要人机验证，请单独点击「签到」并在官网窗口完成验证。'
LOGIN_TIMEOUT_S = 300
RECOVERY_TIMEOUT_S = 45

# Each visible Base UI checkbox has a hidden input beside it. Match both statements
# before selecting either one. Unknown versions require the user's review.
_DECLARATIONS = (
	('我已阅读并同意 服务条款 和 使用政策 和 隐私政策.',
	 '我已确认并继续：我不是中国大陆地区用户，也不会代表中国大陆地区用户使用本服务。详见 支持的国家和地区.'),
	('I have read and agree to the Terms of Service and Usage Policy and Privacy Policy.',
	 'I have confirmed and will continue: I am not a mainland China user and will not use this service on behalf of one. See the Supported Countries and Regions.'),
)


class _SiteError(ValueError):
	"""A safe message for the account row, without browser call logs or form contents."""


def matches_site(base_url: str) -> bool:
	return isinstance(base_url, str) and bool(re.fullmatch(
		r'(?i:https://token\.stellaisle\.com(?::443)?)(?:/start)?/?', base_url,
	))


def site_info() -> newapi.SiteInfo:
	# The normal New API candidate scan would POST to several unrelated paths here.
	return newapi.SiteInfo(
		base_url=ORIGIN, backend='stellaisle', login_methods=('password',), turnstile=True,
		status_path=CHECKIN_PATH, checkin_path=CHECKIN_PATH,
	)


def profile_key(account: Account) -> str:
	# Display names can collapse to the same ASCII directory. Keep each login isolated,
	# even if an account is renamed or its saved email is subsequently replaced.
	identity = (account.username or '').strip().casefold().encode()
	return f'{account.id}-{hashlib.sha256(identity).hexdigest()[:16]}'


def _balance(user: dict, account: Account) -> float | None:
	expected = (account.username or '').strip().casefold()
	if not user.get('id') or not expected or expected not in {
		str(user.get(field) or '').strip().casefold() for field in ('username', 'email')
	}:
		raise _SiteError('飓星官网当前登录账号与面板不一致，请核对用户名或邮箱。')
	quota, gift = user.get('quota'), user.get('gift_quota', 0)
	if any(type(v) not in (int, float) or not math.isfinite(v) for v in (quota, gift)):
		return None
	# The site's wallet adds gift_quota before converting the combined quota to CNY.
	return round((quota + gift) / newapi.DEFAULT_QUOTA_PER_UNIT, 2)


def _can_claim(calendar: dict) -> bool:
	today = calendar.get('today')
	try:
		valid = date.fromisoformat(today).isoformat() == today and calendar.get('month') == today[:7]
	except (TypeError, ValueError):
		valid = False
	if not valid or type(calendar.get('checked_today')) is not bool:
		raise _SiteError('飓星未返回有效的当日签到记录。')
	if calendar['checked_today']:
		return False
	if calendar.get('enabled') is False:
		raise _SiteError('飓星已暂停每日签到。')
	requires_topup = calendar.get('recharge_required', False)
	if calendar.get('enabled') is not True or type(requires_topup) is not bool:
		raise _SiteError('飓星未确认签到条件，暂未提交。')
	if requires_topup and calendar.get('recharged') is not True:
		raise _SiteError('飓星要求本月充值后才可签到，未提交签到。')
	return True


def _award(receipt: dict) -> float | None:
	milestones = receipt.get('milestones', [])
	if not isinstance(milestones, list):
		return None
	cents = 0
	for item in [receipt, *milestones]:
		value = item.get('cents') if isinstance(item, dict) else None
		if type(value) is not int or value < 0:
			return None
		cents += value
	return cents / 100


def _on_page(page, path: str) -> bool:
	return page.url.split('?', 1)[0].split('#', 1)[0].rstrip('/') == ORIGIN + path


async def _fill_login(page, account: Account):
	# Bind the fields to this document before checking its origin. Never overwrite
	# a different username or a password the user has started entering.
	username = await page.wait_for_selector('form input[autocomplete="username"]', timeout=20_000)
	password = await page.wait_for_selector('form input[autocomplete="current-password"]', timeout=10_000)
	if not _on_page(page, '/sign-in'):
		raise _SiteError('飓星登录页面已变更，未填写密码。')
	expected = account.username.strip()
	current = await username.input_value()
	if not current and not await password.input_value():
		await username.fill(expected)
	if (current in ('', expected) and await username.input_value() == expected
			and not await password.input_value() and _on_page(page, '/sign-in')):
		await password.fill(account.password)
	return username, password


async def _login_controls(page):
	form = page.locator('form:has(input[autocomplete="username"]):has(input[autocomplete="current-password"])')
	# The SPA first renders a shorter label without the privacy policy while its
	# public settings load. Wait for the complete form before checking the wording.
	await form.locator('a[href="/privacy-policy"]').wait_for(state='visible', timeout=12_000)
	boxes = await form.locator('[role="checkbox"][data-slot="checkbox"]').element_handles()
	submit = await form.locator('button[type="submit"]').element_handles()
	if len(boxes) != 2 or len(submit) != 1:
		raise _SiteError('飓星登录表单已变化。' + LOGIN_HINT)
	texts = [' '.join((await box.evaluate('el => el.parentElement.innerText')).split()) for box in boxes]
	button = submit[0]
	if tuple(texts) not in _DECLARATIONS or (await button.inner_text()).strip().lower() not in ('登录', 'sign in'):
		raise _SiteError('飓星登录声明已变化，请在官网核对后再登录。')
	return boxes, button


async def _data(response) -> dict:
	if response is None or not response.ok:
		return {}
	try:
		body = await response.json()
	except Exception:
		return {}
	data = body.get('data') if isinstance(body, dict) and body.get('success') is True else None
	return data if isinstance(data, dict) else {}


class _CalendarPage:
	"""Observe only the official page's own wallet and current-month calendar replies."""

	def __init__(self, page, still_authorized: Callable[[], bool] | None = None):
		self.page = page
		self.still_authorized = still_authorized
		self.login_started = False
		self.login_response = None
		self.user = self.calendar = self.claim = None
		page.on('request', self._observe_request)
		page.on('response', self._observe)

	def _observe_request(self, request):
		if request.method == 'POST' and request.url == LOGIN_URL:
			self.login_started = True

	def _observe(self, response):
		url = urlsplit(response.url)
		if url.scheme != 'https' or url.netloc != 'token.stellaisle.com':
			return
		method = response.request.method
		if response.url == LOGIN_URL and method == 'POST':
			self.login_response = response
		elif url.path == SELF_PATH and method == 'GET':
			self.user = response
		elif url.path == CHECKIN_PATH and not url.query:
			if method == 'GET':
				self.calendar = response
			elif method == 'POST':
				self.claim = response

	async def _recover_login(self, account: Account, fields) -> None:
		"""Use the site's own form once, and only when the site enables sign-in."""
		username, password = fields

		async def ready():
			return (not self.login_started and _on_page(self.page, '/sign-in')
			        and await username.input_value() == account.username.strip()
			        and await password.input_value() == account.password
			        and (self.still_authorized is None or self.still_authorized()))

		if not account.auto_recover or not await ready():
			return
		boxes, button = await _login_controls(self.page)
		for box in boxes:
			if not await ready() or not await box.is_visible():
				return
			if not await box.is_checked():
				await box.check(timeout=3500)

		# The official page owns verification. Do not touch the challenge, force
		# a disabled button, or click again after either a manual or automatic POST.
		while not self.login_started and _on_page(self.page, '/sign-in') and not self.page.is_closed():
			if await button.is_visible() and await button.is_enabled():
				for box in boxes:
					if not await box.is_checked():
						return
				if await ready():
					await button.click(timeout=4000)
				return
			await asyncio.sleep(0.25)

	async def _start_login(self, account: Account, interactive: bool, deadline: float) -> None:
		try:
			async with asyncio.timeout(25):
				fields = await _fill_login(self.page, account)
			if account.auto_recover and not self.login_started:
				async with asyncio.timeout_at(deadline):
					await self._recover_login(account, fields)
		except Exception as exc:
			# Leave manual completion available. Browser exceptions may contain input values.
			if not interactive and _on_page(self.page, '/sign-in') and not self.login_started:
				if isinstance(exc, _SiteError):
					raise
				raise _SiteError('飓星自动登录未完成。' + LOGIN_HINT) from exc
			print(f'[Stellaisle] 自动登录未完成（{type(exc).__name__}），等待官网登录')

	async def open(self, account: Account, *, interactive: bool, balance_only: bool) -> float | None:
		# A read-back after an ambiguous submission must wait for *new* responses.
		self.user = self.calendar = None
		await self.page.goto(START, wait_until='domcontentloaded', timeout=40_000)
		loop = asyncio.get_running_loop()
		deadline = loop.time() + 40
		signing_in = False
		while loop.time() < deadline and not self.page.is_closed():
			if _on_page(self.page, '/sign-in') or _on_page(self.page, '/otp'):
				otp = _on_page(self.page, '/otp')
				if not interactive and (otp or not account.auto_recover or (not signing_in and self.login_started)):
					raise _SiteError(LOGIN_HINT)
				if not signing_in:
					signing_in = True
					deadline = loop.time() + (LOGIN_TIMEOUT_S if interactive else RECOVERY_TIMEOUT_S)
					self.user = self.calendar = None
					if not otp:
						await self._start_login(account, interactive, deadline)
				if not interactive and self.login_response is not None:
					data = await _data(self.login_response)
					if not data or data.get('require_2fa'):
						raise _SiteError('飓星未完成密码登录，请核对密码或二次验证。' + LOGIN_HINT)
					self.login_response = None
			elif _on_page(self.page, '/dashboard') and signing_in:
				# A login with a second factor may lose the original redirect.
				await self.page.goto(START, wait_until='domcontentloaded')
			elif _on_page(self.page, '/start') and self.user and (balance_only or self.calendar):
				if self.user.status != 401:
					user = await _data(self.user)
					if not user:
						raise _SiteError('飓星未能确认当前登录账号。' + LOGIN_HINT)
					return _balance(user, account)
			await asyncio.sleep(0.2)
		if signing_in and self.page.is_closed():
			raise _SiteError('飓星登录窗口已关闭，未确认登录。请单独点击「签到」重试。')
		if signing_in and not interactive:
			raise _SiteError('飓星自动恢复登录超时。' + LOGIN_HINT)
		if signing_in:
			raise _SiteError('等待飓星登录超时，请单独点击「签到」，在 5 分钟内补全账号和密码并登录。')
		if self.user and self.user.status == 401:
			raise _SiteError(LOGIN_HINT)
		raise _SiteError('未能加载飓星开始页，请检查官网连接及服务适用地区。')

	async def submit(self, account: Account, *, interactive: bool) -> dict:
		# This is the only submit action. The SPA enables it after the checkin widget
		# is ready. Never accept a generic dialog, a recharge button or a calendar arrow.
		button = self.page.locator('section#checkin header').get_by_role(
			'button', name=re.compile(r'^(签到|Check in)$', re.I),
		)
		loop = asyncio.get_running_loop()
		deadline = loop.time() + (120 if interactive else 25)
		while not self.claim and not self.page.is_closed():
			if not _on_page(self.page, '/start') or loop.time() >= deadline:
				raise _SiteError(VERIFY_HINT)
			if await button.is_visible() and await button.is_enabled(timeout=2000):
				# Login or calendar state may change while the window awaits verification.
				_balance(await _data(self.user), account)
				if self.claim or not _can_claim(await _data(self.calendar)):
					break
				if not _on_page(self.page, '/start'):
					raise _SiteError(LOGIN_HINT)
				try:
					await button.click(timeout=5000)
				except Exception:
					# A timeout can also occur after dispatch. Only read back from here.
					pass
				break
			await asyncio.sleep(0.25)
		deadline = loop.time() + 20
		while not self.claim and not self.page.is_closed() and loop.time() < deadline:
			await asyncio.sleep(0.2)
		return await _data(self.claim)

	async def check_in(self, account: Account, before: float | None, *, interactive: bool) -> newapi.Outcome:
		outcome = newapi.Outcome(False, before_quota=before, after_quota=before)
		initial = await _data(self.calendar)
		try:
			if not _can_claim(initial):
				return replace(outcome, success=True, checked_in=False)
			old_user, old_calendar = self.user, self.calendar
			receipt = await self.submit(account, interactive=interactive)
		except _SiteError as exc:
			return replace(outcome, error=str(exc))

		def confirmed(calendar):
			return (isinstance(calendar, dict) and calendar.get('checked_today') is True
			        and calendar.get('today') == initial['today'] and calendar.get('month') == initial['month'])

		credited = confirmed(receipt.get('month'))
		# The site refreshes both queries on success. After an ambiguous POST reload
		# the page once if it hasn't refreshed the calendar itself. Never click twice.
		try:
			for _ in range(20):
				if credited and self.user is not old_user:
					break
				if not credited and self.calendar is not old_calendar:
					break
				await asyncio.sleep(0.2)
			if not credited and self.calendar is old_calendar and _on_page(self.page, '/start'):
				# A check-in read-back is never a new login attempt.
				outcome.after_quota = await self.open(replace(account, auto_recover=False), interactive=False, balance_only=False)
			elif self.user is not old_user:
				user = await _data(self.user)
				if user:
					outcome.after_quota = _balance(user, account)
		except _SiteError as exc:
			return replace(outcome, error=str(exc))
		except Exception:
			if not credited:
				return replace(outcome, error='飓星签到提交后未能重新读取日历，请稍后确认。')
		if credited:
			return replace(outcome, success=True, checked_in=True, awarded=_award(receipt))
		if self.calendar is not old_calendar and confirmed(await _data(self.calendar)):
			return replace(outcome, success=True, checked_in=False)
		if self.claim and self.claim.status == 401:
			return replace(outcome, error=LOGIN_HINT)
		if self.claim and self.claim.status == 403:
			return replace(outcome, error=VERIFY_HINT)
		return replace(outcome, error='飓星尚未确认今天的签到记录，请在官网查看签到状态。')


async def _run(
	account: Account, *, interactive: bool, balance_only: bool, still_authorized: Callable[[], bool] | None,
) -> newapi.Outcome:
	if not matches_site(account.base_url) or account.login_method != 'password' or not account.has_password:
		return newapi.Outcome(False, error='请使用飓星官网地址，填写用户名或邮箱和密码。')
	settings = replace(load_browser_login_settings(profile_key(account), 'stellaisle'), headless=not interactive)
	if interactive or account.auto_recover:
		# Use Playwright's native fill. The simulated mouse can miss a moving input
		# while the login page is still laying out the form.
		settings = replace(settings, humanize=False)
	if not interactive and not account.auto_recover and not settings.profile_dir.is_dir():
		return newapi.Outcome(False, error=LOGIN_HINT)
	context = None
	try:
		async with asyncio.timeout(540 if interactive else 145):
			context = await launch_login_context(settings, use_proxy=True)
			page = context.pages[0] if context.pages else await context.new_page()
			view = _CalendarPage(page, still_authorized)
			before = await view.open(account, interactive=interactive, balance_only=balance_only)
			if balance_only:
				if before is None:
					raise _SiteError('飓星未返回可用的账户余额。')
				return newapi.Outcome(True, after_quota=before)
			return await view.check_in(account, before, interactive=interactive)
	except _SiteError as exc:
		return newapi.Outcome(False, error=str(exc))
	except Exception as exc:
		return newapi.Outcome(False, error=f'飓星官网操作未完成（{type(exc).__name__}）。' + LOGIN_HINT)
	finally:
		if context is not None:
			await context.close()


async def check_in(
	account: Account, *, interactive: bool = False, still_authorized: Callable[[], bool] | None = None,
) -> newapi.Outcome:
	return await _run(account, interactive=interactive, balance_only=False, still_authorized=still_authorized)


async def read_balance(account: Account, *, still_authorized: Callable[[], bool] | None = None) -> newapi.Outcome:
	return await _run(account, interactive=False, balance_only=True, still_authorized=still_authorized)
