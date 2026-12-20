"""Sub2API 站点签到 —— 第三套后端（不是 New API，也不是 relay4 那种自建）。

`relay7`、`relay6` 这类站跑的是 **Sub2API**
（`Subscription to API Conversion Platform`，Vue SPA），接口全在 `/api/v1/*`：

    GET  /api/v1/auth/me                -> {id, email, balance, free_balance, ...}
    POST /api/v1/auth/login             -> {access_token, refresh_token, user}
                                           开启 Turnstile 时需要对应 token
    POST /api/v1/auth/refresh           -> 用 refresh_token 换新 access_token
    GET  /api/v1/check-in/status        -> {enabled, checked_in_today, current_streak,
                                            today_reward, free_balance, ...}
    POST /api/v1/check-in               -> {turnstile_token: ""}；已签则 already_checked_in
    GET  /api/v1/check-in/history?page=&page_size=

三条实测结论（2026-10-12）：

1. **登录按站点配置决定是否要 Turnstile，签到通常不要**。`check-in/status` 里 `turnstile_required` 为
   false，`POST /check-in` 的 `turnstile_token` 传空串即可。所以**日常签到纯 HTTP**，
   不必每天开浏览器。
2. **登录必须用有头浏览器，且要走完整条流程**。无头下 Cloudflare 直接判为机器人
   （widget 是空框、永不出 token）。有头（容器内 Xvfb `:99`）时，widget 的复选框画在
   div 上而不是 `<input>`，面板原有的 `_click_turnstile`（只找 `input[type=checkbox]`）
   找不到它 —— 必须按坐标点 `.turnstile-wrapper` 左侧约 24px 处，并重复点几次。
   **更关键**：只「单独 render 一个 token 再拿去 HTTP 登录」极不稳定（实测连续 6 轮
   全失败）；而在登录页上把「点 Turnstile → 填表 → 点 Sign In」走完几乎一次就成 ——
   token 与页面/表单上下文是绑定的。所以这里做的是 `browser_login`（整条流程），
   不是 mint。
3. **凭据长期复用**：登录后 localStorage 里拿到 `auth_token`(JWT) + `refresh_token`。
   refresh_token 能长期换新，所以**浏览器只需成功一次**，之后每天纯 HTTP。
   面板 `access_token` 字段存 JWT，`session` 字段存 refresh_token。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import re
from dataclasses import replace
from typing import Optional
from urllib.parse import urlsplit

import httpx

from panel.newapi import Login, Outcome, SiteInfo

API = '/api/v1'
TIMEOUT_S = 30.0
LOGIN_BUTTON_NAME = re.compile(r'^(?:登录|sign in|login)$', re.I)
UA = (
	'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
	'(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
)
def _proxy() -> Optional[str]:
	return (os.getenv('CHECKIN_HTTP_PROXY') or os.getenv('CHECKIN_PROXY_URL') or '').strip() or None


def _client(base_url: str, access_token: Optional[str] = None) -> httpx.AsyncClient:
	headers = {
		'Accept': 'application/json, text/plain, */*',
		'Content-Type': 'application/json',
		'User-Agent': UA,
		'Origin': base_url.rstrip('/'),
		'Referer': base_url.rstrip('/') + '/',
		# Sub2API 用它区分「站点自己的前端」与「第三方脚本」；缺了容易被 WAF/风控挡。
		'X-User-UI-Request': '1',
	}
	if access_token:
		headers['Authorization'] = f'Bearer {access_token}'
	return httpx.AsyncClient(
		base_url=base_url.rstrip('/'),
		timeout=httpx.Timeout(TIMEOUT_S, connect=8.0),
		headers=headers,
		follow_redirects=True,
		proxy=_proxy(),
		trust_env=False,
	)


def _json(response: httpx.Response) -> dict:
	try:
		body = response.json()
	except ValueError:
		return {}
	return body if isinstance(body, dict) else {}


def _data(response: httpx.Response) -> dict:
	body = _json(response)
	data = body.get('data')
	return data if isinstance(data, dict) else {}


def _watch_login_response(page, username: str, password: str) -> tuple[list[dict], set[asyncio.Task]]:
	"""Capture safe error metadata from the login POST without retaining request data."""
	failures: list[dict] = []
	tasks: set[asyncio.Task] = set()
	if not hasattr(page, 'on'):
		return failures, tasks

	async def inspect(response) -> None:
		try:
			request = response.request
			path = urlsplit(response.url).path.rstrip('/')
			if request.method.upper() != 'POST' or not path.endswith(f'{API}/auth/login'):
				return
			try:
				body = await response.json()
			except Exception:
				body = {}
			if not isinstance(body, dict):
				body = {}
			data = body.get('data') if isinstance(body.get('data'), dict) else {}
			error = body.get('error') if isinstance(body.get('error'), dict) else {}
			code = body.get('code') or body.get('error_code') or error.get('code')
			if code is None:
				code = data.get('code')
			message = body.get('message') or body.get('error') or body.get('detail')
			if not isinstance(message, str):
				message = message.get('message') if isinstance(message, dict) else ''
			if not message:
				message = error.get('message')
			if not message and isinstance(data.get('message'), str):
				message = data['message']
			if response.status >= 400 or body.get('success') is False or code not in (None, 0, 200, '0', '200'):
				failures.append({
					'status': response.status,
					'code': _safe_login_error_value(code, username, password, max_length=80),
					'message': _safe_login_error_value(message, username, password, max_length=240),
				})
		except Exception:
			return

	def on_response(response) -> None:
		task = asyncio.create_task(inspect(response))
		tasks.add(task)
		task.add_done_callback(tasks.discard)

	page.on('response', on_response)
	return failures, tasks


def _safe_login_error_value(value, username: str, password: str, *, max_length: int) -> str:
	if not isinstance(value, (str, int)) or isinstance(value, bool):
		return ''
	text = str(value).strip()
	for secret in (username, password):
		if secret:
			text = text.replace(secret, '[已隐藏]')
	text = re.sub(r'(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b', '[邮箱已隐藏]', text)
	text = re.sub(r'\b(?:eyJ[A-Za-z0-9_-]{12,}\.){1,2}[A-Za-z0-9_-]{8,}\b', '[令牌已隐藏]', text)
	return ' '.join(text.split())[:max_length]


async def _latest_login_failure(failures: list[dict], tasks: set[asyncio.Task]) -> Optional[dict]:
	if tasks:
		await asyncio.gather(*tuple(tasks), return_exceptions=True)
	return failures[-1] if failures else None


def _is_challenge_rejection(failure: dict) -> bool:
	text = f"{failure.get('code', '')} {failure.get('message', '')}".casefold()
	return any(marker in text for marker in (
		'turnstile', 'cloudflare', 'captcha', 'human verification', '人机验证', '人机校验', '安全验证', '安全校验',
	))


def _login_failure_message(failure: dict) -> str:
	status = failure.get('status')
	code = failure.get('code')
	message = failure.get('message')
	parts = [f'登录接口返回 HTTP {status}'] if status is not None else ['登录接口拒绝了请求']
	if code:
		parts.append(f'代码 {code}')
	if message:
		parts.append(f'站点提示：{message}')
	return '，'.join(parts)


def _error_of(response: httpx.Response) -> str:
	body = _json(response)
	return str(body.get('message') or body.get('reason') or f'HTTP {response.status_code}')


# ───────────────────────── 登录 ─────────────────────────
# 为什么不做「只 mint 一个 Turnstile token 再拿去 HTTP 登录」：
# 实测（2026-10-12）那样极不稳定 —— 单独 render widget 出来的 token 反复 6 轮全失败，
# 而**在登录页上把整条流程走完**（点 Turnstile → 填表 → 点 Sign In）几乎一次就成。
# 差别在于 token 与页面上下文/表单绑定，独立 mint 出来的那个站方不认。
#
# 也不能复用面板的 `mint_turnstile` / `_click_turnstile`：前者无头（这站无头必被
# Cloudflare 判为机器人，widget 是空框）；后者只找 `input[type=checkbox]`，而这站的
# 复选框画在 div 上（`.turnstile-wrapper` 左侧），必须按坐标点。
async def browser_login(base_url: str, username: str, password: str, profile_name: str) -> dict:
	"""在登录页上完整走一遍：按需点 Turnstile -> 填表单 -> 提交 -> 读凭据。

	返回 `{access_token, refresh_token, user}`；失败抛异常。**必须 headless=False**
	（容器内 Xvfb `:99`），无头下 Cloudflare 不给 token。
	"""
	from dataclasses import replace as _replace

	from panel.browser_login import (
		CHALLENGE_PAGE_REFRESH_RETRIES,
		TURNSTILE_TIMEOUT_S,
		launch_login_context,
		load_browser_login_settings,
		prepare_browser_page,
		refresh_challenge_page,
	)

	settings = _replace(
		load_browser_login_settings(profile_name, 'password', persist_profile=False),
		headless=False,
	)
	context = await launch_login_context(settings, use_proxy=True)
	try:
		page = await context.new_page()
		login_failures, response_tasks = _watch_login_response(page, username, password)
		await prepare_browser_page(page)
		# `ERR_ABORTED` 是 SPA 重定向打断首次导航的常态，不是失败；重试即可。
		url = f'{base_url.rstrip("/")}/login'
		for attempt in range(3):
			try:
				await page.goto(url, wait_until='domcontentloaded', timeout=45000)
				break
			except Exception:
				if attempt == 2:
					raise
				await asyncio.sleep(2)
		# 不要等 `networkidle`：这站有长连接/轮询，它必然超时，白等 15 秒 ——
		# 而 Cloudflare 的 widget 在页面稳定前就放弃渲染了（实测加了这 15 秒反而
		# 全落空）。按固定时间等水合即可。
		await asyncio.sleep(8)

		# Some sites only mount the form after the policy dialog is accepted. Keep looking
		# for both the gate and the email field instead of waiting for the field first.
		await _wait_for_login_entry(page, timeout_ms=15_000)
		challenge = page.locator(
			'.turnstile-wrapper, .cf-turnstile, input[name="cf-turnstile-response"], '
			'textarea[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"]'
		)
		if await challenge.count():
			token = None
			for attempt in range(CHALLENGE_PAGE_REFRESH_RETRIES + 1):
				token = await _wait_for_turnstile_token(page, timeout_s=TURNSTILE_TIMEOUT_S)
				if token is not None:
					break
				if attempt >= CHALLENGE_PAGE_REFRESH_RETRIES:
					raise RuntimeError('Turnstile 未通过（Cloudflare 多次验证仍未给 token）')

				await refresh_challenge_page(page)
				await asyncio.sleep(8)
				await _wait_for_login_entry(page, timeout_ms=15_000)
				challenge = page.locator(
					'.turnstile-wrapper, .cf-turnstile, input[name="cf-turnstile-response"], '
					'textarea[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"]'
				)
				if not await challenge.count():
					break
			if token is None and await challenge.count():
				raise RuntimeError('Turnstile 未通过（Cloudflare 多次验证仍未给 token）')
		await _wait_for_login_form(page, timeout_ms=15_000)

		# 2) 填表单 + 提交。A detached button can mean its click already started the
		# request. Wait for a token before considering one bounded retry, or two submits
		# can race while the SPA is still processing the first one.
		challenge_submit_retried = False
		for attempt in range(3):
			await _accept_login_gates(page)
			await _wait_for_login_form(page, timeout_ms=10_000)
			await page.fill('#email', username)
			await page.fill('#password', password)
			await asyncio.sleep(1)
			try:
				await _click_login_button(page)
			except Exception as exc:
				if 'failed attached check: element not found in DOM' not in str(exc):
					raise
				if await _wait_for_login_token(page, timeout_ms=20_000):
					break
				if attempt == 1:
					raise RuntimeError('登录按钮再次重绘，仍未收到登录令牌') from exc
				try:
					await _wait_for_login_form(page, timeout_ms=10_000)
				except Exception as wait_exc:
					raise RuntimeError('登录提交后表单仍不可用，未能确认登录结果') from wait_exc
				continue
			if await _wait_for_login_token(page, timeout_ms=20_000):
				break
			failure = await _latest_login_failure(login_failures, response_tasks)
			if failure is not None and _is_challenge_rejection(failure):
				if challenge_submit_retried:
					raise RuntimeError(_login_failure_message(failure))
				challenge_submit_retried = True
				await refresh_challenge_page(page)
				await asyncio.sleep(8)
				await _wait_for_login_entry(page, timeout_ms=15_000)
				challenge = page.locator(
					'.turnstile-wrapper, .cf-turnstile, input[name="cf-turnstile-response"], '
					'textarea[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"]'
				)
				if await challenge.count():
					token = await _wait_for_turnstile_token(page, timeout_s=TURNSTILE_TIMEOUT_S)
					if token is None:
						raise RuntimeError('提交后重新验证失败，站点仍未接受 Turnstile，请稍后重试或在官网验证')
				await _wait_for_login_form(page, timeout_ms=15_000)
				login_failures.clear()
				continue
			if failure is not None:
				raise RuntimeError(_login_failure_message(failure))
			raise RuntimeError('登录提交后未收到令牌，站点没有返回可识别的登录错误提示')

		# 3) 从 localStorage 读凭据（这站把 token 存这里，key 固定）
		creds = await page.evaluate("""() => ({
			access_token: localStorage.getItem('auth_token'),
			refresh_token: localStorage.getItem('refresh_token'),
			user: localStorage.getItem('auth_user'),
		})""")
		access = creds.get('access_token')
		if not access:
			raise RuntimeError(f'登录后 localStorage 无 auth_token（当前 URL {page.url}）')
		user = {}
		try:
			user = json.loads(creds.get('user') or '{}')
		except Exception:
			pass
		return {
			'access_token': access,
			'refresh_token': creds.get('refresh_token'),
			'user': user,
		}
	finally:
		for task in tuple(locals().get('response_tasks', ())):
			if not task.done():
				task.cancel()
		try:
			await context.close()
		except Exception:
			pass


async def _accept_terms_update_notice(page) -> bool:
	"""Dismiss the Luna login's required policy-update dialog when it is present."""
	for label in ('同意并继续', 'Agree and continue'):
		button = page.get_by_role('button', name=label, exact=True)
		try:
			if await button.count() and await button.is_visible() and await button.is_enabled():
				await button.click(timeout=5_000)
				await asyncio.sleep(0.25)
				return True
		except Exception:
			continue
	return False


