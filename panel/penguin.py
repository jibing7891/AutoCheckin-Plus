"""Penguin Go password login through its Auth Center and daily check-in API."""
from __future__ import annotations

import asyncio
import math
import re
from dataclasses import replace
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from typing import TYPE_CHECKING

from panel import newapi
from panel.browser_login import profile_name
from panel.penguin_slider import solve_slider
from panel.store import Account
from panel.vendor.utils.browser import (
	launch_login_context,
	load_browser_login_settings,
	prepare_browser_page,
	wait_for_waf_ready,
)
from panel.vendor.utils.popups import dismiss_popups

if TYPE_CHECKING:
	from panel.service import CredentialCheck

HOST = 'go.penguin.ooo'
AUTH_CENTER_HOST = 'qying.site'
SESSION_PATH = '/api/session'
SHELL_PATH = '/api/me/shell'
CHECKIN_PATH = '/api/me/daily-checkin'
SESSION_TIMEOUT_S = 180
MANUAL_LOGIN_TIMEOUT_S = 300

_LOGIN_LINK = re.compile(r'^(?:Sign in to Penguin Go|登录 Penguin Go)$', re.I)
_PASSWORD_SWITCH = re.compile(r'^(?:Use password|使用密码登录)$', re.I)
_PASSWORD_SUBMIT = re.compile(r'^(?:Sign in|登录)$', re.I)
_AUTHORIZE_BUTTON = re.compile(r'^(?:Authorize(?: Penguin Go)?|Allow(?: access)?|授权(?: Penguin Go)?|允许|同意)$', re.I)
_USERNAME_INPUT_SELECTORS = ('input[type="text"]', 'input[type="email"]', 'input[type="tel"]')

_READ_SESSION = """async () => {
	try {
		const response = await fetch('/api/session', {cache: 'no-store', credentials: 'include'});
		const body = await response.json();
		return {status: response.status, body};
	} catch {
		return {status: 0, body: null};
	}
}"""

_READ_BALANCE = """async () => {
	try {
		const response = await fetch('/api/me/balance', {
			cache: 'no-store', credentials: 'include', signal: AbortSignal.timeout(25000),
		});
		let body = null;
		try { body = await response.json(); } catch {}
		return {status: response.status, body};
	} catch {
		return {status: 0, body: null};
	}
}"""

_AUTH_PAGE_STATE = """() => {
	const visible = (element) => {
		if (!element || !element.isConnected) return false;
		const style = window.getComputedStyle(element);
		const rect = element.getBoundingClientRect();
		return style.display !== 'none' && style.visibility !== 'hidden' && rect.width > 0 && rect.height > 0;
	};
	const text = (document.body?.innerText || '').toLowerCase();
	const buttons = [...document.querySelectorAll('button')].filter(visible);
	return {
		host: location.hostname,
		path: location.pathname,
		passwordVisible: [...document.querySelectorAll('input[type="password"]')].some(visible),
		codeVisible: [...document.querySelectorAll('input')].some(element =>
			visible(element) && /code|验证码/i.test((element.placeholder || '') + ' ' + (element.name || ''))
		),
		loginRejected: (
			/密码错误|用户名或密码|账号或密码|登录失败|incorrect password|invalid credentials/i.test(text)
			|| /密码错误|用户名或密码|账号或密码|incorrect password|invalid credentials/i.test(
				new URLSearchParams(location.search).get('error') || '',
			)
		),
		emailVerification: /邮箱验证|验证邮箱|email verification/i.test(text),
		sliderChallenge: /拖动滑块完成拼图|请完成安全验证|安全验证|slide.*puzzle|complete.*verification/i.test(text),
		signInButtonVisible: buttons.some(button =>
			/^(?:sign in|登录)$/i.test((button.innerText || '').trim().replace(/\\s+/g, ' ')),
		),
		authorizeButtonVisible: buttons.some(button =>
			/^(?:authorize(?: penguin go)?|allow(?: access)?|授权(?: penguin go)?|允许|同意)$/i.test(
				(button.innerText || '').trim().replace(/\\s+/g, ' '),
			)
		),
	};
}"""

_CLAIM_CHECKIN = """async (csrfToken) => {
	try {
		const response = await fetch('/api/me/daily-checkin', {
			method: 'POST',
			credentials: 'include',
			headers: {'Content-Type': 'application/json', 'x-csrf-token': csrfToken},
			body: '{}',
			signal: AbortSignal.timeout(25000),
		});
		let body = null;
		try { body = await response.json(); } catch {}
		return {status: response.status, body};
	} catch {
		return {status: 0, body: null};
	}
}"""


