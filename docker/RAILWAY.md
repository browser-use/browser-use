# Standalone Railway service

Deploy this repository from its root. Railway reads railway.toml and replaces the
Docker CLI entrypoint with the HTTP server. Remove any conflicting custom start
command. The service reads PORT and listens on all interfaces.

Use an isolated service for a single trusted operator. Agents write and execute
Python and can access resources on the service network. Keep it private, avoid
unrelated secrets or volumes, and never forward untrusted users' tasks.

Set two private Railway variables before submitting tasks.

- BROWSER_SERVICE_TOKEN is a long random bearer token you generate for your client.
- BROWSER_USE_API_KEY pays for the default model. Chromium runs locally.

GET /health returns {"ok":true} for a running process even without keys.
POST /run accepts one task at a time per replica. Use a client timeout longer
than the 120 second agent budget. Check the returned status as well as HTTP status.

```sh
curl --fail-with-body "$SERVICE_URL/run" \
  -H "Authorization: Bearer $BROWSER_SERVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"task":"Open https://example.com and return the page title"}'
```

Missing configuration returns 503, invalid authorization returns 401, and
concurrent requests return 429. This API is independent of the Maintakamal
dashboard, which launches its own Python worker.
