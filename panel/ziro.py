"""Ziro's authenticated daily check-in API."""
from __future__ import annotations

import json
import math
import re
from urllib.parse import urlsplit

import httpx

from panel import newapi
from panel.store import Account

ORIGIN = 'https://ziro.bot.cd'
LOGIN_PATH = '/api/auth/login'
ME_PATH = '/api/me'
CHECKIN_PATH = '/api/checkin'
_SITEKEY = re.compile(r'\bDEFAULT_SITEKEY\s*=\s*["\']([A-Za-z0-9_-]{10,128})["\']')
_CHECKIN_CALL = re.compile(r'ZiroAPI\.post\(["\']/api/checkin["\']\s*,\s*\{\s*\}\s*\)')


class ZiroError(ValueError):
	"""A safe explanation for a failed request to the Ziro API."""


def matches_site(base_url: str) -> bool:
	try:
		url = urlsplit(base_url)
		return (
			url.scheme == 'https' and (url.hostname or '').lower().rstrip('.') == 'ziro.bot.cd'
			and url.port in (None, 443) and url.username is None and url.password is None
			and url.path.rstrip('/') in ('', '/console') and not url.query and not url.fragment
		)
	except ValueError:
		return False


def _body(response: httpx.Response) -> dict:
	try:
		body = response.json()
	except ValueError:
		return {}
	return body if isinstance(body, dict) else {}


def _safe_error(response: httpx.Response, body: dict, fallback: str) -> str:
	error = body.get('error')
	code = error.get('code') if isinstance(error, dict) else None
	if isinstance(code, str) and re.fullmatch(r'[A-Z0-9_]{2,64}', code):
		return code
	return f'{fallback}（HTTP {response.status_code}）'


def _cookie_rows(raw: str | None) -> list[dict]:
	"""Read only Ziro's own cookies from a saved session or exported cookie jar."""
	if not raw:
		return []
	text = raw.strip()
	if text.startswith(('{', '[')):
		try:
			parsed = json.loads(text)
		except json.JSONDecodeError:
			return []
		rows = parsed if isinstance(parsed, list) else [parsed] if isinstance(parsed, dict) else []
	else:
		from http.cookies import SimpleCookie
		attributes = {'domain', 'expires', 'httponly', 'max-age', 'path', 'samesite', 'secure'}
		jar = SimpleCookie()
		try:
			jar.load(text)
		except Exception:
			return [{'name': 'session', 'value': text}]
		if jar:
			rows = [
				{'name': name, 'value': item.value}
				for name, item in jar.items() if name.casefold() not in attributes
			]
		else:
			rows = [{'name': 'session', 'value': text}]

	result = []
	for row in rows:
		if not isinstance(row, dict):
			continue
		name, value = row.get('name'), row.get('value')
		domain = str(row.get('domain') or 'ziro.bot.cd').lower().lstrip('.')
		if (isinstance(name, str) and name and isinstance(value, str) and value
				and (domain == 'ziro.bot.cd' or domain.endswith('.ziro.bot.cd'))):
			result.append(row)
	return result


def _session(client: httpx.AsyncClient) -> str | None:
	rows = []
	for cookie in client.cookies.jar:
		domain = (cookie.domain or 'ziro.bot.cd').lower().lstrip('.')
		if domain == 'ziro.bot.cd' or domain.endswith('.ziro.bot.cd'):
			rows.append({
				'name': cookie.name, 'value': cookie.value, 'domain': cookie.domain or 'ziro.bot.cd',
				'path': cookie.path or '/', 'secure': bool(cookie.secure),
			})
	return json.dumps(rows, separators=(',', ':')) if rows else None


def _client(account: Account, *, turnstile: bool = False) -> httpx.AsyncClient:
	proxy = newapi._turnstile_proxy() if turnstile else None
	client = newapi._client(ORIGIN, proxy=proxy)
	for cookie in _cookie_rows(account.session):
		client.cookies.set(
			cookie['name'], cookie['value'], domain=cookie.get('domain') or 'ziro.bot.cd',
			path=cookie.get('path') or '/',
		)
	return client


