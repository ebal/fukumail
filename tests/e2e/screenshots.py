"""Screenshots for the README, taken from the demo stack (scripts/screenshots.sh).

Runs in the Playwright image on FukuMail's own network namespace, so the app is
http://localhost:8780 (a secure context: the service worker and offline features run).
Writes PNGs to /out. ONLY=name,name takes just those.
"""
import os
import sys

from playwright.sync_api import sync_playwright

U = 'http://localhost:8780'
OUT = '/out'
ONLY = set(filter(None, os.environ.get('ONLY', '').split(',')))
LOCALE = {'locale': 'en-GB', 'timezone_id': 'Europe/Athens'}
H = {'X-FukuMail': '1'}
errors = []


def context(browser, phone=False, theme='light'):
    if phone:
        dev = {k: v for k, v in pw.devices['iPhone 14'].items() if k != 'default_browser_type'}
    else:
        dev = {'viewport': {'width': 1600, 'height': 1000}, 'device_scale_factor': 1.5}
    ctx = browser.new_context(**dev, **LOCALE)
    assert ctx.request.post(f'{U}/api/login', data={'email': 'me@example.com', 'password': 'pw'}).ok
    # Opening a message for a picture shouldn't mark it read for the next one.
    ctx.request.put(f'{U}/api/me/prefs', data={'theme': theme, 'mark_read': 'never'}, headers=H)
    page = ctx.new_page()
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('dialog', lambda d: d.accept())
    page.goto(f'{U}/app')
    page.wait_for_selector('#list li[data-key]')
    page.wait_for_timeout(1200)
    return ctx, page


def open_message(page, subject):
    page.locator('#list li[data-key]', has_text=subject).first.click()
    page.wait_for_selector('.msg-subject')
    page.wait_for_timeout(1500)


def open_view(page, view):
    if (page.locator('#nav').bounding_box() or {'x': -1})['x'] < 0:      # phones: the sidebar is a drawer
        page.locator('#drawer-btn').click()
        page.wait_for_timeout(500)
    page.locator(f'.nav-item[data-view="{view}"]').click()
    page.wait_for_timeout(1500)


def open_settings(page, tab):
    page.locator('#settings-btn').click()
    page.locator(f'[data-tab="{tab}"]').click()
    page.wait_for_timeout(1200)


def shot(page, name):
    page.mouse.move(1, 1)          # no hover effects or tooltips
    page.wait_for_timeout(400)
    page.screenshot(path=f'{OUT}/{name}.png')
    print('shot', name, flush=True)


def compose(page, phone=False):
    page.locator('#fab-compose' if phone else '#compose-btn').click()
    c = page.locator('.compose').last
    c.locator('input[aria-label="To"]').fill('Iris Mendel <iris@greenhouse.example>,')
    c.locator('input[aria-label="Subject"]').fill('Seeds for the south bed')
    # The formatted editor by default, the plain text box otherwise.
    c.locator('.ed-area:visible, textarea:visible').first.fill("Hi Iris,\n\nI ordered the yellow pear tomatoes and two kinds of beans. "
                                     "They arrive next week, just in time for Thursday.\n\nSam")
    page.wait_for_timeout(600)


# --- desktop -------------------------------------------------------------------------------

def inbox(b):
    ctx, page = context(b)
    open_message(page, 'Garden plans for spring')
    shot(page, 'inbox')
    ctx.close()


def dark(b):
    ctx, page = context(b, theme='tokyo-night')
    open_message(page, 'Q4 report and budget')
    shot(page, 'dark')
    ctx.close()


def composer(b):
    ctx, page = context(b)
    open_message(page, 'Garden plans for spring')
    compose(page)
    shot(page, 'compose')
    ctx.close()


def search(b):
    ctx, page = context(b)
    page.locator('[data-sp="build"]').click()
    page.wait_for_timeout(600)
    form = page.locator('.sp-form')
    form.get_by_placeholder('name or address').first.fill('jonas')
    form.get_by_label('Has attachment').check()
    form.locator('select').last.select_option(label='Work')
    page.wait_for_timeout(600)
    shot(page, 'search')
    ctx.close()


def attachments(b):
    ctx, page = context(b)
    open_message(page, "Photos from Sunday's hike")
    page.locator('.attachment', has_text='lake.png').click()
    page.wait_for_timeout(2000)
    shot(page, 'attachment-preview')
    ctx.close()


def phishing(b):
    ctx, page = context(b)
    open_message(page, 'Your account is limited')
    shot(page, 'phishing')
    ctx.close()


def newsletter(b):
    ctx, page = context(b)
    open_message(page, 'the 3-day sourdough')
    shot(page, 'newsletter')
    ctx.close()


def invitation(b):
    ctx, page = context(b)
    open_message(page, 'Team retro on Friday')
    shot(page, 'invitation')
    ctx.close()


def calendar(b):
    ctx, page = context(b)
    open_view(page, 'dav-calendar')
    page.locator('[data-dv="mode"][data-mode="workweek"]').click()
    page.wait_for_selector('.dv-ev')
    page.evaluate("(() => { const g = document.querySelector('.dv-week-scroll'); g.scrollTop = g.scrollHeight * 7 / 24; })()")
    page.wait_for_timeout(1000)
    shot(page, 'calendar')
    ctx.close()


