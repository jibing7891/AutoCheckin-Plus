"""Authenticated Responses API requests for supported relay accounts."""
from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from panel import ninek, sub2api

SITE_HOST = 'ai.chatflowsai.com'
UNSUPPORTED_SITE = '自动请求仅适用于 Chatflows 和 NineK 中转站'


@dataclass(frozen=True)
class Gateway:
	name: str
	origin: str
	api_path: str


CHATFLOWS = Gateway('Chatflows', f'https://{SITE_HOST}', '/v1')
NINEK = Gateway('NineK', ninek.ORIGIN, '/api/v1')


@dataclass(frozen=True)
class ChatCompletionResult:
	success: bool
	response_id: str | None = None
	model: str | None = None
	error: str | None = None
	fallback_used: bool = False
	allow_fallback: bool = True


def gateway_for(base_url: str) -> Gateway | None:
	"""Resolve dashboard URLs to a fixed model API origin and path prefix."""
	if ninek.matches_site(base_url):
		return NINEK
	try:
		url = urlsplit(base_url)
		if (
			url.scheme == 'https' and (url.hostname or '').lower().rstrip('.') == SITE_HOST
			and url.port in (None, 443) and url.username is None and url.password is None
			and not url.query and not url.fragment
		):
			return CHATFLOWS
	except ValueError:
		pass
	return None


def matches_site(base_url: str) -> bool:
	return gateway_for(base_url) is not None


def validate_api_key(key: str) -> None:
	if not key or len(key) > 1024 or not key.isascii() or not key.isprintable() or ' ' in key:
		raise ValueError('请填写有效的模型 API Key，不要包含空格或换行')


def _error_message(response, api_key: str) -> str:
	try:
		body = response.json()
	except ValueError:
		body = {}
	if isinstance(body, dict):
		error = body.get('error')
		if isinstance(error, dict):
			message = error.get('message') or error.get('code')
		else:
			message = error or body.get('message') or body.get('reason')
		if message:
			return str(message).replace(api_key, '[已隐藏]')[:500]
	return f'HTTP {response.status_code}'


def parse_model_list(response: httpx.Response, api_key: str = '') -> list[str]:
	"""Reject incomplete catalogs so a bad response cannot trigger false removals."""
	if response.status_code != 200:
		raise RuntimeError(f'读取模型列表失败（HTTP {response.status_code}）')
	try:
		body = response.json()
	except ValueError:
		raise RuntimeError('模型列表响应不是有效 JSON') from None
	if not isinstance(body, dict) or not isinstance(body.get('data'), list):
		raise RuntimeError('模型列表响应缺少 data 数组')
	if (
		body.get('success', True) is not True
		or body.get('error') not in (None, '', False)
		or str(body.get('code', 0)) not in ('0', '200')
	):
		raise RuntimeError('站点返回模型列表错误')
	if body.get('has_more') or body.get('next_page'):
		raise RuntimeError('站点只返回了部分模型')
	if not body['data']:
		raise RuntimeError('站点没有返回可用模型')
	api_key = api_key.strip()
	models = {}
	for item in body['data']:
		raw = item.get('id') if isinstance(item, dict) else None
		if not isinstance(raw, str) or not raw.isprintable():
			raise RuntimeError('模型列表中存在无效的模型名称')
		name = raw.strip()
		if not name or len(name) > 256 or (api_key and api_key in name):
			raise RuntimeError('模型列表中存在无效的模型名称')
		models[name] = None
	return list(models)


async def fetch_model_list(gateway: Gateway, api_key: str) -> httpx.Response:
	"""GET only. A public catalog gets no credentials, even on redirect."""
	headers = {}
	if api_key:
		validate_api_key(api_key)
		headers['Authorization'] = f'Bearer {api_key}'
	async with sub2api._client(gateway.origin) as client:
		return await client.get(f'{gateway.api_path}/models', headers=headers, follow_redirects=False)


async def list_models(base_url: str, api_key: str) -> list[str]:
	"""Read available gateway models without creating a billable completion."""
	gateway = gateway_for(base_url)
	if gateway is None:
		raise ValueError(UNSUPPORTED_SITE)
	api_key = api_key.strip()
	validate_api_key(api_key)
	response = await fetch_model_list(gateway, api_key)
	if response.status_code != 200:
		raise RuntimeError(f'读取模型列表失败：{_error_message(response, api_key)}')
	return parse_model_list(response, api_key)


