import json

import httpx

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