def contacts(b):
    ctx, page = context(b)
    open_view(page, 'dav-contacts')
    page.locator('.dv-crow', has_text='Iris Mendel').click()
    page.wait_for_timeout(800)
    shot(page, 'contacts')
    ctx.close()


def feeds(b):
    ctx, page = context(b)
    open_view(page, 'feeds')
    page.locator('.fd-item', has_text='Self-hosting your mail').click()
    page.wait_for_timeout(1200)
    shot(page, 'feeds')
    ctx.close()


def later(b):
    ctx, page = context(b)
    open_view(page, 'later')
    shot(page, 'later')
    ctx.close()


def filters(b):
    ctx, page = context(b)
    open_settings(page, 'sieve-filters')
    # Opening a tab far down the list scrolls the dialog: start it at the top.
    page.wait_for_timeout(500)
    page.evaluate("for (const e of document.querySelectorAll('dialog, dialog *')) if (e.scrollTop) e.scrollTop = 0")
    shot(page, 'filters')
    ctx.close()


def tokens(b):
    ctx, page = context(b)
    for name, level, days in (('Homepage widget', 'counts', 90), ('Claude on my laptop', 'change', 30),
                              ('Weekly report', 'read', 7)):
        assert ctx.request.post(f'{U}/api/tokens', data={'name': name, 'access': level, 'days': days}, headers=H).ok
    open_settings(page, 'api')
    page.wait_for_selector('.tok-row')
    page.wait_for_timeout(500)
    page.evaluate("for (const e of document.querySelectorAll('dialog, dialog *')) if (e.scrollTop) e.scrollTop = 0")
    shot(page, 'tokens')
    ctx.close()


def trackers(b):
    ctx, page = context(b)
    open_view(page, 'tracker-stats')
    page.wait_for_selector('.ts-months')
    page.wait_for_timeout(800)
    page.evaluate("for (const e of document.querySelectorAll('#nav, #nav *')) if (e.scrollTop) e.scrollTop = 0")
    shot(page, 'trackers')
    ctx.close()


def screener(b):
    ctx, page = context(b)
    open_view(page, 'screener')
    page.wait_for_selector('.scr-card')
    page.wait_for_function("document.querySelectorAll('.scr-chips .scr-chip:not(.faint)').length >= 3")  # the sender checks
    page.evaluate("for (const e of document.querySelectorAll('#nav, #nav *')) if (e.scrollTop) e.scrollTop = 0")  # folders in view
    shot(page, 'screener')
    ctx.close()



def junk(b):
    ctx, page = context(b)
    open_view(page, 'junk-stats')
    if page.locator('[data-jk="scan"]').count():
        page.locator('[data-jk="scan"]').click()
    page.wait_for_selector('.jk-cards', timeout=90000)
    page.wait_for_function("!document.querySelector('.jk-progress')", timeout=90000)
    page.wait_for_timeout(800)
    page.evaluate("for (const e of document.querySelectorAll('#nav, #nav *')) if (e.scrollTop) e.scrollTop = 0")
    shot(page, 'junk')
    ctx.close()


# --- iPhone 14 ----------------------------------------------------------------------------

def phone(b):
    ctx, page = context(b, phone=True)
    shot(page, 'phone-inbox')
    open_message(page, 'Garden plans for spring')
    shot(page, 'phone-reader')
    page.goto(f'{U}/app')
    page.wait_for_selector('#list li[data-key]')
    page.wait_for_timeout(1000)
    open_view(page, 'dav-calendar')
    page.locator('[data-dv="mode"][data-mode="agenda"]').click()
    page.wait_for_selector('.dv-agenda-day')
    page.wait_for_timeout(1000)
    shot(page, 'phone-calendar')
    page.goto(f'{U}/app')
    page.wait_for_selector('#list li[data-key]')
    page.wait_for_timeout(1000)
    compose(page, phone=True)
    shot(page, 'phone-compose')
    ctx.close()


def phone_trackers(b):
    ctx, page = context(b, phone=True)
    open_view(page, 'tracker-stats')
    page.wait_for_selector('.ts-months')
    page.wait_for_timeout(800)
    shot(page, 'phone-trackers')
    ctx.close()


def phone_screener(b):
    ctx, page = context(b, phone=True)
    open_view(page, 'screener')
    page.wait_for_selector('.scr-card')
    page.wait_for_function("document.querySelectorAll('.scr-chips .scr-chip:not(.faint)').length >= 3")
    shot(page, 'phone-screener')
    ctx.close()


SHOTS = {'inbox': inbox, 'dark': dark, 'compose': composer, 'search': search, 'attachment-preview': attachments,
         'phishing': phishing, 'newsletter': newsletter, 'invitation': invitation, 'calendar': calendar,
         'contacts': contacts, 'feeds': feeds, 'later': later, 'filters': filters, 'tokens': tokens, 'junk': junk, 'screener': screener, 'trackers': trackers,
         'phone': phone, 'phone-screener': phone_screener, 'phone-trackers': phone_trackers}

with sync_playwright() as pw:
    browser = pw.chromium.launch()
    for name, fn in SHOTS.items():
        if not ONLY or name in ONLY:
            fn(browser)
    browser.close()

if errors:
    print('page errors:', *errors, sep='\n  ')
    sys.exit(1)
