"""Read site model catalogs. No sign-ins, credential rotation or inference requests."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

import httpx

from panel import chatflows, newapi, sub2api, sub2api_calendar
from panel.store import Account, AccountStore, ModelTarget

TICK_S = 15 * 60
NEEDS_KEY = '站点未提供可读取的模型目录，请配置本站的模型 API Key'
LOGIN_EXPIRED = '站点登录已失效，请刷新余额或重新登录，也可以配置模型 API Key'
SUB2_SOURCES = ('sub2api', 'channel_monitor', 'model_plaza')


@dataclass(frozen=True)
class Scan:
	source_type: str
	status: str
	models: tuple[str, ...] = ()
	account_id: int | None = None
	error: str | None = None


def _catalog(source: str, names: list, account: Account | None = None) -> Scan:
	"""Dropping even one malformed entry would manufacture a removal."""
	secrets = (account.access_token, account.session) if account else ()
	for name in names:
		if (not isinstance(name, str) or not name.isprintable() or not name.strip() or len(name) > 256
				or any(token and token in name for token in secrets)):
			raise ValueError
	if not names:
		return Scan(source, 'needs_key', error=NEEDS_KEY)
	return Scan(source, 'success', tuple(name.strip() for name in names), account.id if account else None)


def _candidates(target: ModelTarget, *, allow_session: bool = False) -> list[Account]:
	# A stable representative avoids comparing accounts with different permissions.
	candidates = [a for a in target.accounts if a.access_token or (allow_session and a.session)]
	candidates.sort(key=lambda a: a.id != target.account_id)
	# Only a confirmed login expiry warrants a second account. Bound the retries
	# even for a site with many accounts and prefer a recently renewed login.
	if len(candidates) > 2:
		return [candidates[0], max(candidates[1:], key=lambda a: a.updated_at or '')]
	return candidates


async def _openai_catalog(gateway: chatflows.Gateway, source: str, key: str = '', owner: int | None = None) -> Scan:
	response = await chatflows.fetch_model_list(gateway, key)
	if key and response.status_code in (401, 403):
		message = f'模型接口拒绝访问（HTTP {response.status_code}），请检查模型 Key 和分组权限'
		return Scan(source, 'error', account_id=owner, error=message)
	if not key and response.status_code in (401, 403):
		return Scan(source, 'needs_key', error=NEEDS_KEY)
	if not key and response.status_code in (404, 405):
		return Scan(source, 'unsupported', error='站点未提供兼容的模型目录')
	try:
		models = chatflows.parse_model_list(response, key)
	except RuntimeError as exc:
		# The strict parser uses only local messages, never upstream error text.
		return Scan(source, 'error', account_id=owner, error=str(exc))
	return Scan(source, 'success', tuple(models), owner)


def _newapi_catalog(body: dict, account: Account | None = None) -> Scan:
	data = body.get('data')
	if account and isinstance(data, dict):
		# 12ZX provides both the IDs and an equivalent list of model metadata.
		if data.get('has_more') or data.get('next_page'):
			raise ValueError
		data = data.get('models')
	if (body.get('success') is not True or body.get('error') or not isinstance(data, list)
			or body.get('has_more') or body.get('next_page')):
		raise ValueError
	# Upstream GetUserModels returns strings. Some forks use the pricing object instead.
	names = [item.get('model_name') if isinstance(item, dict) else item if account else None for item in data]
	return _catalog('newapi_user' if account else 'newapi', names, account)


async def _newapi(target: ModelTarget, pricing: dict) -> Scan:
	candidates = _candidates(target, allow_session=True)
	for index, account in enumerate(candidates):
		async with newapi._client(
			target.base_url, access_token=account.access_token, api_user=account.api_user,
			session=account.session if not account.access_token else None,
		) as client:
			response = await client.get('/api/user/models', follow_redirects=False)
		body = sub2api._json(response)
		if response.status_code == 200 and body.get('success') is True:
			return _newapi_catalog(body, account)
		if (response.status_code == 401 and body and response.headers.get('cf-mitigated') != 'challenge'
				and index + 1 < len(candidates)):
			continue
		if target.source_type == 'newapi_user' or not isinstance(pricing.get('data'), list) or not pricing['data']:
			error = LOGIN_EXPIRED if response.status_code == 401 else f'账号模型列表读取失败（HTTP {response.status_code}）'
			return Scan('newapi_user', 'error', account_id=account.id, error=error)
		break
	return _newapi_catalog(pricing)


def _channel_models(body: dict, account: Account | None, source: str) -> Scan:
	# Sub2API returns an empty array even when the channel feature is switched off.
	if (type(body.get('code')) is not int or body['code'] != 0 or body.get('success') is False
			or body.get('error') or body.get('has_more') or body.get('next_page')):
		raise ValueError
	data = body.get('data')
	if isinstance(data, dict) and (data.get('has_more') or data.get('next_page')):
		raise ValueError
	if source == 'model_plaza':
		if not isinstance(data, dict) or not isinstance(data.get('groups'), list):
			raise ValueError
		names = []
		for group in data['groups']:
			if not isinstance(group['models'], list):
				raise ValueError
			names.extend(item['name'] for item in group['models'])
	elif source == 'sub2api':
		if not isinstance(data, list):
			raise ValueError
		names = []
		for channel in data:
			if not isinstance(channel['platforms'], list):
				raise ValueError
			for platform in channel['platforms']:
				if not isinstance(platform['supported_models'], list):
					raise ValueError
				names.extend(item['name'] for item in platform['supported_models'])
	else:
		# The status page lists selected samples only. Never infer a removal from a
		# temporary outage or compare this subset to an available-channel catalog.
		if not isinstance(data, dict) or not isinstance(data.get('items'), list):
			raise ValueError
		names = []
		for item in data['items']:
			names.append(item['primary_model'])
			if not isinstance(item['extra_models'], list):
				raise ValueError
			names.extend(extra['model'] for extra in item['extra_models'])
	return _catalog(source, names, account)


async def _sub2api(target: ModelTarget, settings: dict, gateway: chatflows.Gateway) -> Scan:
	if settings.get('available_channels_enabled') is True:
		source, path = 'sub2api', '/channels/available'
	elif settings.get('model_plaza_enabled') is True:
		source, path = 'model_plaza', '/model-plaza'
	elif settings.get('channel_monitor_enabled') is True and settings.get('channel_monitor_mode', 'v1') == 'v1':
		source, path = 'channel_monitor', '/channel-monitors'
	else:
		return await _openai_catalog(gateway, 'public')
	candidates = _candidates(target)
	if source == 'model_plaza' and settings.get('model_plaza_require_auth') is False:
		async with sub2api._client(target.base_url) as client:
			response = await client.get(f'{sub2api.API}{path}', follow_redirects=False)
		if response.status_code == 200:
			return _channel_models(sub2api._json(response), None, source)
	for index, account in enumerate(candidates):
		async with sub2api._client(target.base_url, account.access_token) as client:
			response = await client.get(f'{sub2api.API}{path}', follow_redirects=False)
		body = sub2api._json(response)
		if response.status_code == 200:
			return _channel_models(body, account, source)
		if (response.status_code == 401 and body and response.headers.get('cf-mitigated') != 'challenge'
				and index + 1 < len(candidates)):
			continue
		error = LOGIN_EXPIRED if response.status_code == 401 else f'读取渠道失败（HTTP {response.status_code}）'
		return Scan(source, 'error', account_id=account.id, error=error)
	return await _openai_catalog(gateway, 'public')


async def fetch_catalog(target: ModelTarget) -> Scan:
	known = chatflows.gateway_for(target.base_url)
	if not known and not sub2api_calendar.is_https_root(target.base_url):
		return Scan('unknown', 'unsupported', error='仅支持 HTTPS 站点根地址和已适配的中转站')
	gateway = known or chatflows.Gateway('OpenAI', target.base_url, '/v1')
	key = target.api_key
	owner = None
	if not key and known:
		owner = next((a for a in target.accounts if a.chat_request_api_key), None)
		key = owner.chat_request_api_key if owner else None
	if key:
		if any(key in (a.access_token, a.session, a.password) for a in target.accounts):
			return Scan('unknown', 'error', error='请使用独立的模型 API Key')
		return await _openai_catalog(gateway, 'gateway' if owner else 'custom', key, owner.id if owner else None)
	if known == chatflows.NINEK:
		return await _openai_catalog(gateway, 'public')

	# Recognize the public dashboard before using a site login. Never call the
	# check-in probe here: it also tests POST routes that the monitor does not need.
	if target.source_type not in SUB2_SOURCES:
		async with newapi._client(target.base_url) as client:
			response = await client.get('/api/pricing', follow_redirects=False)
		pricing = sub2api._json(response)
		if response.status_code == 200 and pricing.get('success') is True and (
			isinstance(pricing.get('data'), list)
			or (isinstance(pricing.get('data'), dict) and 'subscription_plans' in pricing['data'])
		):
			return await _newapi(target, pricing)
		if target.source_type in ('newapi_user', 'newapi'):
			return Scan(target.source_type, 'error', error=f'站点目录暂不可读（HTTP {response.status_code}）')

	async with sub2api._client(target.base_url) as client:
		response = await client.get(f'{sub2api.API}/settings/public', follow_redirects=False)
	settings = sub2api._data(response)
	if (response.status_code == 200 and sub2api._json(response).get('code') == 0
			and isinstance(settings.get('site_name'), str)
			and isinstance(settings.get('registration_enabled'), bool)
			and isinstance(settings.get('turnstile_enabled'), bool)):
		return await _sub2api(target, settings, gateway)
	if target.source_type in SUB2_SOURCES:
		return Scan(target.source_type, 'error', error=f'站点配置暂不可读（HTTP {response.status_code}）')
	return await _openai_catalog(gateway, 'public')


class ModelMonitor:
	def __init__(self, store: AccountStore):
		self.store = store
		self._lock = asyncio.Lock()

	async def _check(self, target: ModelTarget, semaphore: asyncio.Semaphore) -> tuple[str, int] | None:
		async with semaphore:
			try:
				result = await asyncio.wait_for(fetch_catalog(target), timeout=20)
			except (ValueError, KeyError, TypeError):
				result = Scan(target.source_type, 'error', error='模型目录格式异常，无法确认完整列表')
			except (httpx.HTTPError, asyncio.TimeoutError):
				result = Scan(target.source_type, 'error', error='连接失败或超时，请稍后重试')
			except Exception as exc:
				result = Scan(target.source_type, 'error', error=f'读取模型异常（{type(exc).__name__}）')
			count = self.store.save_model_scan(
				target, result.source_type, result.status, models=result.models,
				account_id=result.account_id, error=result.error,
			)
			return (result.status, count) if count is not None else None

	async def check_once(self, base_url: str | None = None) -> dict:
		async with self._lock:
			targets = self.store.model_targets()
			if base_url is not None:
				if base_url not in targets:
					raise LookupError('站点已变更或删除')
				targets = {base_url: targets[base_url]}
			semaphore = asyncio.Semaphore(4)
			results = await asyncio.gather(*(self._check(t, semaphore) for t in targets.values() if t.accounts))
			saved = [item for item in results if item is not None]
			return {
				'checked': len(saved), 'new': sum(count for _, count in saved),
				'failed': sum(status == 'error' for status, _ in saved),
				'unsupported': sum(status == 'unsupported' for status, _ in saved),
				'needs_key': sum(status == 'needs_key' for status, _ in saved),
			}


async def loop(monitor: ModelMonitor, interval_s: int = TICK_S) -> None:
	while True:
		try:
			result = await monitor.check_once()
			if result['new']:
				print(f"[MODELS] 检测到 {result['new']} 条模型目录变更")
		except Exception as exc:
			print(f'[MODELS] 轮询失败（{type(exc).__name__}）')
		await asyncio.sleep(interval_s)