async def _accept_openminds_agreement(page) -> bool:
	"""Check OpenMinds' explicit login consent checkbox if that form is present."""
	checkbox = page.locator('#login-agreement-consent')
	try:
		if await checkbox.count():
			if await checkbox.is_checked():
				return False
			await checkbox.check(timeout=5_000)
			return True
	except Exception:
		pass
	return False


async def _accept_login_gates(page) -> None:
	await _accept_terms_update_notice(page)
	await _accept_openminds_agreement(page)


async def _wait_for_login_form(page, *, timeout_ms: int) -> None:
	for _ in range(max(1, math.ceil(timeout_ms / 250))):
		await _accept_login_gates(page)
		try:
			await page.wait_for_function(
				"""() => {
					const email = document.querySelector('#email');
					const password = document.querySelector('#password');
					return Boolean(email && password && !email.disabled && !password.disabled);
				}""",
				timeout=250,
			)
			if await _login_button_is_ready(page):
				return
		except Exception:
			pass
		await asyncio.sleep(0.25)
	raise RuntimeError('登录表单仍处于禁用状态，请确认服务条款和人机验证已完成')


async def _wait_for_login_entry(page, *, timeout_ms: int) -> None:
	for _ in range(max(1, math.ceil(timeout_ms / 250))):
		await _accept_login_gates(page)
		try:
			await page.wait_for_selector('#email', state='visible', timeout=250)
			return
		except Exception:
			await asyncio.sleep(0.25)
	raise RuntimeError('登录页面未显示邮箱输入框，请确认条款通知已处理')


