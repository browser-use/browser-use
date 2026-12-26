"""Run inside the browser-use image with python /app/docker/live_smoke.py."""

import base64
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path

from PIL import Image
from starlette.testclient import TestClient


class Fixture(BaseHTTPRequestHandler):
	def do_GET(self):
		self.send_response(200)
		self.send_header('Content-Type', 'text/html')
		self.end_headers()
		self.wfile.write(b"""<style>body{margin:0;background:red}input,button{display:block;width:200px;height:50px;box-sizing:border-box}</style>
		<input type=password><button onclick="window.verified=true">Manual step</button>
		<button onclick="if(window.verified && document.querySelector('input').value==='fixture') otp()">Sign in</button>
		<script>
		function otp(){
			document.body.innerHTML = '<input autocomplete="one-time-code"><button onclick="home()">Verify</button>';
		}
		function home(){
			if(document.querySelector('input').value==='123456')
				document.body.innerHTML = '<nav><button onclick="booking()">Book exam</button></nav>';
		}
		function booking(){
			document.body.style.background='lime';
			document.body.innerHTML = '<select name=examCenter onchange="review()"><option>Choose</option><option value=1>Test Center</option></select>';
		}
		function review(){
			document.body.innerHTML = '<h1>Review your appointment</h1><button onclick="document.body.style.background=String.fromCharCode(114,101,100)">Book exam</button>';
		}
		</script>""")


if __name__ == '__main__':
	import asyncio
	from unittest.mock import patch

	if len(sys.argv) > 1:
		import contextlib

		sys.path.insert(0, str(Path(__file__).resolve().parent))
		from live import run

		with contextlib.redirect_stdout(sys.stderr):
			asyncio.run(run(sys.argv[1]))
	else:
		from railway_service import app

		with ThreadingHTTPServer(('127.0.0.1', 0), Fixture) as site:
			threading.Thread(target=site.serve_forever, daemon=True).start()
			create = asyncio.create_subprocess_exec

			def fixture_proc(python, flag, script, **kw):
				assert Path(script).name == 'live.py'
				return create(python, flag, str(Path(__file__).resolve()), f'http://127.0.0.1:{site.server_port}', **kw)

			with (
				patch.dict(os.environ, QIWA_PREVIEW_TOKEN='fixture'),
				patch.object(asyncio, 'create_subprocess_exec', fixture_proc),
				TestClient(app) as client,
			):
				with client.websocket_connect('/live', headers={'Authorization': 'Bearer fixture'}) as ws:

					def step(*events):
						ws.send_json(events)
						return ws.receive_json()

					assert step()['status'] == 'manual'
					assert (
						step(
							{'kind': 'click', 'x': 50, 'y': 20},
							{'kind': 'text', 'text': 'fixture'},
							{'kind': 'click', 'x': 50, 'y': 75},
						)['status']
						== 'manual'
					)
					assert step({'kind': 'continue'})['status'] == 'submitted'
					assert step()['status'] == 'otp'
					assert step({'kind': 'continue'})['status'] == 'otp'
					assert step({'kind': 'afterOtp'})['status'] == 'waiting'
					assert step()['status'] == 'waiting'
					assert step({'kind': 'cancel'})['status'] == 'manual'
					assert step({'kind': 'afterOtp'})['status'] == 'waiting'
					step(
						{'kind': 'click', 'x': 50, 'y': 20},
						{'kind': 'text', 'text': '123456'},
						{'kind': 'click', 'x': 50, 'y': 75},
					)
					frame = step()
					assert frame['status'] == 'booking', frame['status']
					pixel = Image.open(BytesIO(base64.b64decode(frame['image']))).getpixel((500, 500))
					assert pixel[1] > 220, pixel
					assert step({'kind': 'select', 'choice': 'Not available'})['status'] == 'manual'
					assert step({'kind': 'select', 'choice': 'Test Center'})['status'] == 'selected'
					final = step({'kind': 'continue'})
					assert final['status'] == 'review', final['status']
					assert Image.open(BytesIO(base64.b64decode(final['image']))).getpixel((500, 500))[1] > 220
					print('Manual verification, OTP pause, booking navigation and review stop passed')
					ws.send_json(None)
					assert ws.receive()['type'] == 'websocket.close'