def matches_site(base_url: str) -> bool:
	try:
		url = urlsplit(base_url)
		return (
			url.scheme == 'https'
			and (url.hostname or '').lower().rstrip('.') == HOST
			and url.port in (None, 443)
			and url.path in ('', '/')
			and not url.query
			and not url.fragment
		)
	except ValueError:
		return False


def site_info(base_url: str) -> newapi.SiteInfo:
	return newapi.SiteInfo(
		base_url=base_url.rstrip('/'),
		backend='penguin',
		login_methods=('password',),
		quota_per_unit=1.0,
		checkin_enabled=True,
		status_path=SHELL_PATH,
		checkin_path=CHECKIN_PATH,
	)


async def _read_session(page) -> tuple[Optional[dict], Optional[str]]:
	result = await page.evaluate(_READ_SESSION)
	if not isinstance(result, dict) or result.get('status') != 200:
		return None, None
	body = result.get('body')
	if not isinstance(body, dict):
		return None, None
	user = body.get('user')
	if not isinstance(user, dict) or not user.get('id'):
		return None, None
	csrf_token = body.get('csrfToken')
	return user, csrf_token if isinstance(csrf_token, str) and csrf_token else None


def _parse_balance_snapshot(
	result, *, expected_user_id: Optional[str] = None,
) -> tuple[Optional[float], Optional[str], Optional[str]]:
	if not isinstance(result, dict):
		return None, None, 'Penguin Go 余额快照响应格式不受支持。'
	status = result.get('status')
	body = result.get('body')
	if status != 200:
		detail = body.get('error') if isinstance(body, dict) else None
		if isinstance(detail, str) and detail:
			return None, None, f'Penguin Go 余额查询失败：{detail}'
		if status == 401:
			return None, None, 'Penguin Go 登录会话已失效，请重新登录后刷新余额。'
		return None, None, f'Penguin Go 余额查询失败（HTTP {status or "网络错误"}）。'
	if not isinstance(body, dict) or body.get('userId') is None:
		return None, None, 'Penguin Go 余额快照中没有用户 ID。'
	user_id = str(body['userId'])
	if expected_user_id is not None and user_id != str(expected_user_id):
		return None, user_id, 'Penguin Go 余额快照与当前登录账号不匹配。'
	raw_balance = body.get('googleCreditUnits', 0)
	if raw_balance is None:
		# The official dashboard treats a missing Gemini allocation as zero.
		raw_balance = 0
	if isinstance(raw_balance, bool) or not isinstance(raw_balance, (int, float, str)):
		return None, user_id, 'Penguin Go 返回的 Gemini 额度格式不受支持。'
	try:
		units = Decimal(str(raw_balance))
	except (InvalidOperation, TypeError, ValueError):
		return None, user_id, 'Penguin Go 返回的 Gemini 额度不是有效数字。'
	if not units.is_finite():
		return None, user_id, 'Penguin Go 返回的 Gemini 额度不是有效数字。'
	try:
		balance = float(units / Decimal(1_000_000_000_000))
	except (OverflowError, ValueError):
		return None, user_id, 'Penguin Go 返回的 Gemini 额度超出可显示范围。'
	if not math.isfinite(balance):
		return None, user_id, 'Penguin Go 返回的 Gemini 额度超出可显示范围。'
	return balance, user_id, None


async def _first_visible_input(page, selectors: tuple[str, ...], timeout_ms: int = 15_000):
	loop = asyncio.get_running_loop()
	deadline = loop.time() + timeout_ms / 1000
	while True:
		for selector in selectors:
			locators = page.locator(selector)
			for index in range(await locators.count()):
				candidate = locators.nth(index)
				try:
					if await candidate.is_visible():
						return candidate
				except Exception:
					continue
		if loop.time() >= deadline:
			return None
		await asyncio.sleep(0.2)