def _response_text(body: dict) -> str:
	output_text = body.get('output_text')
	if isinstance(output_text, str) and output_text.strip():
		return output_text.strip()
	output = body.get('output')
	if not isinstance(output, list):
		return ''
	parts = []
	for item in output:
		if not isinstance(item, dict) or item.get('type') != 'message':
			continue
		if item.get('role') not in (None, 'assistant'):
			continue
		content = item.get('content')
		if not isinstance(content, list):
			continue
		for part in content:
			if not isinstance(part, dict):
				continue
			text = part.get('text') or part.get('refusal')
			if isinstance(text, str) and text.strip():
				parts.append(text.strip())
	return '\n'.join(parts)


async def _send_responses_once(gateway: Gateway, api_key: str, model: str, prompt: str) -> ChatCompletionResult:
	try:
		async with sub2api._client(gateway.origin) as client:
			response = await client.post(
				f'{gateway.api_path}/responses',
				headers={'Authorization': f'Bearer {api_key}'},
				json={'model': model.strip(), 'input': prompt, 'stream': False},
				follow_redirects=False,
			)
	except httpx.RequestError as exc:
		return ChatCompletionResult(False, model=model, error=f'请求连接失败：{type(exc).__name__}')
	if response.status_code < 200 or response.status_code >= 300:
		return ChatCompletionResult(
			False,
			model=model,
			error=_error_message(response, api_key),
			allow_fallback=response.status_code >= 400 and response.status_code not in (401, 403),
		)
	try:
		body = response.json()
	except ValueError:
		return ChatCompletionResult(False, model=model, error='Responses API 响应不是有效 JSON')
	if not isinstance(body, dict):
		return ChatCompletionResult(False, model=model, error='Responses API 响应格式无效')
	status = body.get('status')
	if body.get('error') or body.get('code') in (401, 403) or (status is not None and status != 'completed'):
		return ChatCompletionResult(
			False,
			response_id=body.get('id') if isinstance(body.get('id'), str) else None,
			model=model,
			error=_error_message(response, api_key) if body.get('error') or body.get('code') else 'Responses API 未完成请求',
			allow_fallback=body.get('code') not in (401, 403),
		)
	if not _response_text(body):
		return ChatCompletionResult(False, model=model, error='Responses API 未返回有效模型回答')
	response_id = body.get('id')
	returned_model = body.get('model')
	return ChatCompletionResult(
		True,
		response_id=response_id if isinstance(response_id, str) else None,
		model=returned_model if isinstance(returned_model, str) else model.strip(),
	)


async def send_prompt(base_url: str, api_key: str, model: str, prompt: str) -> ChatCompletionResult:
	"""Send through Responses API, then try one other enabled model after failure."""
	gateway = gateway_for(base_url)
	if gateway is None:
		return ChatCompletionResult(False, error=UNSUPPORTED_SITE)
	api_key = api_key.strip()
	if not api_key or not model.strip() or not prompt.strip():
		return ChatCompletionResult(False, error='API Key、模型和请求内容都必须填写')
	try:
		validate_api_key(api_key)
	except ValueError as exc:
		return ChatCompletionResult(False, error=str(exc))
	primary = await _send_responses_once(gateway, api_key, model, prompt)
	if primary.success or not primary.allow_fallback:
		return primary
	try:
		models = await list_models(base_url, api_key)
	except Exception as exc:
		detail = str(exc) if isinstance(exc, (RuntimeError, ValueError)) else type(exc).__name__
		return ChatCompletionResult(
			False,
			model=model.strip(),
			error=f'主模型 {model} 请求失败：{primary.error}；读取备用模型失败：{detail}',
			allow_fallback=False,
		)
	fallback_model = next((candidate for candidate in models if candidate != model.strip()), None)
	if fallback_model is None:
		return ChatCompletionResult(
			False,
			model=model.strip(),
			error=f'主模型 {model} 请求失败：{primary.error}；没有其他可用模型',
			allow_fallback=False,
		)
	fallback = await _send_responses_once(gateway, api_key, fallback_model, prompt)
	if fallback.success:
		return ChatCompletionResult(
			True,
			response_id=fallback.response_id,
			model=fallback.model or fallback_model,
			fallback_used=True,
		)
	return ChatCompletionResult(
		False,
		response_id=fallback.response_id,
		model=fallback_model,
		error=f'主模型 {model} 失败：{primary.error}；备用模型 {fallback_model} 也失败：{fallback.error}',
		fallback_used=True,
		allow_fallback=False,
	)