def _account_data(me: dict, account: Account) -> dict:
	user = me.get('user')
	if not isinstance(user, dict) or not user.get('id'):
		raise ZiroError('Ziro 当前会话无效。请在面板中重新验证登录。')
	expected_id = (account.api_user or '').strip()
	if expected_id and str(user.get('id')) != expected_id:
		raise ZiroError('Ziro 官网当前登录账号与面板账号不一致。请核对账号。')
	expected = (account.username or '').strip().casefold()
	if expected and expected not in {
		str(user.get('username') or '').strip().casefold(),
		str(user.get('email') or '').strip().casefold(),
	}:
		raise ZiroError('Ziro 官网当前登录账号与面板用户名或邮箱不一致。')
	return user


def _quota(user: dict) -> float | None:
	value = user.get('quotaAvailable')
	if value is None:
		value = user.get('quota')
	if type(value) not in (int, float) or not math.isfinite(value):
		return None
	return round(float(value), 2)


async def probe(base_url: str) -> newapi.SiteInfo:
	"""Validate the public API and read the official Turnstile key without signing in."""
	if not matches_site(base_url):
		raise RuntimeError('Ziro 适配仅支持 https://ziro.bot.cd')
	async with newapi._client(ORIGIN) as client:
		me_response = await client.get(ME_PATH, follow_redirects=False)
		me = _body(me_response)
		if (me_response.status_code != 200 or me.get('ok') is not True or 'user' not in me):
			raise RuntimeError('Ziro 当前未返回可识别的 /api/me 响应，暂不能确认适配')
		login_response = await client.get('/login', follow_redirects=False)
		console_response = await client.get('/console', follow_redirects=False)
		if (login_response.status_code != 200 or console_response.status_code != 200
				or 'text/html' not in login_response.headers.get('content-type', '')
				or 'text/html' not in console_response.headers.get('content-type', '')):
			raise RuntimeError('Ziro 登录页或控制台页面暂不可读取，未确认签到适配')
		key = _SITEKEY.search(login_response.text)
		if not key or not _CHECKIN_CALL.search(console_response.text):
			raise RuntimeError('Ziro 官网登录验证或签到页面结构已变化，暂未尝试登录')
	return newapi.SiteInfo(
		base_url=ORIGIN, backend='ziro', login_methods=('password',),
		checkin_path=CHECKIN_PATH, status_path=ME_PATH, quota_per_unit=1.0,
		turnstile=True, turnstile_key=key.group(1),
	)


async def _login(client: httpx.AsyncClient, account: Account, site: newapi.SiteInfo) -> None:
	if account.login_method != 'password' or not account.username or not account.password:
		raise ZiroError('请在 Ziro 账号中填写用户名或邮箱和登录密码。')
	from panel.browser_login import mint_turnstile

	try:
		token = await mint_turnstile(
			base_url=ORIGIN, provider='github', account_name=account.name,
			sitekey=site.turnstile_key or '',
		)
	except Exception as exc:
		raise ZiroError('Ziro Cloudflare 人机验证暂未完成，请稍后重试或在官网完成验证。') from exc
	if not token:
		raise ZiroError('Ziro Cloudflare 人机验证暂未完成，请稍后重试或在官网完成验证。')
	response = await client.post(
		LOGIN_PATH,
		json={'identifier': account.username.strip(), 'password': account.password, 'captchaToken': token},
	)
	body = _body(response)
	if response.status_code != 200 or body.get('ok') is not True:
		raise ZiroError('Ziro 登录失败：' + _safe_error(response, body, '官网拒绝登录'))


async def _read_me(client: httpx.AsyncClient) -> dict | None:
	response = await client.get(ME_PATH, follow_redirects=False)
	body = _body(response)
	if response.status_code == 401 or (response.status_code == 200 and body.get('ok') is True and body.get('user') is None):
		return None
	if response.status_code != 200 or body.get('ok') is not True or not isinstance(body.get('user'), dict):
		raise ZiroError('Ziro 未能确认登录状态：' + _safe_error(response, body, '接口响应无效'))
	return body


async def _open(account: Account, site: newapi.SiteInfo) -> tuple[httpx.AsyncClient, dict, str | None]:
	client = _client(account)
	try:
		me = await _read_me(client)
		if me is None:
			await client.aclose()
			client = _client(account, turnstile=True)
			await _login(client, account, site)
			me = await _read_me(client)
			if me is None:
				raise ZiroError('Ziro 登录成功后仍未返回已登录账号。')
		user = _account_data(me, account)
		return client, me, _session(client)
	except Exception:
		await client.aclose()
		raise