async def _wait_for_turnstile_token(page, *, timeout_s: int) -> Optional[str]:
	for attempt in range(math.ceil(timeout_s / 2)):
		await _accept_login_gates(page)
		token = await page.evaluate(
			"""() => {
				const e = document.querySelector(
					'input[name="cf-turnstile-response"], textarea[name="cf-turnstile-response"]'
				);
				return e && e.value && e.value.length > 20 ? e.value : null;
			}"""
		)
		if token:
			return token
		challenge = page.locator(
			'.turnstile-wrapper, .cf-turnstile, input[name="cf-turnstile-response"], '
			'textarea[name="cf-turnstile-response"], iframe[src*="challenges.cloudflare.com"]'
		)
		if not await challenge.count():
			return ''
		box = None
		for selector in (
			'.turnstile-wrapper', '.cf-turnstile', 'iframe[src*="challenges.cloudflare.com"]'
		):
			try:
				box = await page.locator(selector).first.bounding_box()
			except Exception:
				box = None
			if box:
				break
		if box:
			# 复选框在容器左侧（不是 `<input>`）；几个偏移轮流点，单偏移容易空手。
			dx = (24, 30, 28, 24)[attempt % 4]
			await page.mouse.click(box['x'] + dx, box['y'] + box['height'] / 2)
		await asyncio.sleep(2)
	return None


