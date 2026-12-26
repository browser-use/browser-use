"""Render one public SVP page in a fresh Browser Use profile, without an LLM."""

import asyncio
import contextlib
import io
import json
import os
import sys
import time

from browser_use import Browser

ORIGIN = 'https://svp-international.qiwa.sa'
FORMS = {
	'login': '/auth/login?role=labor',
	'register': '/auth/register?role=labor',
}
MENU = {'result': 'Applicant Result', 'certificate': 'Certificate Verification'}

# Return only page signals. Never collect field values, cookies or page source.
PROBE = r"""(() => {
    const text = document.body?.innerText || '';
    const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible';
    const inputs = Array.from(document.querySelectorAll('input,select')).filter(visible);
    const widget = Array.from(document.querySelectorAll(
        '.g-recaptcha, iframe[title*="recaptcha" i], iframe[src*="/recaptcha/"]'
    )).some(el => visible(el) && !el.closest('.grecaptcha-badge') &&
        el.getBoundingClientRect().width > 0 && el.getBoundingClientRect().height > 0);
    return {
        origin: location.origin,
        route: location.pathname + location.search,
        blocked: /your request was blocked|access denied|request rejected|403 forbidden/i.test(text),
        challenge: widget || /verify (?:that )?you are (?:a )?human|checking your browser|just a moment\.\.\.|(?:complete|verify|solve) (?:the )?(?:re)?captcha|(?:re)?captcha (?:is )?required|i['’]m not a robot/i.test(text),
        password: inputs.some(el => el.type === 'password'),
        email: inputs.some(el => el.type === 'email' || /email/i.test(el.placeholder)),
        fields: inputs.length,
        login: /sign in|welcome back/i.test(text),
        register: /sign up|register|create (an? |your )?account/i.test(text),
        result: /applicant result/i.test(text),
        certificate: /certificate verification/i.test(text)
    }
})()"""


def ready(page, state):
	if page == 'login':
		return state['route'] == FORMS[page] and state['login'] and state['email'] and state['password']
	if page == 'register':
		return state['route'] == FORMS[page] and state['register'] and state['fields'] >= 2
	return state[page] and state['fields'] > 0 and not state['password']


def stop_reason(state, origin):
	if state['origin'] != origin:
		return 'unavailable'
	if state['blocked']:
		return 'blocked'
	if state['challenge']:
		return 'verification'
	return None


async def render(helpers, page, origin):
	helpers.new_tab(origin + FORMS.get(page, '/'))
	follow_menu = page in MENU
	deadline = time.monotonic() + 20
	while time.monotonic() < deadline:
		state = helpers.js(PROBE)
		if reason := stop_reason(state, origin):
			return {'status': reason}
		if follow_menu:
			# Qiwa owns these SPA routes. Follow only the named public control.
			clicked = helpers.js(
				"""(() => {
                const item = Array.from(document.querySelectorAll('a,button,[role="link"]'))
                    .find(el => el.getClientRects().length && el.innerText.trim().toLowerCase() === %s);
                if (!item || (item.href && item.origin !== location.origin) || item.target === '_blank')
                    return false;
                item.click();
                return true;
            })()"""
				% json.dumps(MENU[page].lower())
			)
			follow_menu = not clicked
		elif ready(page, state):
			preview = helpers.cdp('Page.captureScreenshot', format='jpeg', quality=72)['data']
			# A widget can mount after the form. Discard the preview if the
			# page changed or verification appeared during capture.
			after = helpers.js(PROBE)
			if reason := stop_reason(after, origin):
				return {'status': reason}
			if after['route'] == state['route'] and ready(page, after):
				return {'status': 'ready', 'preview': preview}
		await asyncio.sleep(0.25)
	return {'status': 'timeout'}


async def navigate(page, origin=ORIGIN):
	if page not in FORMS and page not in MENU:
		raise ValueError('Unknown page')
	browser = Browser(
		'chromium',
		headless=True,
		executable_path=os.getenv('QIWA_CHROMIUM'),
		allowed_domains=[origin],
	)
	try:
		env = await browser.start()
		os.environ.update(env)
		# The harness binds to the named browser when helpers are imported.
		from browser_harness import helpers

		if helpers.NAME != env['BU_NAME']:
			raise RuntimeError('Browser isolation failed')
		try:
			return await render(helpers, page, origin)
		except TimeoutError:
			return {'status': 'timeout'}
		except (OSError, RuntimeError):
			# A failed navigation is distinct from an installation failure.
			return {'status': 'unavailable'}
	finally:
		await browser.stop()


if __name__ == '__main__':
	with contextlib.redirect_stdout(io.StringIO()):
		result = asyncio.run(navigate(sys.argv[1]))
	print(json.dumps(result))
