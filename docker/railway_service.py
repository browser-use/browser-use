"""Single-tenant Railway API. Only trusted operators may submit tasks."""

import asyncio
import hmac
import json
import os
import signal
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

import anyio
import uvicorn
from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from browser_use import Agent, Browser

busy = asyncio.Lock()


class Task(BaseModel):
	task: str = Field(min_length=1, max_length=8000, pattern=r'\S')


async def health(request: Request) -> JSONResponse:
	return JSONResponse({'ok': True})


async def run_task(request: Request) -> JSONResponse:
	token = os.getenv('BROWSER_SERVICE_TOKEN')
	if not token:
		return JSONResponse({'error': 'Service token not configured'}, 503)
	if not hmac.compare_digest(request.headers.get('authorization', '').encode(), f'Bearer {token}'.encode()):
		return JSONResponse({'error': 'Unauthorized'}, 401)
	if not os.getenv('BROWSER_USE_API_KEY'):
		return JSONResponse({'error': 'Model key not configured'}, 503)
	body = bytearray()
	async for chunk in request.stream():
		if len(body) + len(chunk) > 65536:
			return JSONResponse({'error': 'Request too large'}, 413)
		body.extend(chunk)
	try:
		task = Task.model_validate_json(body)
	except ValidationError:
		return JSONResponse({'error': 'Expected JSON with a nonempty task string'}, 400)

	if busy.locked():
		return JSONResponse({'error': 'Browser busy'}, 429)
	async with busy:
		with TemporaryDirectory() as workspace:
			agent = Agent(task.task, browser=Browser('chromium', headless=True), workspace=workspace)
			result = await agent.run(max_steps=20, timeout=120)
			return JSONResponse({'status': result.status, 'result': result.final_result()})


async def preview(request: Request) -> JSONResponse:
	token = os.getenv('QIWA_PREVIEW_TOKEN')
	if not token or not hmac.compare_digest(request.headers.get('authorization', '').encode(), f'Bearer {token}'.encode()):
		return JSONResponse({'error': 'Unauthorized'}, 401)
	page = request.path_params['page']
	if page not in {'login', 'register', 'result', 'certificate'}:
		return JSONResponse({'error': 'Unknown page'}, 400)
	if busy.locked():
		return JSONResponse({'status': 'busy'}, 429)
	async with busy:
		with TemporaryDirectory() as tmp:
			# Keep harness state and credentials isolated from the service process.
			env = {k: os.environ[k] for k in ('PATH', 'LANG', 'SSL_CERT_FILE', 'SSL_CERT_DIR') if k in os.environ}
			env.update(HOME=tmp, BH_HOME=tmp, TMPDIR=tmp, ANONYMIZED_TELEMETRY='false', BROWSER_USE_AUTO_LOGIN='0')
			proc = await asyncio.create_subprocess_exec(
				sys.executable,
				'-I',
				str(Path(__file__).with_name('qiwa.py').resolve()),
				page,
				cwd=tmp,
				env=env,
				stdout=asyncio.subprocess.PIPE,
				start_new_session=True,
			)
			try:
				output, _ = await asyncio.wait_for(proc.communicate(), 35)
			except TimeoutError:
				return JSONResponse({'status': 'timeout'})
			finally:
				if proc.returncode is None:
					with suppress(ProcessLookupError):
						os.killpg(proc.pid, signal.SIGKILL)
					await proc.wait()
			if proc.returncode or len(output) > 1_501_000:
				return JSONResponse({'status': 'unavailable'}, 502)
			return JSONResponse(json.loads(output))


live_count = 0


async def live(ws: WebSocket):
	global live_count
	token = os.getenv('QIWA_PREVIEW_TOKEN')
	if not token or not hmac.compare_digest(ws.headers.get('authorization', '').encode(), f'Bearer {token}'.encode()):
		await ws.close()
		return
	await ws.accept()
	if live_count >= 2:
		await ws.close(code=1013)
		return
	live_count += 1
	try:
		with TemporaryDirectory() as tmp:
			env = dict(
				PATH=os.environ['PATH'],
				HOME=tmp,
				BH_HOME=tmp,
				TMPDIR=tmp,
				ANONYMIZED_TELEMETRY='false',
				BROWSER_USE_AUTO_LOGIN='0',
			)
			proc = await asyncio.create_subprocess_exec(
				sys.executable,
				'-I',
				str(Path(__file__).with_name('live.py').resolve()),
				cwd=tmp,
				env=env,
				stdin=asyncio.subprocess.PIPE,
				stdout=asyncio.subprocess.PIPE,
				stderr=asyncio.subprocess.DEVNULL,
				start_new_session=True,
				limit=2_000_000,
			)
			try:
				loop = asyncio.get_running_loop()
				deadline = loop.time() + 1800
				idle = loop.time() + 300
				while loop.time() < min(idle, deadline):
					events = await asyncio.wait_for(ws.receive_json(), 45)
					if not isinstance(events, list) or len(events) > 64 or len(json.dumps(events)) > 16384:
						break
					if events:
						idle = loop.time() + 300
					proc.stdin.write(json.dumps(events).encode() + b'\n')
					await proc.stdin.drain()
					frame = await asyncio.wait_for(proc.stdout.readline(), 30)
					if not frame:
						break
					await ws.send_text(frame.decode())
			except (WebSocketDisconnect, TimeoutError, ValueError, BrokenPipeError):
				pass
			finally:
				with anyio.CancelScope(shield=True):
					proc.stdin.close()
					try:
						await asyncio.wait_for(proc.wait(), 3)
					except TimeoutError:
						with suppress(ProcessLookupError):
							os.killpg(proc.pid, signal.SIGKILL)
						await proc.wait()
					with suppress(RuntimeError, OSError, WebSocketDisconnect):
						await ws.close(code=1000)
	finally:
		live_count -= 1


app = Starlette(
	routes=[
		WebSocketRoute('/live', live),
		Route('/qiwa/{page}', preview, methods=['POST']),
		Route('/health', health),
		Route('/run', run_task, methods=['POST']),
	]
)

if __name__ == '__main__':
	uvicorn.run(app, host='0.0.0.0', port=int(os.getenv('PORT', '8080')))