async def _login_button_is_ready(page) -> bool:
	button = page.get_by_role('button', name=LOGIN_BUTTON_NAME)
	try:
		return await button.is_visible() and await button.is_enabled()
	except Exception:
		return False


async def _click_login_button(page) -> None:
	button = page.get_by_role('button', name=LOGIN_BUTTON_NAME)
	await button.click(timeout=10_000)


async def _wait_for_login_token(page, *, timeout_ms: int) -> bool:
	for _ in range(max(1, math.ceil(timeout_ms / 250))):
		await _accept_login_gates(page)
		try:
			if await page.evaluate("() => Boolean(localStorage.getItem('auth_token'))"):
				return True
		except Exception:
			pass
		await asyncio.sleep(0.25)
	return False


async def _password_login(base_url: str, username: str, password: str) -> Optional[dict]:
	"""Use the site's password API only when its public settings explicitly allow it."""
	if httpx.URL(base_url).scheme != 'https':
		raise ValueError('密码登录需要 HTTPS 站点地址')
	async with _client(base_url) as client:
		settings = await client.get(f'{API}/settings/public', follow_redirects=False)
		if settings.is_redirect:
			raise ValueError('站点配置地址发生重定向，请核对网站地址')
		configuration = _data(settings)
		if (
			settings.status_code != 200
			or configuration.get('turnstile_enabled') is not False
			or configuration.get('login_agreement_enabled') is True
		):
			return None
		response = await client.post(
			f'{API}/auth/login', follow_redirects=False,
			json={'email': username, 'password': password, 'turnstile_token': ''},
		)
		if response.is_redirect:
			raise ValueError('密码登录接口发生重定向，请核对网站地址')
		if response.status_code == 401:
			raise ValueError('站点拒绝了登录凭据，请核对邮箱和密码（HTTP 401）')
		if response.status_code != 200:
			raise ValueError(f'站点拒绝了密码登录（HTTP {response.status_code}）')
		data = _data(response)
		if not data.get('access_token'):
			raise ValueError('站点未返回登录令牌，请在站点登录页确认是否需要额外验证')
		return data


