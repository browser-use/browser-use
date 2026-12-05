import json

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
		telemetry._posthog_client.capture_exception(ValueError(cmdline))  # as the SDK's exception hook sends it
	finally:
		telemetry._posthog_client.shutdown()
	sent = json.dumps([request.get_json() for request, _ in httpserver.log])
	assert 'mcp_server_event' in sent and '$exception' in sent
	assert body not in sent
	assert all(f'key%3D{masked}' in sent for masked in secrets.values())