async def _wait_for_auth_center_slider(
	page, progress: dict[str, str], *, allow_manual_captcha: bool,
) -> dict:
	state = await page.evaluate(_AUTH_PAGE_STATE)
	if not isinstance(state, dict) or state.get('host') != AUTH_CENTER_HOST or not state.get('sliderChallenge'):
		return state if isinstance(state, dict) else {}
	progress['phase'] = '自动识别并完成 Auth Center 滑块验证'
	solved = await solve_slider(page)
	if not solved and not allow_manual_captcha:
		raise RuntimeError('Auth Center 滑块自动验证未通过，请点击账号的“浏览器登录”继续验证。')

	progress['phase'] = '等待 Auth Center 滑块验证后的页面' if solved else '等待在浏览器窗口完成 Auth Center 滑块验证'
	deadline = asyncio.get_running_loop().time() + (MANUAL_LOGIN_TIMEOUT_S if allow_manual_captcha else 30)
	while asyncio.get_running_loop().time() < deadline:
		await asyncio.sleep(0.5)
		try:
			state = await page.evaluate(_AUTH_PAGE_STATE)
		except Exception as exc:
			is_closed = getattr(page, 'is_closed', None)
			if callable(is_closed) and is_closed():
				raise RuntimeError('Auth Center 浏览器窗口已关闭，验证流程中断。') from exc
			# The slider may reload or navigate the auth page after accepting the puzzle.
			# Playwright briefly loses its execution context during that transition.
			continue
		if not isinstance(state, dict):
			continue
		if state.get('host') != AUTH_CENTER_HOST or not state.get('sliderChallenge'):
			return state
	raise TimeoutError('等待 Auth Center 滑块验证超时。')


async def _wait_for_oauth_callback(
	page, progress: dict[str, str], *, allow_manual_captcha: bool,
) -> None:
	timeout_s = MANUAL_LOGIN_TIMEOUT_S if allow_manual_captcha else SESSION_TIMEOUT_S
	deadline = asyncio.get_running_loop().time() + timeout_s
	authorize_clicked = False
	slider_seen = False
	login_resubmitted = False
	while asyncio.get_running_loop().time() < deadline:
		try:
			state = await page.evaluate(_AUTH_PAGE_STATE)
		except Exception as exc:
			is_closed = getattr(page, 'is_closed', None)
			if callable(is_closed) and is_closed():
				raise RuntimeError('Penguin Go 登录窗口已关闭，OAuth 流程中断。') from exc
			await asyncio.sleep(0.5)
			continue
		if not isinstance(state, dict):
			await asyncio.sleep(0.5)
			continue
		if state.get('host') == HOST and not str(state.get('path', '')).startswith('/api/auth/'):
			return
		if state.get('host') == AUTH_CENTER_HOST:
			if state.get('loginRejected'):
				raise RuntimeError('Auth Center 拒绝了账号密码，请核对后重试。')
			if state.get('emailVerification'):
				raise RuntimeError('Auth Center 要求先完成邮箱验证。')
			if state.get('sliderChallenge'):
				slider_seen = True
				await _wait_for_auth_center_slider(page, progress, allow_manual_captcha=allow_manual_captcha)
				await asyncio.sleep(0.5)
				continue
			if state.get('codeVisible') and not state.get('passwordVisible'):
				raise RuntimeError('Auth Center 返回了验证码登录页，请确认该账号可以使用密码登录。')
			if (
				allow_manual_captcha
				and slider_seen
				and not login_resubmitted
				and state.get('path') == '/login'
				and state.get('passwordVisible')
				and state.get('signInButtonVisible')
			):
				progress['phase'] = '滑块验证完成后重新提交密码登录'
				await page.get_by_role('button', name=_PASSWORD_SUBMIT).first.click(timeout=15_000)
				login_resubmitted = True
			if state.get('path') == '/oauth/authorize' and state.get('authorizeButtonVisible'):
				if authorize_clicked:
					raise RuntimeError('Penguin Go 授权页仍未返回，请稍后重试。')
				progress['phase'] = '确认 Auth Center 的 Penguin Go 授权'
				button = page.get_by_role('button', name=_AUTHORIZE_BUTTON).first
				await button.click(timeout=15_000)
				authorize_clicked = True
		await asyncio.sleep(0.5)
	raise TimeoutError('等待 Penguin Go OAuth 回跳超时。')