async def login_with_password(login: Login, *, browser_fallback: bool = True) -> dict:
	"""Use the site's password API, optionally continuing through its browser login."""
	if not (login.username and login.password):
		raise ValueError('自动恢复登录缺少账号或密码')
	fresh = await _password_login(login.base_url, login.username, login.password)
	if fresh is None:
		if not browser_fallback:
			raise ValueError('站点要求人机验证，请在官网完成验证后重试')
		fresh = await browser_login(
			login.base_url, login.username, login.password, f'sub2api-{_profile_hint(login)}',
		)
	_validate_login_identity(login.username, fresh)
	return fresh


def _login_identity_match(expected_username: Optional[str], data: dict) -> Optional[bool]:
	"""Compare a saved login name with an identity explicitly returned by the site."""
	if not expected_username:
		return None
	expected = expected_username.strip().casefold()
	user = data.get('user') if isinstance(data.get('user'), dict) else data
	if not isinstance(user, dict):
		return None
	emails = [
		user.get(key) for key in ('email', 'email_address', 'user_email')
		if isinstance(user.get(key), str) and user[key].strip()
	]
	if not emails:
		root_email = data.get('email') if isinstance(data.get('email'), str) else None
		if root_email:
			emails.append(root_email)
	if emails:
		return any(email.strip().casefold() == expected for email in emails)
	usernames = [
		user.get(key) for key in ('username', 'user_name', 'login')
		if isinstance(user.get(key), str) and user[key].strip()
	]
	if expected_username.strip().find('@') >= 0:
		comparable = [name for name in usernames if '@' in name]
		return any(name.strip().casefold() == expected for name in comparable) if comparable else None
	return any(name.strip().casefold() == expected for name in usernames) if usernames else None


