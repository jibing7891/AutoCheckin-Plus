"""Match Auth Center's puzzle image and drag its visible slider with position feedback."""
from __future__ import annotations

import asyncio
import base64
from urllib.parse import urlsplit


_POPUP = '#aliyunCaptcha-window-popup'
_BACKGROUND = '#aliyunCaptcha-img'
_PIECE = '#aliyunCaptcha-puzzle'
_HANDLE = '#aliyunCaptcha-sliding-slider'
_TRACK = '#aliyunCaptcha-sliding-body'
MAX_ATTEMPTS = 3

_MATCH_PUZZLE = """async (sources) => {
	const read = async (source) => {
		const image = new Image();
		image.src = source;
		await image.decode();
		if (image.naturalWidth > 1024 || image.naturalHeight > 1024) return null;
		const canvas = document.createElement('canvas');
		canvas.width = image.naturalWidth;
		canvas.height = image.naturalHeight;
		const context = canvas.getContext('2d', {willReadFrequently: true});
		context.drawImage(image, 0, 0);
		return {
			width: canvas.width,
			height: canvas.height,
			pixels: context.getImageData(0, 0, canvas.width, canvas.height).data,
		};
	};
	const background = await read(sources.background);
	const piece = await read(sources.piece);
	if (!background || !piece || background.height !== piece.height || piece.width >= background.width) return null;
	const opaque = (x, y) => (
		x >= 0 && y >= 0 && x < piece.width && y < piece.height
		&& piece.pixels[(y * piece.width + x) * 4 + 3] > 128
	);
	const brightness = (x, y) => {
		const index = (y * background.width + x) * 4;
		return background.pixels[index] * 0.299
			+ background.pixels[index + 1] * 0.587
			+ background.pixels[index + 2] * 0.114;
	};
	const edges = [];
	for (let y = 2; y < piece.height - 2; y++) {
		for (let x = 2; x < piece.width - 2; x++) {
			if (!opaque(x, y)) continue;
			for (const [dx, dy] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
				if (!opaque(x + dx, y + dy) && opaque(x - dx * 2, y - dy * 2)) {
					edges.push({x, y, dx, dy});
				}
			}
		}
	}
	if (edges.length < 30) return null;
	let best = null;
	for (let offset = piece.width; offset <= background.width - piece.width; offset++) {
		const contrasts = edges.map(({x, y, dx, dy}) => (
			brightness(offset + x - dx * 2, y - dy * 2)
			- brightness(offset + x + dx * 2, y + dy * 2)
		));
		const average = contrasts.reduce((sum, value) => sum + value, 0) / contrasts.length;
		contrasts.sort((a, b) => a - b);
		// A bright branch can match one edge. The median rewards a matching full outline.
		const score = average + 4 * contrasts[Math.floor(contrasts.length / 2)]
			+ 2 * contrasts[Math.floor(contrasts.length / 4)];
		if (!best || score > best.score) best = {offset, score, imageWidth: background.width};
	}
	return best && best.score >= 15 ? best : null;
}"""


async def _image_source(page, selector: str) -> str:
	source = await page.locator(selector).get_attribute('src')
	if isinstance(source, str) and source.startswith('data:image/'):
		return source
	if not isinstance(source, str) or urlsplit(source).scheme != 'https':
		raise ValueError('Auth Center 拼图图片尚未就绪')
	response = await page.request.get(source, timeout=10_000)
	if not response.ok:
		raise ValueError('Auth Center 拼图图片读取失败')
	body = await response.body()
	if len(body) > 2_000_000:
		raise ValueError('Auth Center 拼图图片过大')
	return 'data:image/png;base64,' + base64.b64encode(body).decode('ascii')


async def _drag_puzzle(page, match: dict) -> bool:
	handle = await page.locator(_HANDLE).bounding_box()
	piece = await page.locator(_PIECE).bounding_box()
	background = await page.locator(_BACKGROUND).bounding_box()
	track = await page.locator(_TRACK).bounding_box()
	if not all((handle, piece, background, track)):
		return False
	target = background['x'] + match['offset'] * background['width'] / match['imageWidth'] - piece['x']
	low, high = 0.0, track['width'] - handle['width']
	if not 0 < target <= background['width'] - piece['width'] + 4 or high <= 0:
		return False
	x = handle['x'] + handle['width'] / 2
	y = handle['y'] + handle['height'] / 2
	distance = min(target, high)
	# Cloakbrowser's humanized moves can overshoot their requested endpoint.
	# Its retained Playwright move keeps this position feedback precise.
	mouse_move = getattr(getattr(page, '_original', None), 'mouse_move', page.mouse.move)
	await mouse_move(x, y)
	await page.mouse.down()
	try:
		# The SDK maps handle travel nonlinearly to piece travel. Measure the piece
		# after each move and refine the handle position instead of assuming a ratio.
		for _ in range(10):
			await mouse_move(x + distance, y, steps=8)
			await asyncio.sleep(0.12)
			moved_piece = await page.locator(_PIECE).bounding_box()
			if moved_piece is None:
				return False
			moved = moved_piece['x'] - piece['x']
			if abs(moved - target) <= 1:
				return True
			if moved < target:
				low = distance
			else:
				high = distance
			distance = (low + high) / 2
		return False
	finally:
		await page.mouse.up()


async def solve_slider(page) -> bool:
	"""Attempt at most three puzzles, accepting only the page's completed verification."""
	if urlsplit(page.url).hostname != 'qying.site':
		return False
	popup = page.locator(_POPUP)
	for _ in range(MAX_ATTEMPTS):
		try:
			await page.locator(_HANDLE).wait_for(state='visible', timeout=5_000)
			original_source = await page.locator(_BACKGROUND).get_attribute('src')
			background_source = await _image_source(page, _BACKGROUND)
			piece_source = await _image_source(page, _PIECE)
			match = await page.evaluate(_MATCH_PUZZLE, {
				'background': background_source, 'piece': piece_source,
			})
			if not isinstance(match, dict) or not await _drag_puzzle(page, match):
				await page.locator('#aliyunCaptcha-btn-refresh').click(timeout=3_000)
				await asyncio.sleep(0.5)
				continue
			deadline = asyncio.get_running_loop().time() + 8
			while asyncio.get_running_loop().time() < deadline:
				await asyncio.sleep(0.25)
				if not await popup.is_visible():
					if urlsplit(page.url).path != '/login':
						return True
					return await page.locator('input[name="captchaVerifyParam"]').input_value() != ''
				# The SDK supplies a fresh puzzle after rejecting a drag.
				current = await page.locator(_BACKGROUND).get_attribute('src')
				if current != original_source:
					break
		except Exception:
			# Navigation after success can destroy the execution context. The caller
			# still verifies the authenticated Penguin Go session before claiming.
			if page.is_closed():
				return False
			if urlsplit(page.url).hostname == 'qying.site' and urlsplit(page.url).path == '/login':
				return False
			return True
	return False
