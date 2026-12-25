"""WebSearch error responses whose body breaks off: still a SearchError, not http.client.IncompleteRead."""

import socket
import threading

import pytest

from browser_use.search import SearchError, WebSearch

KEY = 'bu_test_search_key'
RAW = b'HTTP/1.1 500 Internal Server Error\r\nContent-Length: 100\r\n\r\nshort'


def test_an_error_response_with_a_broken_body_is_still_a_search_error():
	"""A 500 whose body stopped early raised http.client.IncompleteRead out of search() instead of a SearchError."""
	server = socket.create_server(('127.0.0.1', 0))

	def answer():
		conn, _ = server.accept()
		with conn:
			conn.settimeout(10)
			conn.recv(65536)
			conn.sendall(RAW)
			try:
				conn.shutdown(socket.SHUT_WR)
				while conn.recv(65536):
					pass
			except OSError:  # the client closed: the answer was sent
				pass

	threading.Thread(target=answer, daemon=True).start()
	try:
		with pytest.raises(SearchError) as e:
			WebSearch(KEY, f'http://127.0.0.1:{server.getsockname()[1]}/api/v4/search')('q')
	finally:
		server.close()
	assert str(e.value).endswith('Search failed: HTTP 500: Internal Server Error'), str(e.value)