async def read_balance(account: Account, *, site: newapi.SiteInfo | None = None) -> newapi.Outcome:
	"""Read the signed-in Ziro balance. This never calls the check-in endpoint."""
	if site is None:
		site = await probe(account.base_url)
	if not matches_site(account.base_url):
		return newapi.Outcome(False, error='Ziro 适配仅支持 https://ziro.bot.cd')
	try:
		client, me, saved = await _open(account, site)
		try:
			user = _account_data(me, account)
			balance = _quota(user)
			if balance is None:
				return newapi.Outcome(False, error='Ziro 未返回有效可用额度。', session=saved, api_user=str(user['id']))
			return newapi.Outcome(True, after_quota=balance, session=saved, api_user=str(user['id']))
		finally:
			await client.aclose()
	except ZiroError as exc:
		return newapi.Outcome(False, error=str(exc))
	except httpx.HTTPError as exc:
		return newapi.Outcome(False, error=f'Ziro 请求失败（{type(exc).__name__}）。')


async def check_in(account: Account, *, site: newapi.SiteInfo | None = None) -> newapi.Outcome:
	"""Check Ziro's own daily flag before the single claim POST, then verify by GET."""
	if site is None:
		site = await probe(account.base_url)
	if not matches_site(account.base_url):
		return newapi.Outcome(False, error='Ziro 适配仅支持 https://ziro.bot.cd')
	try:
		client, me, saved = await _open(account, site)
		try:
			user = _account_data(me, account)
			before = _quota(user)
			checkin = me.get('checkin')
			if not isinstance(checkin, dict) or type(checkin.get('checkedInToday')) is not bool:
				return newapi.Outcome(False, before_quota=before, after_quota=before,
				                      session=saved, api_user=str(user['id']), error='Ziro 未返回有效的当日签到状态，暂未提交。')
			if checkin['checkedInToday']:
				return newapi.Outcome(True, checked_in=False, before_quota=before, after_quota=before,
				                      session=saved, api_user=str(user['id']))
			reward = checkin.get('reward')
			if type(reward) not in (int, float) or not math.isfinite(reward) or reward <= 0:
				return newapi.Outcome(False, before_quota=before, after_quota=before,
				                      session=saved, api_user=str(user['id']), checkin_unavailable=True,
				                      error='Ziro 当前未开放每日签到。')
			try:
				response = await client.post(CHECKIN_PATH, json={})
				receipt = _body(response)
			except httpx.HTTPError:
				response, receipt = None, {}
			# This safe read-back resolves a lost or ambiguous POST without clicking again.
			after_me = await _read_me(client)
			if after_me is None:
				return newapi.Outcome(False, before_quota=before, session=_session(client) or saved,
				                      api_user=str(user['id']), error='Ziro 签到提交后登录状态失效，尚未确认结果。')
			after_user = _account_data(after_me, account)
			after = _quota(after_user)
			after_checkin = after_me.get('checkin')
			if not isinstance(after_checkin, dict) or after_checkin.get('checkedInToday') is not True:
				message = (_safe_error(response, receipt, '官网尚未确认签到') if response is not None
				           else '签到请求结果不明，官网尚未确认签到')
				return newapi.Outcome(False, before_quota=before, after_quota=after,
				                      session=_session(client) or saved, api_user=str(after_user['id']),
				                      error='Ziro ' + message + '。')
			already = receipt.get('alreadyCheckedIn') is True
			awarded = receipt.get('reward')
			claimed = bool(response is not None and response.status_code == 200 and receipt.get('ok') is True)
			return newapi.Outcome(
				True, checked_in=claimed and not already, before_quota=before, after_quota=after,
				session=_session(client) or saved, api_user=str(after_user['id']),
				awarded=float(awarded) if type(awarded) in (int, float) and math.isfinite(awarded) else None,
			)
		finally:
			await client.aclose()
	except ZiroError as exc:
		return newapi.Outcome(False, error=str(exc))
	except httpx.HTTPError as exc:
		return newapi.Outcome(False, error=f'Ziro 请求失败（{type(exc).__name__}）。')
