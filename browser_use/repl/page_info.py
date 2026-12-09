"""page_info() that waits for a new document's <html> element (cli-1) and returns {dialog} when one opened mid-call.

From browser-harness 0.1.14 its own page_info() waits for <html> (helpers.PAGE_INFO_ROOT_WAIT_S); install() then only
adds the dialog fallback: the harness checks for a dialog, then evaluates, and an alert() that opens between the two
held the evaluate until CDP_TIMEOUT_S and raised "A JavaScript alert is open" instead of returning {dialog}.

new_tab(url) and goto_url(url) return when Page.navigate does: the new document has committed, but until its first bytes
are parsed it has no <html> element. browser-harness 0.1.13's page_info() reads document.documentElement.scrollWidth, so
the documented first example `new_tab(url); print(page_info())` failed about half the time on local Chromium with
"Cannot read properties of null (reading 'scrollWidth')" (every time on a server slow to send the body). This waits up
to ROOT_WAIT_S for <html>; a body later than that still raises the same error, and calling page_info() again retries.
"""

import functools
import time

ROOT_WAIT_S = 5.0
NO_ROOT = "of null (reading 'scroll"  # V8's TypeError for document.documentElement.scrollWidth/scrollHeight on null


def install() -> None:
	"""Replace browser_harness.helpers.page_info, before a namespace star-imports the helpers. Idempotent."""
	from browser_harness import helpers

	original = helpers.page_info
	if getattr(original, '__bu_waits_for_root__', False):
		return
	waits_itself = hasattr(helpers, 'PAGE_INFO_ROOT_WAIT_S')  # browser-harness >= 0.1.14 waits for <html> itself

	def open_dialog() -> dict | None:
		try:
			return helpers._send({'meta': 'pending_dialog'}).get('dialog')
		except Exception:  # - an older daemon, or none
			return None

	@functools.wraps(original)
	def page_info():
		# Retry page_info() itself, not a probe of our own: each try checks for a dialog first, so a page that opens an
		# alert() as it loads returns {dialog} instead of timing out on an evaluate the open dialog blocks. A dialog that
		# opens after that check and before the evaluate (CI, 12-09) failed the evaluate: still {dialog}.
		deadline = time.monotonic() + ROOT_WAIT_S
		while True:
			try:
				return original()
			except (RuntimeError, TimeoutError) as e:
				if dialog := open_dialog():
					return {'dialog': dialog}
				if waits_itself or NO_ROOT not in str(e) or time.monotonic() >= deadline:
					raise
			time.sleep(0.05)

	page_info.__bu_waits_for_root__ = True  # type: ignore[attr-defined]
	helpers.page_info = page_info
