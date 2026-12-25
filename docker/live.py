"""One disposable Browser Use profile per authenticated live connection."""

import asyncio
import contextlib
import json
import os
import sys
import time

from browser_use import Browser

ORIGIN = 'https://svp-international.qiwa.sa'
LOGIN = '/auth/login?role=labor'
WIDTH, HEIGHT = 1024, 768

# Only the operator can arm a login attempt. Never inspect a challenge frame,
# read credentials, submit OTPs, or confirm a booking or payment.
REVIEW = r"""/confirm (?:your )?(?:booking|appointment|reservation)|payment|(?:booking|reservation|appointment) (?:summary|review|confirmation)|pay now|review (?:your )?(?:appointment|booking|reservation)/i.test(document.body?.innerText || '')"""

ADVANCE = r"""(() => {
 if (REVIEW_PAGE) return 'review';
 const visible = el => el.getClientRects().length && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
 const controls = [...document.querySelectorAll('a,button,[role=button]')].filter(visible);
 const text = document.body?.innerText || '';
 if (/access denied|request blocked|verify you are human|checking your browser/i.test(text)) return 'manual';
 if ([...document.querySelectorAll('input[autocomplete=one-time-code],input[name*=otp i]')].some(visible) ||
     /one.time (password|code)|enter (the )?(otp|verification code)/i.test(text)) return 'otp';
 const login = [...document.querySelectorAll('input[type=password]')].some(visible);
 if (login && (!ALLOW_LOGIN || location.pathname !== '/auth/login')) return 'manual';
 const label = login ? /^(sign in|log in|login)$/i : /^(book (an? )?(exam|test|assessment)|exam booking|schedule (an? )?(exam|test))$/i;
 const matches = controls.filter(el => label.test(el.innerText.trim()) &&
   (!el.href || el.origin === location.origin) && el.target !== '_blank' &&
   (login || (!el.closest('form') && (el.matches('a[href]') || el.closest('nav,[role=navigation]')))));
 if (matches.length !== 1) return 'manual';
 matches[0].click();
 return login ? 'submitted' : 'booking';
})()""".replace('REVIEW_PAGE', REVIEW)


# Match only available, explicitly named options. Never guess a slot.
SELECT = r"""(wanted => {
 if (REVIEW_PAGE) return 'review';
 const norm = s => s.trim().replace(/\s+/g,' ').toLowerCase();
 if (document.querySelector('input[type=password],input[autocomplete=one-time-code]')) return 'manual';
 const choices = [...document.querySelectorAll('select')].filter(el =>
    !el.disabled && el.getClientRects().length && !el.multiple &&
    /cent(er|re)|exam|session|slot|date|time|location/i.test(
      [el.name,el.id,el.getAttribute('aria-label'),...[...el.labels].map(l=>l.innerText)].join(' ')));
 const options = choices.flatMap(el => [...el.options].filter(o =>
    !o.disabled && !o.hidden && o.value && norm(o.text)===norm(wanted)));
 if (options.length !== 1) return 'manual';
 const el = options[0].closest('select');
 el.selectedIndex = options[0].index;
 for (const name of ['input','change']) el.dispatchEvent(new Event(name,{bubbles:true}));
 return 'selected';
})""".replace('REVIEW_PAGE', REVIEW)


def apply(h, event):
	kind = event['kind']
	if kind == 'text':
		text = event['text']
		if isinstance(text, str) and 0 < len(text) <= 256:
			h.cdp('Input.insertText', text=text)
	elif kind == 'key':
		key = event['key']
		keys = {
			'Backspace': 8,
			'Tab': 9,
			'Enter': 13,
			'Escape': 27,
			'ArrowLeft': 37,
			'ArrowUp': 38,
			'ArrowRight': 39,
			'ArrowDown': 40,
			'Delete': 46,
		}
		if key in keys:
			for phase in ('keyDown', 'keyUp'):
				h.cdp(
					'Input.dispatchKeyEvent',
					type=phase,
					key=key,
					code=key,
					windowsVirtualKeyCode=keys[key],
					text='\r' if key == 'Enter' and phase == 'keyDown' else '',
				)
	elif kind in ('click', 'scroll'):
		x, y = int(event['x']), int(event['y'])
		if 0 <= x < WIDTH and 0 <= y < HEIGHT:
			if kind == 'scroll':
				h.cdp(
					'Input.dispatchMouseEvent',
					type='mouseWheel',
					x=x,
					y=y,
					deltaX=0,
					deltaY=max(-700, min(700, int(event['dy']))),
				)
			else:
				for phase in ('mousePressed', 'mouseReleased'):
					h.cdp('Input.dispatchMouseEvent', type=phase, x=x, y=y, button='left', clickCount=1)


async def run(origin=ORIGIN):
	browser = Browser('chromium', headless=True, allowed_domains=[origin])
	try:
		os.environ.update(await browser.start())
		from browser_harness import helpers as h

		if h.NAME != os.environ['BU_NAME']:
			raise RuntimeError('Browser isolation failed')
		h.new_tab(origin + LOGIN)
		h.cdp('Emulation.setDeviceMetricsOverride', width=WIDTH, height=HEIGHT, deviceScaleFactor=1, mobile=False)
		until = 0
		status = 'manual'
		for line in sys.stdin:
			events = json.loads(line)
			if h.js('location.origin') != origin:
				break
			if events:
				if status != 'waiting':
					until = 0
					status = 'manual'
				for event in events:
					if event['kind'] == 'afterOtp':
						# Only navigate the menu. The operator submits the code.
						until = time.monotonic() + 120
						status = 'waiting'
						break
					if event['kind'] == 'cancel':
						until, status = 0, 'manual'
						break
					if status == 'waiting' and event['kind'] in ('continue', 'select'):
						break
					if event['kind'] == 'select':
						choice = event['choice']
						if isinstance(choice, str) and 0 < len(choice.strip()) <= 120:
							status = h.js(SELECT + '(' + json.dumps(choice) + ')')
						break
					if event['kind'] == 'continue':
						status = h.js(ADVANCE.replace('ALLOW_LOGIN', 'true'))
						if status == 'submitted':
							until = time.monotonic() + 15
						break
					apply(h, event)
			elif until:
				if time.monotonic() >= until:
					until, status = 0, 'manual'
				else:
					next_step = h.js(ADVANCE.replace('ALLOW_LOGIN', 'false'))
					if next_step in ('booking', 'review') or (next_step == 'otp' and status != 'waiting'):
						until, status = 0, next_step
			image = h.cdp('Page.captureScreenshot', format='jpeg', quality=70)['data']
			if h.js('location.origin') != origin:
				break
			print(json.dumps({'image': image, 'status': status}), file=sys.__stdout__, flush=True)
	finally:
		await browser.stop()


if __name__ == '__main__':
	with contextlib.redirect_stdout(sys.stderr):
		asyncio.run(run())