async def _open_login_page(
	page, base_url: str, account: Account, progress: dict[str, str], *, allow_manual_captcha: bool,
) -> None:
	root = base_url.rstrip('/')
	progress['phase'] = '打开 Penguin Go 登录页'
	await page.goto(f'{root}/login', wait_until='domcontentloaded')
	progress['phase'] = '等待 Penguin Go 登录页就绪'
	await wait_for_waf_ready(page)
	await dismiss_popups(page)

	progress['phase'] = '查找 Penguin Go 的登录入口'
	link = page.get_by_role('link', name=_LOGIN_LINK).first
	await link.click(timeout=15_000)
	progress['phase'] = '等待 Auth Center 跳转'
	await page.wait_for_url(re.compile(r'^https://qying\.site/login(?:\?|$)'), timeout=30_000)
	progress['phase'] = '等待 Auth Center 页面就绪'
	await wait_for_waf_ready(page)
	state = await _wait_for_auth_center_slider(page, progress, allow_manual_captcha=allow_manual_captcha)
	if state.get('host') != AUTH_CENTER_HOST or state.get('path') != '/login':
		progress['phase'] = '等待滑块验证后的 OAuth 授权或回跳'
		await _wait_for_oauth_callback(page, progress, allow_manual_captcha=allow_manual_captcha)
		return
	await dismiss_popups(page)
	state = await _wait_for_auth_center_slider(page, progress, allow_manual_captcha=allow_manual_captcha)
	if state.get('host') != AUTH_CENTER_HOST or state.get('path') != '/login':
		progress['phase'] = '等待滑块验证后的 OAuth 授权或回跳'
		await _wait_for_oauth_callback(page, progress, allow_manual_captcha=allow_manual_captcha)
		return

	progress['phase'] = '查找 Auth Center 密码登录方式'
	password_input = page.locator('input[type="password"]').first
	if await password_input.count() == 0 or not await password_input.is_visible():
		switch = page.get_by_role('button', name=_PASSWORD_SWITCH).first
		await switch.click(timeout=15_000)
		state = await _wait_for_auth_center_slider(page, progress, allow_manual_captcha=allow_manual_captcha)
		if state.get('host') != AUTH_CENTER_HOST or state.get('path') != '/login':
			progress['phase'] = '等待密码登录方式切换后的 OAuth 授权或回跳'
			await _wait_for_oauth_callback(page, progress, allow_manual_captcha=allow_manual_captcha)
			return
		progress['phase'] = '等待 Auth Center 密码表单'
		await password_input.wait_for(state='visible', timeout=15_000)

	progress['phase'] = '查找可见的用户名输入框'
	username_input = await _first_visible_input(page, _USERNAME_INPUT_SELECTORS)
	if username_input is None:
		raise RuntimeError('Auth Center 密码登录表单中没有可见的用户名输入框。')
	progress['phase'] = '填写 Auth Center 登录信息'
	await username_input.fill(account.username or '')
	await password_input.fill(account.password or '')
	progress['phase'] = '提交 Auth Center 密码登录'
	await page.get_by_role('button', name=_PASSWORD_SUBMIT).first.click(timeout=15_000)
	progress['phase'] = '等待 Penguin Go OAuth 回跳'
	await _wait_for_oauth_callback(page, progress, allow_manual_captcha=allow_manual_captcha)
	progress['phase'] = '返回 Penguin Go 首页'
	await page.goto(f'{root}/', wait_until='domcontentloaded')
	progress['phase'] = '等待 Penguin Go 首页就绪'
	await wait_for_waf_ready(page)


