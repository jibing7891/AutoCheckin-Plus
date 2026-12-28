import json

import httpx
import pytest

from panel import chatflows


SITE = 'https://ai.chatflowsai.com'


def use_responses(monkeypatch, replies):
	requests = []
	queue = list(replies)

	def handler(request):
		requests.append(request)
		return queue.pop(0)

	def client(base_url, access_token=None):
		headers = {'Authorization': f'Bearer {access_token}'} if access_token else {}
		return httpx.AsyncClient(
			base_url=base_url,
			headers=headers,
			transport=httpx.MockTransport(handler),
		)

	monkeypatch.setattr(chatflows.sub2api, '_client', client)
	return requests


def test_site_match_requires_the_exact_https_host():
	assert chatflows.matches_site(SITE)
	assert chatflows.matches_site(SITE + ':443')
	assert not chatflows.matches_site('http://ai.chatflowsai.com')
	assert not chatflows.matches_site('https://sub.ai.chatflowsai.com')
	assert not chatflows.matches_site('https://ai.chatflowsai.com.attacker.test')


async def test_model_list_uses_gateway_key_and_deduplicates_ids(monkeypatch):
	requests = use_responses(monkeypatch, [httpx.Response(200, json={
		'object': 'list',
		'data': [{'id': 'model-a'}, {'id': 'model-a'}, {'id': 'model-b'}],
	})])

	assert await chatflows.list_models(SITE, 'gateway-key') == ['model-a', 'model-b']
	assert requests[0].method == 'GET'
	assert requests[0].url.path == '/v1/models'
	assert requests[0].headers['authorization'] == 'Bearer gateway-key'


def test_parse_model_list_preserves_order_and_case_and_trims_ids():
	response = httpx.Response(200, json={
		'code': 0, 'success': True, 'error': None, 'has_more': False, 'next_page': None,
		'data': [{'id': ' m/B '}, {'id': 'm/a'}, {'id': 'm/B'}, {'id': 'm/b'}],
	})
	assert chatflows.parse_model_list(response) == ['m/B', 'm/a', 'm/b']


@pytest.mark.parametrize('invalid', [
	None, 'name', {}, {'id': 0}, {'id': ' '}, {'id': 'm\n'}, {'id': 'm\x7f'},
	{'id': 'x' * 257}, {'id': 'prefix-gateway-key-suffix'},
])
def test_bad_item_invalidates_entire_catalog(invalid):
	response = httpx.Response(200, json={'data': [{'id': 'valid'}, invalid]})
	with pytest.raises(RuntimeError) as error:
		chatflows.parse_model_list(response, 'gateway-key')
	assert 'gateway-key' not in str(error.value)


@pytest.mark.parametrize('fields', [
	{'success': False}, {'error': {'message': 'private'}}, {'code': 403},
	{'data': []}, {'data': None}, {'has_more': True}, {'next_page': 'private'},
])
def test_error_and_partial_responses_cannot_replace_the_catalog(fields):
	response = httpx.Response(200, json={'data': [{'id': 'm'}], **fields})
	with pytest.raises(RuntimeError) as error:
		chatflows.parse_model_list(response)
	assert 'private' not in str(error.value)


@pytest.mark.parametrize('response', [
	httpx.Response(401, json={'message': 'private'}),
	httpx.Response(200, text='private'),
	httpx.Response(200, json={'message': 'private'}),
	httpx.Response(200, json=['private']),
])
def test_model_list_failure_never_echoes_remote_response(response):
	with pytest.raises(RuntimeError) as error:
		chatflows.parse_model_list(response)
	assert 'private' not in str(error.value)
	if response.status_code != 200:
		assert 'HTTP 401' in str(error.value)


async def test_list_models_rejects_an_echoed_key(monkeypatch):
	use_responses(monkeypatch, [httpx.Response(200, json={'data': [{'id': 'gateway-key'}]})])
	with pytest.raises(RuntimeError) as error:
		await chatflows.list_models(SITE, 'gateway-key')
	assert 'gateway-key' not in str(error.value)


async def test_responses_api_sends_non_streaming_input_and_confirms_response(monkeypatch):
	requests = use_responses(monkeypatch, [httpx.Response(200, json={
		'id': 'resp-123',
		'status': 'completed',
		'model': 'model-a',
		'output_text': '可以，我会先拟定论文提纲。',
	})])

	result = await chatflows.send_prompt(SITE, 'gateway-key', 'model-a', '自定义请求')

	assert result.success
	assert result.response_id == 'resp-123'
	assert result.model == 'model-a'
	request = requests[0]
	assert request.method == 'POST'
	assert request.url.path == '/v1/responses'
	assert request.headers['authorization'] == 'Bearer gateway-key'
	assert json.loads(request.content) == {
		'model': 'model-a',
		'input': '自定义请求',
		'stream': False,
	}


async def test_http_success_without_responses_output_is_not_reported_as_success(monkeypatch):
	use_responses(monkeypatch, [httpx.Response(200, json={'status': 'completed', 'output': []})])

	result = await chatflows.send_prompt(SITE, 'gateway-key', 'model-a', '请求')

	assert not result.success
	assert '未返回有效模型回答' in result.error


async def test_gateway_error_is_reported_without_claiming_success(monkeypatch):
	use_responses(monkeypatch, [httpx.Response(401, json={
		'error': {'message': 'Invalid API key'},
	})])

	result = await chatflows.send_prompt(SITE, 'wrong-key', 'model-a', '请求')

	assert not result.success
	assert result.error == 'Invalid API key'


async def test_failed_primary_model_retries_once_with_another_available_model(monkeypatch):
	requests = use_responses(monkeypatch, [
		httpx.Response(503, json={'error': {'message': 'primary unavailable'}}),
		httpx.Response(200, json={'data': [{'id': 'model-a'}, {'id': 'model-b'}]}),
		httpx.Response(200, json={
			'id': 'resp-fallback',
			'status': 'completed',
			'model': 'model-b',
			'output': [{
				'type': 'message',
				'role': 'assistant',
				'content': [{'type': 'output_text', 'text': '备用模型回答'}],
			}],
		}),
	])

	result = await chatflows.send_prompt(SITE, 'gateway-key', 'model-a', '相同请求')

	assert result.success and result.fallback_used
	assert result.model == 'model-b'
	assert result.response_id == 'resp-fallback'
	assert [request.url.path for request in requests] == [
		'/v1/responses', '/v1/models', '/v1/responses',
	]
	assert json.loads(requests[0].content)['model'] == 'model-a'
	assert json.loads(requests[2].content) == {
		'model': 'model-b',
		'input': '相同请求',
		'stream': False,
	}