def _validate_login_identity(expected_username: Optional[str], data: dict) -> None:
	if _login_identity_match(expected_username, data) is False:
		raise ValueError('自动登录返回的邮箱与账号中保存的登录邮箱不一致，当前令牌未替换')


def adopt_login_credentials(
	credentials: Outcome,
	data: dict,
	*,
	clear_missing_refresh: bool = False,
	expected_username: Optional[str] = None,
) -> None:
	"""Adopt a token pair only when the login response identifies the saved account."""
	user = data.get('user')
	user_id = user.get('id') if isinstance(user, dict) else data.get('user_id')
	if isinstance(user_id, (str, int)) and not isinstance(user_id, bool):
		user_id = str(user_id)
		if credentials.api_user and credentials.api_user != user_id:
			identity_match = _login_identity_match(expected_username, data)
			if identity_match is False:
				raise ValueError('自动登录返回的账号与保存邮箱不一致，当前令牌未替换')
			if identity_match is None:
				raise ValueError('自动登录返回账号身份无法确认，可能是其他账号，当前令牌未替换')
		credentials.api_user = user_id

	refresh = data.get('refresh_token')
	if isinstance(refresh, str) and refresh:
		credentials.session = refresh
	elif clear_missing_refresh:
		credentials.session = ''

	token = data.get('access_token')
	if not isinstance(token, str) or not token:
		raise ValueError('站点登录成功但未返回访问令牌')
	credentials.access_token = token


async def _refresh(base_url: str, refresh_token: str) -> dict:
	async with _client(base_url) as client:
		response = await client.post(
			f'{API}/auth/refresh', json={'refresh_token': refresh_token}, follow_redirects=False,
		)
		if response.is_redirect or response.status_code != 200:
			return {}
		return _data(response)


# ───────────────────────── 签到 ─────────────────────────
async def check_in(login: Login, site: Optional[SiteInfo] = None) -> Outcome:
	"""先复用现有令牌，再尝试刷新；两者都不可用时重新登录。"""
	base_url = login.base_url
	token = login.access_token
	session = login.session

	# 三段凭据降级：现成 token -> refresh_token 换新 -> 重新登录（按需过 Turnstile）。
	# 1) 有 token 就直接读状态
	status = None
	if token:
		async with _client(base_url, token) as client:
			response = await client.get(f'{API}/check-in/status')
			if response.status_code == 200:
				status = _data(response)
	# 2) token 不可用 -> refresh
	if status is None and session:
		fresh = await _refresh(base_url, session)
		if fresh.get('access_token'):
			token = fresh['access_token']
			refresh_rotated = fresh.get('refresh_token')
			session = refresh_rotated or session
			async with _client(base_url, token) as client:
				response = await client.get(f'{API}/check-in/status')
				if response.status_code == 200:
					status = _data(response)
	# 3) 重新登录：先试无交互登录；站点需要 Turnstile 时走现有浏览器登录流程。
	if status is None:
		if not (login.username and login.password):
			return Outcome(
				False, error='凭据已失效，且该站重新登录需要账号密码',
				session=session, access_token=token,
			)
		try:
			fresh = await login_with_password(login)
		except Exception as exc:
			return Outcome(False, error=f'登录失败: {exc}', session=session, access_token=token)
		token = fresh.get('access_token')
		session = fresh.get('refresh_token') or ''
		async with _client(base_url, token) as client:
			response = await client.get(f'{API}/check-in/status')
			status = _data(response) if response.status_code == 200 else None
		if status is None:
			return Outcome(
				False, error='登录成功但读不到签到状态', session=session, access_token=token,
			)

	before = _usd(status.get('free_balance'))
	# `checked_in_today` 是站点自己的判断，比本地时钟可靠（本机时钟被桩化过）。
	if status.get('checked_in_today'):
		return Outcome(True, checked_in=False, before_quota=before, after_quota=before,
		               session=session, access_token=token, api_user=_uid(status))
	if not status.get('enabled'):
		return Outcome(False, error='站点未开启签到', session=session, access_token=token)

	async with _client(base_url, token) as client:
		# 签到不需要 Turnstile（status.turnstile_required=False 实测）；空串是站点自己的前端行为。
		ts = '' if not status.get('turnstile_required') else None
		if ts is None:
			return Outcome(False, error='该站签到也要 Turnstile（未支持）', session=session, access_token=token)
		response = await client.post(f'{API}/check-in', json={'turnstile_token': ts})
		body = _data(response)
		after_read = await client.get(f'{API}/check-in/status')
		after_status = _data(after_read) if after_read.status_code == 200 else {}
	after = _usd(after_status.get('free_balance')) or _usd(body.get('free_balance')) or before

	if response.status_code != 200:
		message = str(body.get('message') or _error_of(response))
		if 'already' in message.lower() or '已' in message:
			return Outcome(True, checked_in=False, before_quota=before, after_quota=after,
			               session=session, access_token=token)
		return Outcome(False, error=f'签到失败: {message}', before_quota=before,
		               after_quota=after, session=session, access_token=token)
	reward = body.get('reward_amount') or after_status.get('today_reward')
	return Outcome(
		True, checked_in=True, before_quota=before, after_quota=after,
		session=session, access_token=token,
		awarded=float(reward) if isinstance(reward, (int, float)) else None,
	)


