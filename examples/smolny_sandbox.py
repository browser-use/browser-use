"""
Run a Browser Use agent inside a hardware-isolated Smolny Firecracker microVM via CDP.

Setup:
1. uv add 'browser-use>=1.0' smolny
2. export SMOLNY_PROVIDER_TOKEN="smolny_..."
3. export OPENAI_API_KEY="sk-..."   # or BROWSER_USE_API_KEY for the default bu-4.0 model
4. uv run examples/smolny_sandbox.py
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from typing import Iterator

from browser_use import Agent, Browser

SMOLNY_API_URL = os.environ.get('SMOLNY_PROVIDER_URL', 'https://api.smolny.tech').rstrip('/')


def _smolny_request(method: str, path: str, token: str, payload: dict[str, object] | None = None) -> dict[str, object]:
	headers = {'Accept': 'application/json', 'Authorization': f'Bearer {token}'}
	data: bytes | None = None
	if payload is not None:
		data = json.dumps(payload).encode('utf-8')
		headers['Content-Type'] = 'application/json'
	req = urllib.request.Request(f'{SMOLNY_API_URL}{path}', data=data, headers=headers, method=method)
	with urllib.request.urlopen(req, timeout=60) as resp:
		raw = resp.read().decode('utf-8', errors='replace')
		return json.loads(raw) if raw.strip() else {}


@contextmanager
def smolny_browser_vm(
	*,
	token: str,
	template: str = 'ubuntu-microvm',
	vcpu: int = 2,
	memory_mib: int = 2048,
) -> Iterator[str]:
	"""Provision a Firecracker microVM on Smolny and yield its public Chrome CDP WebSocket URL."""
	vm_name = f'bu-{uuid.uuid4().hex[:10]}'
	quoted = urllib.parse.quote(vm_name, safe='')
	_smolny_request(
		'POST',
		'/v1/microvms',
		token,
		{'name': vm_name, 'template': template, 'vcpu': vcpu, 'memory_mib': memory_mib},
	)
	try:
		version = _smolny_request('GET', f'/v1/microvms/{quoted}/cdp/json/version', token)
		cdp_url = version.get('webSocketDebuggerUrl')
		if not isinstance(cdp_url, str) or not cdp_url:
			raise RuntimeError(f'Smolny CDP endpoint did not return webSocketDebuggerUrl: {version!r}')
		yield cdp_url
	finally:
		_smolny_request('DELETE', f'/v1/microvms/{quoted}', token)


def main() -> None:
	token = os.environ.get('SMOLNY_PROVIDER_TOKEN') or os.environ.get('SMOLNY_API_KEY')
	if not token:
		raise SystemExit('Set SMOLNY_PROVIDER_TOKEN before running this example.')

	with smolny_browser_vm(token=token) as cdp_url:
		browser = Browser(cdp_url=cdp_url)
		agent = Agent(
			'Visit https://example.com and return the page title and first paragraph.',
			browser=browser,
		)
		result = agent.run_sync()
		print(result.final_result())


if __name__ == '__main__':
	main()