async def _run(
	account: Account, *, claim: bool, balance_only: bool = False,
	headless: bool = True, allow_manual_captcha: bool = False,
) -> newapi.Outcome | CredentialCheck:
	from panel.service import CredentialCheck

	if not matches_site(account.base_url):
		reason = '企鹅站需要使用 https://go.penguin.ooo 根地址。'
		return CredentialCheck(False, reason=reason) if not claim else newapi.Outcome(False, error=reason)
	if not account.username or not account.password:
		reason = '请填写 Auth Center 的用户名/邮箱和密码。'
		return CredentialCheck(False, reason=reason) if not claim else newapi.Outcome(False, error=reason)

	profile = profile_name(account.name)
	settings = replace(load_browser_login_settings(profile, 'password'), headless=headless)
	context = None
	progress = {'phase': '启动浏览器'}
	timeout_s = MANUAL_LOGIN_TIMEOUT_S if allow_manual_captcha else SESSION_TIMEOUT_S
	try:
		async with asyncio.timeout(timeout_s):
			context = await launch_login_context(settings)
			page = context.pages[0] if context.pages else await context.new_page()
			await prepare_browser_page(page)
			base_url = account.base_url.rstrip('/')
			progress['phase'] = '打开 Penguin Go 首页'
			await page.goto(base_url + '/', wait_until='domcontentloaded')
			progress['phase'] = '等待 Penguin Go 首页就绪'
			await wait_for_waf_ready(page)
			progress['phase'] = '读取 Penguin Go 登录状态'
			user, csrf_token = await _read_session(page)
			if user is None:
				await _open_login_page(page, base_url, account, progress, allow_manual_captcha=allow_manual_captcha)
				progress['phase'] = '读取 Auth Center 返回后的登录状态'
				user, csrf_token = await _read_session(page)
			if user is None:
				reason = 'Auth Center 登录未完成，请确认账号密码正确，或检查是否需要邮箱验证码。'
				return CredentialCheck(False, kind='password', reason=reason) if not claim else newapi.Outcome(False, error=reason)
			if balance_only:
				progress['phase'] = '读取 Penguin Go Gemini 专用额度'
				balance_result = await page.evaluate(_READ_BALANCE)
				balance, _snapshot_user_id, error = _parse_balance_snapshot(
					balance_result, expected_user_id=str(user['id']),
				)
				if balance is None:
					return newapi.Outcome(False, error=error or 'Penguin Go 未返回 Gemini 专用额度。')
				return newapi.Outcome(
					success=True,
					after_quota=balance,
					api_user=str(user['id']),
					username=user.get('username'),
				)
			if not claim:
				return CredentialCheck(True, kind='password', username=user.get('username'), api_user=str(user['id']))
			if csrf_token is None:
				return newapi.Outcome(False, error='Penguin Go 登录成功，但会话缺少 CSRF Token，请稍后重试。')
			progress['phase'] = '提交 Penguin Go 每日签到'
			response = await page.evaluate(_CLAIM_CHECKIN, csrf_token)
			if not isinstance(response, dict) or response.get('status') != 200:
				body = response.get('body') if isinstance(response, dict) else None
				message = body.get('error') if isinstance(body, dict) else None
				message = message if isinstance(message, str) and message else '站点没有确认签到结果。'
				return newapi.Outcome(False, error=f'Penguin Go 签到失败：{message}')
			body = response.get('body')
			if not isinstance(body, dict):
				return newapi.Outcome(False, error='Penguin Go 签到响应格式不受支持。')
			outcome = newapi.Outcome(
				success=True,
				checked_in=body.get('alreadyClaimed') is not True,
				api_user=str(user.get('id')),
				username=user.get('username'),
			)
			try:
				balance_result = await page.evaluate(_READ_BALANCE)
				balance, _snapshot_user_id, _error = _parse_balance_snapshot(
					balance_result, expected_user_id=str(user['id']),
				)
				if balance is not None:
					outcome.after_quota = balance
			except Exception:
				pass  # A balance read must never turn a confirmed check-in into a failure.
			return outcome
	except TimeoutError:
		reason = f'Penguin Go 自动登录或签到超时，卡在“{progress["phase"]}”。请检查站点连接及 Auth Center 登录状态。'
		return CredentialCheck(False, reason=reason) if not claim else newapi.Outcome(False, error=reason)
	except Exception as exc:
		reason = (
			f'Penguin Go 自动登录未完成：{exc}'
			if isinstance(exc, RuntimeError)
			else f'Penguin Go 浏览器登录失败（{type(exc).__name__}，阶段：{progress["phase"]}），请检查登录信息。'
		)
		return CredentialCheck(False, reason=reason) if not claim else newapi.Outcome(False, error=reason)
	finally:
		if context is not None:
			await context.close()


async def check_in(account: Account) -> newapi.Outcome:
	result = await _run(account, claim=True)
	assert isinstance(result, newapi.Outcome)
	return result


async def read_balance(account: Account) -> newapi.Outcome:
	"""Read Penguin Go's displayed account balance without submitting a check-in."""
	result = await _run(account, claim=False, balance_only=True)
	assert isinstance(result, newapi.Outcome)
	return result


async def verify_credential(
	account: Account, *, headless: bool = True, allow_manual_captcha: bool = False,
) -> CredentialCheck:
	from panel.service import CredentialCheck

	result = await _run(account, claim=False, headless=headless, allow_manual_captcha=allow_manual_captcha)
	if not isinstance(result, CredentialCheck):
		return CredentialCheck(False, reason='企鹅站登录验证返回了无效结果。')
	return result
