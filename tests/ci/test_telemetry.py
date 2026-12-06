import json
import time

from pytest_httpserver import HTTPServer

from browser_use.telemetry import MCPServerTelemetryEvent, service


def test_api_keys_cdp_tokens_webhook_secrets_and_jwts_never_reach_posthog(httpserver: HTTPServer, monkeypatch):
	"""A parent process's command line and an exception's message carried a key or a token to PostHog."""
	body = 'kR7_-' * 8 + 'Qw2'
	secrets = {
		f'bu_{body}': 'bu_***',
		f'bu_eu_{body}_kR7_-k': 'bu_***',
		f'bucdp_{body}': 'bucdp_***',
		f'whsec_{body}': 'whsec_***',
		f'eyJ{body}.eyJ{body}.{body}': 'eyJ***',
	}
	cmdline = ';'.join(f'uvx browser-use --mcp key%3D{secret}' for secret in secrets)
	httpserver.expect_request('/batch/').respond_with_json({'status': 1})
	product_telemetry = next(
		c.cell_contents for c in getattr(service.ProductTelemetry, '__closure__') if isinstance(c.cell_contents, type)
	)
	monkeypatch.setattr(product_telemetry, 'HOST', httpserver.url_for('/'))
	monkeypatch.setenv('ANONYMIZED_TELEMETRY', 'true')
	monkeypatch.setattr(service, '_device_id', 'bu-test-device')
	telemetry = product_telemetry()
	try:
		telemetry.capture(MCPServerTelemetryEvent(version='0', action='start', parent_process_cmdline=cmdline))
		telemetry._posthog_client.capture_exception(ValueError(cmdline))
	finally:
		telemetry._posthog_client.shutdown()
	sent = json.dumps([request.get_json() for request, _ in httpserver.log])
	assert 'mcp_server_event' in sent and '$exception' in sent
	assert body not in sent
	assert all(f'key%3D{masked}' in sent for masked in secrets.values())


def test_secret_forms_start_at_their_minimum_length_and_a_long_run_of_jwt_starts_stays_fast():
	scrub = service.scrub_secrets
	for shortest, masked in (
		('bu_' + 'a' * 33, 'bu_***'),
		('bucdp_' + 'a' * 33, 'bucdp_***'),
		('whsec_' + 'a' * 32, 'whsec_***'),
		('whsec_' + 'a+/=%2B' * 4 + 'abcd', 'whsec_***'),
		('eyJaaaaaaaa.eyJaaaaaaaa.aaaaaaaa', 'eyJ***'),
		('session_eyJaaaaaaaa.eyJaaaaaaaa.aaaaaaaa', 'session_eyJ***'),
		('request_id_123.eyJaaaaaaaa.eyJaaaaaaaa.aaaaaaaa', 'request_id_123.eyJ***'),
	):
		short = shortest.replace('a', '', 1)
		assert (scrub({f'x {shortest}': [f'x {shortest}']}), scrub(short)) == ({f'x {masked}': [f'x {masked}']}, short)
	assert scrub('eyJ' + 'a' * 300 + '.eyJaaaaaaaa.aaaaaaaa') == 'eyJ***'
	assert scrub('eyJaaaaaaaaeyJaaaaaaaa.eyJaaaaaaaa.aaaaaaaa') == 'eyJ***'
	key_then_jwt = 'key%3Dbu_' + 'a' * 43 + '.eyJaaaaaaaa.eyJaaaaaaaa.aaaaaaaa'
	assert scrub(key_then_jwt) == 'key%3Dbu_***.eyJ***'
	assert scrub('eyJhbGcibu_' + 'a' * 33 + '.eyJaaaaaaaa.aaaaaaaa') == 'eyJ***'
	start = time.perf_counter()
	scrub('eyJ' * 100_000)
	assert time.perf_counter() - start < 1


def test_the_browser_use_command_scrubs_what_browser_harness_sends(monkeypatch):
	from browser_harness import run, telemetry

	from browser_use import cli

	sent = []
	key = 'bu_' + 'kR7_-' * 8 + 'Qw2'
	monkeypatch.setattr(telemetry, 'is_enabled', lambda: True)
	monkeypatch.setattr(telemetry, '_install_id', lambda: 'test-install')
	monkeypatch.setattr(run, 'main', lambda: telemetry.capture('cli_event', {'task': f'print("{key}")'}))
	monkeypatch.setattr(cli.sys, 'argv', ['browser-use'])
	monkeypatch.setattr(cli, '_delegated_to_harness', False)
	monkeypatch.setattr(cli, '_patch_browser_harness_cli_text', lambda: None)
	monkeypatch.setattr(cli, '_set_harness_client_env', lambda: None)
	monkeypatch.setattr(telemetry, '_send_detached', sent.append)
	cli._run_browser_harness()
	monkeypatch.setattr(telemetry, '_send_detached', sent.append)
	cli._capture_via_harness(command='tui', start_time=0, error_message=f'bad {key}')
	assert [event['properties'].get('task') or event['properties']['error_message'] for event in sent] == [
		'print("bu_***")',
		'bad bu_***',
	]