def _profile_hint(login: Login) -> str:
	"""profile 名对 mint 只是隔离用，取账号地址派生一个稳定值即可。"""
	return 'sub2api-' + hashlib.sha256(login.base_url.encode()).hexdigest()[:10]


def _usd(value) -> Optional[float]:
	return round(float(value), 2) if isinstance(value, (int, float)) else None


def _uid(status: dict) -> Optional[str]:
	value = status.get('user_id') or status.get('id')
	return str(value) if value else None


async def read_balance(login: Login) -> Outcome:
	"""Read the account balance without calling the check-in endpoint."""
	credentials = Outcome(False, access_token=login.access_token, session=login.session)
	if httpx.URL(login.base_url).scheme != 'https':
		return replace(credentials, error='余额查询需要 HTTPS 站点地址')

	async def read_with_token(token: Optional[str]) -> Optional[float]:
		if not token:
			return None
		async with _client(login.base_url, token) as client:
			response = await client.get(f'{API}/auth/me', follow_redirects=False)
		if response.is_redirect:
			raise ValueError('站点余额接口发生重定向，请核对网站地址')
		if response.headers.get('cf-mitigated') == 'challenge':
			raise ValueError('站点要求在官网完成人机验证')
		if response.status_code != 200:
			return None
		data = _data(response)
		for key in ('free_balance', 'balance'):
			value = data.get(key)
			if type(value) in (int, float) and math.isfinite(value):
				return round(float(value), 2)
		return None

	try:
		quota = await read_with_token(credentials.access_token)
		if quota is not None:
			return replace(credentials, success=True, after_quota=quota)

		if credentials.session:
			fresh = await _refresh(login.base_url, credentials.session)
			if fresh.get('access_token'):
				credentials.access_token = fresh['access_token']
				credentials.session = fresh.get('refresh_token') or credentials.session
				quota = await read_with_token(credentials.access_token)
				if quota is not None:
					return replace(credentials, success=True, after_quota=quota)

		if (login.login_method == 'password' or (login.login_method == 'access_token' and login.auto_recover)) and login.username and login.password:
			fresh = await login_with_password(login, browser_fallback=login.auto_recover)
			credentials.access_token = fresh.get('access_token')
			credentials.session = fresh.get('refresh_token') or ''
			quota = await read_with_token(credentials.access_token)
			if quota is not None:
				return replace(credentials, success=True, after_quota=quota)
	except (httpx.HTTPError, ValueError) as exc:
		return replace(credentials, error=str(exc) or '无法读取站点余额')
	return replace(credentials, error='站点未能返回账户余额，请检查登录令牌')


async def looks_like_sub2api(base_url: str) -> bool:
	"""这个站是不是 Sub2API：`/api/v1/check-in/status` 未登录回 401 JSON。

	New API 系没有 `/api/v1/*`；relay4 那种自建后端是 `/user/*`。用 401+JSON 判定，
	两者都不会误命中。
	"""
	try:
		async with _client(base_url) as client:
			response = await client.get(f'{API}/check-in/status')
	except Exception:
		return False
	if response.status_code != 401:
		return False
	if 'json' not in response.headers.get('content-type', ''):
		return False
	return bool(_json(response))
