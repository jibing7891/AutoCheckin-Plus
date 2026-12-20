import asyncio
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from panel import penguin_slider


def test_matcher_prefers_full_puzzle_outline_over_bright_background_edge():
	width, height, piece_width, offset = 180, 100, 36, 110
	background = [90, 130, 70, 255] * (width * height)
	piece = [0] * (piece_width * height * 4)
	for y in range(35, 66):
		for x in range(5, 31):
			# A rectangular body with an upper tab and a notch along the left edge.
			inside = (y >= 41 or 14 <= x < 22) and not (48 <= y < 55 and x < 10)
			if inside:
				piece[(y * piece_width + x) * 4 + 3] = 255
				index = (y * width + x + offset) * 4
				background[index:index + 3] = [225, 230, 222]
	for y in range(height):
		for x in range(64, 70):
			index = (y * width + x) * 4
			background[index:index + 3] = [255, 255, 255]
	fixture = {
		'background': {'width': width, 'height': height, 'pixels': background},
		'piece': {'width': piece_width, 'height': height, 'pixels': piece},
	}
	node = shutil.which('node')
	if node is None:
		pytest.skip('Node is needed to run the browser image matcher')
	script = '''
const fs = require('node:fs');
const fixture = JSON.parse(fs.readFileSync(0, 'utf8'));
global.Image = class {
  set src(value) { this.image = fixture[value]; }
  get naturalWidth() { return this.image.width; }
  get naturalHeight() { return this.image.height; }
  async decode() {}
};
global.document = {createElement() {
  let image;
  return {getContext() {return {
    drawImage(value) {image = value.image;},
    getImageData() {return {data: image.pixels};},
  };}};
}};
'''
	script += f'({penguin_slider._MATCH_PUZZLE})({{background:"background",piece:"piece"}}).then(result => console.log(JSON.stringify(result)));'
	result = subprocess.run(
		[node, '-e', script], input=json.dumps(fixture), capture_output=True, text=True, timeout=10, check=True,
	)
	match = json.loads(result.stdout)
	assert abs(match['offset'] - offset) <= 2
	assert match['imageWidth'] == width


@pytest.mark.asyncio
@pytest.mark.parametrize('fail_move', [False, True])
async def test_drag_tracks_nonlinear_piece_motion_and_releases_mouse(monkeypatch, fail_move):
	position = {'handle': 0.0, 'pressed': False, 'released': False}

	class Mouse:
		async def move(self, x, _y, **_kwargs):
			if position['pressed']:
				if fail_move:
					raise RuntimeError('Browser interaction interrupted')
				position['handle'] = x - 20

		async def down(self):
			position['pressed'] = True

		async def up(self):
			position['pressed'] = False
			position['released'] = True

	class Locator:
		def __init__(self, selector):
			self.selector = selector

		async def bounding_box(self):
			if self.selector == penguin_slider._HANDLE:
				return {'x': 0, 'y': 200, 'width': 40, 'height': 40}
			if self.selector == penguin_slider._PIECE:
				x = 248 * (position['handle'] / 260) ** 2
				return {'x': x, 'y': 0, 'width': 52, 'height': 200}
			return {'x': 0, 'y': 0, 'width': 300, 'height': 200}

	page = SimpleNamespace(mouse=Mouse(), locator=Locator)
	original_sleep = asyncio.sleep

	async def fast_sleep(_seconds):
		await original_sleep(0)

	monkeypatch.setattr(penguin_slider.asyncio, 'sleep', fast_sleep)
	if fail_move:
		with pytest.raises(RuntimeError, match='interrupted'):
			await penguin_slider._drag_puzzle(page, {'offset': 195, 'imageWidth': 300})
	else:
		assert await penguin_slider._drag_puzzle(page, {'offset': 195, 'imageWidth': 300}) is True
		assert abs(248 * (position['handle'] / 260) ** 2 - 195) <= 1
	assert position['released'] is True
