"""Relay — every state the window has, measured rather than looked at.

    python app/main.py --ui-layout            all of it
    python app/main.py --ui-layout picker     one scene, by name

ui_check drives the app and writes down what it saw, leaving a person to
decide whether 141 recorded values are right. This asks a narrower question
that has an answer: is anything laid out wrong. It opens each sheet in turn,
runs uiaudit.js over whatever is on screen, and prints the faults - so a
clean run is four lines rather than ten kilobytes of JSON to read.

What it can find is in uiaudit.js. What it cannot is whether the design is
any good, so the pictures go to .state\\ui-layout\\ beside the report and are
worth opening when something reads oddly.

Adding a scene is the point: a new sheet nobody audits is a new sheet that
drifts. One entry in SCENES, `enter` to get there and `leave` to put it back,
and the settings screens do not even need that - they are read off the menu
at runtime, so a screen added there is audited the day it appears.
"""

import json
import os
import sys
import time

import paths
import uishot

OUT = os.path.join(paths.STATE_DIR, 'ui-layout')

# Long enough for a sheet's opening animation (167ms) and the paint after it.
# The list is drawn from data already in hand, so this is about the frame
# rather than the network - except where a scene says otherwise.
SETTLE = 0.45


class Page:
    """The window, with the two rules that drive it written into the API.

    `do` is for anything that opens a dialog and `ask` is for reading a
    value back, and they are never the same call: showModal() inside a
    synchronous evaluate_js whose result is waited on deadlocks WebView2's
    message loop, and the window simply never comes back. The `;null` is
    what makes that explicit at every call site rather than a thing you have
    to remember.
    """

    def __init__(self, window):
        self.w = window

    def do(self, code, wait=SETTLE):
        self.w.evaluate_js(code + ';null')
        time.sleep(wait)

    def ask(self, code):
        return self.w.evaluate_js(code)

    def click(self, sel, wait=SETTLE):
        self.do(f"(document.querySelector({sel!r})||{{click(){{}}}}).click()",
                wait)


# ---------------------------------------------------------------------------
# The states. Each is (name, enter, leave); either may be None.
#
# Nothing here connects. The look of a connected window is set on the page -
# opening a real tunnel to take a photograph would move the person's system
# proxy, and a check has no business doing that.
# ---------------------------------------------------------------------------

def _idle(p):
    p.do("state.mode = 'off'; render();"
         "setStatus('DISCONNECTED', 'off', '', '')")


def _busy(p):
    p.do("document.getElementById('act').dataset.mode = 'busy';"
         "setStatus('CONNECTING', 'busy', 'Frankfurt, Germany', '')")


def _connected(p):
    p.do("document.getElementById('act').dataset.mode = 'on';"
         "document.getElementById('hero').dataset.state = 'on';"
         "document.getElementById('swap').dataset.state = 'on';"
         "document.getElementById('card').dataset.state = 'on';"
         "setStatus('CONNECTED', 'on', 'Frankfurt, Germany"
         "<span class=\"status__clock mono\" id=\"statusClock\">1:02:33</span>',"
         "          '146.70.160.237:1443');"
         "document.getElementById('exitIp').textContent = '146.70.160.237';"
         "document.getElementById('exitPlace').textContent = 'Frankfurt, DE'")


def _crowded(p):
    """The same window with the longest text it will ever hold.

    Layout that is fine on 'Germany' and broken on the real name of a place
    is the common case, and the only way to see it is to put the long name
    in. These are real: the countries list has every one of them.
    """
    p.do("document.getElementById('act').dataset.mode = 'on';"
         "setStatus('CONNECTED', 'on',"
         "          'South Georgia and the South Sandwich Islands',"
         "          'de-fra-v046.prod.surfshark.com:1443');"
         "document.getElementById('pickLabel').textContent ="
         "  'United Kingdom of Great Britain and Northern Ireland';"
         "document.getElementById('realPlace').textContent ="
         "  'Saint Helena, Ascension and Tristan da Cunha';"
         "document.getElementById('exitPlace').textContent ="
         "  'Bandar Seri Begawan, Brunei Darussalam';"
         "document.getElementById('realIp').textContent = '203.0.113.199';"
         "document.getElementById('exitIp').textContent = '198.51.100.242'")


def _failed(p):
    """The window after a connection that could not be made.

    The failure hint is the longest run of text the main window ever shows -
    longer than any status line, and it arrives under a card that is already
    full - and until this scene existed nothing had ever measured it. The
    port-taken one is the longest of them, so it is the one asked.
    """
    p.do("window.onFailed({kind: 'port-taken', port: 8877,"
         " detail: 'cannot listen on 127.0.0.1:8877'})")


def _details(p):
    p.click('#more')


def _picker(p):
    p.click('#pick', 0.8)


def _states(p):
    """The list with every state a country row can be in, whatever this
    copy's own tests found.

    The scenes above read the results this copy has, and those go stale: a
    failure is forgotten after a week, and when they all had been, no row
    said "Blocked here" and the check measured none - the line that had been
    cut off twice was simply not on screen. So the first rows are given
    states here: blocked by the line, turned away for the account (one
    provider and two), partly answering.
    """
    p.do("""(() => {
      const say = [
        { tested: 'all', ok: 0, refused: 0 },
        { tested: 'all', ok: 0, refused: 'all' },
        { tested: 'all', ok: 0, refused: 'all', both: true },
        { tested: 1, ok: 0, refused: 0 },
      ];
      state.countries.slice(0, say.length).forEach((c, i) => {
        const s = say[i];
        if (s.both) c.by = { surfshark: Math.ceil(c.count / 2) || 1,
                             windscribe: Math.floor(c.count / 2) || 1 };
        c.tested = s.tested === 'all' ? c.count : s.tested;
        c.ok = s.ok;
        c.refused = s.refused === 'all' ? c.tested : s.refused;
        c.ping = null;
      });
      document.getElementById('list').dataset.key = '';
      drawList('');
      window.__states = state.countries.slice(0, say.length).map((c) => c.name);
    })()""", 0.5)
    # A country nothing answers sorts to the bottom, so that is where they
    # are: brought into view, a few rows at a time as the list builds them.
    for _ in range(20):
        if p.ask("""(() => {
          const rows = [...document.querySelectorAll('#list .group > .row')];
          const hit = rows.find((r) => (window.__states || []).includes(
            (r.querySelector('.row__name') || {}).textContent));
          if (!hit) { const l = document.getElementById('list');
                      l.scrollTop = l.scrollHeight; return false; }
          hit.scrollIntoView({ block: 'start' });
          return true;
        })()"""):
            break
        time.sleep(0.25)
    time.sleep(0.4)


def _landing(p):
    """Testing servers part-way: three countries from the bottom of the list
    have answered, and each has come up to the top with its time in front of
    its line, the latest first. Fed to the page rather than run - the demo's
    pings land in half a second, which is no moment to photograph - with
    the same events the engine sends."""
    for _ in range(20):
        if (p.ask("document.querySelectorAll('#list .group').length") or 0) >= 12:
            break
        time.sleep(0.15)
    p.do("""(() => {
      window.__sortWas = state.sortBy;
      document.getElementById('list').scrollTop = 0;
      const codes = [...document.querySelectorAll('#list .group > .row')]
        .map((r) => r.dataset.code).filter((c) => c && c !== 'auto');
      window.__landing = codes.slice(-3).reverse();
      state.testing = 'quick';
      state.landed = [];
      paintTesting(); paintQuick();
    })()""", 0.1)
    for i, ms in enumerate((212, 64, 131)):
        p.do(f"""window.onReach({{ phase: 'pinging', done: {i + 1}, total: 16,
          file: 'demo-{i}.ovpn', country: window.__landing[{i}],
          result: {{ ok: null, ms: {ms} }} }})""", 0.55)
    time.sleep(0.4)


def _landed(p):
    """And the run over: the list slides into fastest first and the sort
    turns to Ping by itself. Times are given to a few countries so the order
    has something to say."""
    _landing(p)
    p.do("""(() => {
      const times = { [window.__landing[0]]: 212, [window.__landing[1]]: 64,
                      [window.__landing[2]]: 131 };
      const countries = state.countries.map((c) => Object.assign({}, c,
        times[c.code] ? { tested: 1, ok: 1, ping: times[c.code] } : {}));
      window.onReachDone({ ok: true, code: 'quick', answered: 3, tested: 16,
                           refused: 0, countries });
    })()""", 1.2)


def _unlanded(p):
    p.do("""(() => {
      state.landed = null; state.testing = null;
      state.sortBy = window.__sortWas || 'ping';
      window.pywebview.api.setSort(state.sortBy);
      paintSort(); paintTesting(); paintQuick();
      document.getElementById('list').dataset.key = ''; drawList('');
    })()""", 0.3)
    _shut_picker(p)


def _providers_changed(p):
    """A country's servers opened, then one of its two providers switched
    off in Accounts. The servers shown when it is opened again have to be
    the remaining provider's: they were the old set's, cached, until a
    search happened to redraw the list. Said on the console as well as
    photographed, since a picture of the right list looks like the wrong."""
    for _ in range(20):
        if (p.ask("document.querySelectorAll('#list .group').length") or 0) >= 12:
            break
        time.sleep(0.15)
    p.do("""(async () => {
      const both = state.countries.find((c) => Object.keys(c.by || {}).length > 1
                                        && (c.cityList || []).length <= 1);
      window.__prov = { code: both && both.code,
        // What Accounts has ticked now, to put back after: the boxes, since
        // state.providers is empty until Accounts has been opened once.
        was: PROVIDER_KEYS.filter((k) => {
          const b = document.getElementById('use' + k[0].toUpperCase() + k.slice(1));
          return b && !b.disabled && (b.checked || !(state.providers || []).length);
        }) };
      if (!both) return;
      await toggleExits(both.code, document.querySelector(`#list .group > .row[data-code="${both.code}"]`));
      const off = Object.keys(both.by)[0];
      window.__prov.off = off;
      window.__prov.before = [...new Set([...document.querySelectorAll('.exits .exit .row__tag')]
        .map((t) => t.dataset.provider))];
      const keep = Object.keys(both.by).filter((k) => k !== off);
      for (const k of PROVIDER_KEYS) {
        const b = document.getElementById('use' + k[0].toUpperCase() + k.slice(1));
        if (b) b.checked = keep.includes(k);
      }
      try { await commitUse(); } catch (e) { window.__prov.error = String(e); }
      await toggleExits(both.code, document.querySelector(`#list .group > .row[data-code="${both.code}"]`));
      window.__prov.shown = [...new Set([...document.querySelectorAll('.exits .exit .row__tag')]
        .map((t) => t.dataset.provider))];
      window.__prov.done = true;
    })()""", 0.5)
    for _ in range(40):
        if p.ask("!!(window.__prov && (window.__prov.done || !window.__prov.code))"):
            break
        time.sleep(0.25)
    got = p.ask("JSON.stringify(window.__prov || {})")
    _out(f'  providers-changed      {got}')


def _providers_back(p):
    p.do("""(async () => {
      const was = (window.__prov || {}).was || [];
      for (const k of PROVIDER_KEYS) {
        const b = document.getElementById('use' + k[0].toUpperCase() + k.slice(1));
        if (b) b.checked = was.includes(k);
      }
      if (was.length) await commitUse();
    })()""", 1.5)
    _shut_picker(p)


def _shut_picker(p):
    p.do("document.getElementById('picker').close()")


def _search(p):
    p.do("document.getElementById('search').value = 'net'; drawList('net')")


def _unsearch(p):
    p.do("document.getElementById('search').value = ''; drawList('')")


def _scrolled(p):
    """The list, part-way down.

    Worth its own scene because the audit only measures what is on screen,
    and `content-visibility: auto` means the rows below the fold are not
    laid out at all until they are scrolled to. Auditing only the top of the
    list is auditing the six rows that were never in doubt - and the rows a
    person actually complains about are the ones they had to scroll to.
    """
    # The list is built a screenful at a time, so scrolling the instant the
    # sheet opens scrolls an empty box and the scene measures nothing while
    # reporting itself clean. Wait for rows, then move.
    for _ in range(20):
        if (p.ask("document.querySelectorAll('#list .row').length") or 0) > 20:
            break
        time.sleep(0.15)
    p.do("(() => { const l = document.getElementById('list');"
         " l.scrollTop = Math.round(l.scrollHeight / 3); })()", 0.9)


def _unscroll(p):
    p.do("document.getElementById('list').scrollTop = 0")


def _exits(p):
    p.do("(() => { const m = document.querySelector('[data-exits]');"
         " if (m) m.click(); })()", 1.2)


def _sorted(p):
    """The sort strip on a choice that has no data behind it.

    One of the two sorts reads a figure the list may not have - nothing has
    a time until a test is run, and only some providers say how loaded a
    server is - so pressing them puts the note underneath into a sentence
    the other states never show. It is also the only state where the lit
    backing under the icons is anywhere but its resting place, which is the
    part that was broken: it was measured at zero width and stayed there.
    """
    for _ in range(20):
        if (p.ask("document.querySelectorAll('#list .row').length") or 0) > 20:
            break
        time.sleep(0.15)
    p.do("document.querySelector('#sortBy [data-sort=\"load\"]').click()", 0.7)


def _unsorted(p):
    p.do("document.querySelector('#sortBy [data-sort=\"name\"]').click()", 0.5)


def _prefs(p):
    p.click('#settings', 1.0)


def _shut_prefs(p):
    p.do("document.getElementById('prefs').close()")




def _prefs_working(p):
    """The settings sheet with something in flight.

    Its own state because it is one: a button that is turning, a note with
    the light passing along it, a pill saying it does not know yet, and the
    floor running amber behind all of it. Nothing about that layout is
    implied by the resting screen, and a busy state nobody photographs is a
    busy state that drifts.

    Driven through the page's own busy() and said() rather than by setting
    the attributes by hand, so that a scene which stops matching the app
    fails here instead of quietly photographing something the app can no
    longer produce.
    """
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="servers"]', 0.5)
    p.do("busy(document.getElementById('pinGo'), true);"
         "said(document.getElementById('pinSaid'),"
         "     'Looking the names up over DoH…', 'work')", 0.5)


def _shut_prefs_working(p):
    p.do("busy(document.getElementById('pinGo'), false);"
         "said(document.getElementById('pinSaid'), '');"
         "showScreen(null);"
         "document.getElementById('prefs').close()")


def _first(dlg):
    def enter(p):
        p.do(f"document.getElementById('{dlg}').showModal()", 2.6)

    def leave(p):
        p.do(f"document.getElementById('{dlg}').close()")
    return enter, leave


def _setup_failed(p):
    # Drawn through the sheet's own functions, but not setupFail(), which
    # would also write a setup failure to the person's log.
    p.do("document.getElementById('setupDlg').showModal()", 1.2)
    p.do("setupAt('servers','done'); setupAt('pinning','fail');"
         "document.getElementById('setupWhyCap').textContent='WHAT WENT WRONG';"
         "document.getElementById('setupError').textContent='Surfshark\\'s server "
         "list came back, but none of the 1,184 servers could be looked up. The "
         "line may be blocking DNS over HTTPS.';"
         "document.getElementById('setupWhyKeep').hidden=true;"
         "setupEnd('bad')", 0.8)


def _setup_proxy(p):
    p.do("document.getElementById('setupDlg').showModal()", 1.2)
    p.do("setupAt('servers','done'); setupProxyDown('127.0.0.1:10809')", 0.8)


def _setup_unfail(p):
    p.do("setupWorking(); setupAt('servers','todo'); setupAt('pinning','todo');"
         "document.getElementById('setupDlg').close()")


_RELAY_ON = ("relay.info={hasKey:true,on:true,host:'46.29.34.53',transport:'ss',"
             "port:8389,keyHead:'relay://eyJ2IjoxLCJob3N0IjoiNDYuMjkuMzQu',"
             "hasClient:true,carrying:false};relayPaintChip()")


def _log(p):
    p.click('#logOpen', 0.6)


def _shut_log(p):
    p.do("document.getElementById('log').close()")


def _dead_mark(p):
    """The header with the count on it.

    Its own state because the mark is only ever there on a bad day, and a
    thing nobody photographs is a thing that drifts. Three digits rather than
    one: the count sits outside the button's box and has to be able to grow
    without moving anything in the bar.
    """
    p.do("(() => { const b = document.getElementById('dropOpen');"
         " b.hidden = false; b.dataset.n = '151'; })()", 0.5)


def _no_dead_mark(p):
    p.do("(() => { const b = document.getElementById('dropOpen');"
         " b.hidden = true; b.dataset.n = '0'; })()")


def _source(p):
    """The pools to connect out of, opened off the head of the list.

    Reached through the picker, because that is where it lives - the line it
    hangs off is the one counting the list, and there is no list without the
    picker open.
    """
    _picker(p)
    p.click('#sourcePick', 0.8)


def _shut_source(p):
    p.do("document.getElementById('srcDlg').close()")
    _shut_picker(p)


def _dropped(p):
    """The set-aside sheet, with a folder ticked and rows under it.

    Stubbed rather than reached, for the reason the skill gives: the
    assertion is about the page. It is also the only way to have this state
    at all on a copy where everything answers - the sheet is empty then, and
    the part that can be laid out wrong is the list of rows, which only
    exists when something has failed. So a plausible answer is handed to it:
    two folders, a long place name, a long reason, and a count wide enough to
    make a column out of.

    Ticked on purpose. Unticked, the list is one sentence where the rows go.
    """
    p.do("""(() => {
      window.pywebview.api.deadExits = async () => ({
        ok: true,
        folders: [
          { path: 'C:/x/pinned', label: 'pinned', tag: 'pinned', count: 131 },
          { path: 'C:/x/success', label: 'success', tag: 'success', count: 20 },
        ],
        exits: [
          { file: 'a.ovpn', folder: 'C:/x/pinned', tag: 'pinned',
            country: 'ru', city: 'Saint Petersburg', provider: 'windscribe',
            ip: '146.70.253.162', at: Math.floor(Date.now() / 1000) - 5400,
            why: 'filtered here - TCP answers, TLS gets nothing back' },
          { file: 'b.ovpn', folder: 'C:/x/pinned', tag: 'pinned',
            country: 'kr', city: 'Seoul', provider: 'surfshark',
            ip: '61.97.243.105', at: Math.floor(Date.now() / 1000) - 5400,
            why: 'timed out' },
          { file: 'c.ovpn', folder: 'C:/x/pinned', tag: 'pinned',
            country: 'br', city: 'Sao Paulo', provider: 'windscribe',
            ip: '188.95.54.55', at: Math.floor(Date.now() / 1000) - 5400,
            why: 'no proxy for this account' },
        ],
        dead: 151, shelved: [], aside: 0,
      });
    })()""")
    p.do("(() => { const b = document.getElementById('dropOpen');"
         " b.hidden = false; b.dataset.n = '151'; })()")
    p.click('#dropOpen', 1.2)
    p.do("(() => { const c = document.querySelector('#dropFolders .chip');"
         " if (c) c.click(); })()", 0.5)


def _shut_dropped(p):
    p.do("document.getElementById('dropDlg').close()")


def _whats_new(p):
    """The window shown once after an update, with two releases in it - the
    longer of the two cases a copy that skipped a version reads."""
    p.do("""(() => {
      window.pywebview.api.__real_whatsNew = window.pywebview.api.whatsNew;
      window.pywebview.api.whatsNew = async () => ({ ok: true, version: '0.4.0', entries: [
        { version: '0.4.0', date: '2026-12-16', items: [
          'Timing the servers no longer signs in to anything. It opens a secure connection to each one and measures it, so it cannot count against an account.',
          'NordVPN: pick how many servers per city to keep - 3, 10 or all of them.',
          'Updating from About now updates in place and restarts Relay.'] },
        { version: '0.3.62', date: '2026-12-12', items: [
          'NordVPN sign-in page goes through Relay.'] }] });
      showWhatsNew(false);
    })()""", 1.0)


def _shut_whats_new(p):
    p.do("""(() => { document.getElementById('newsDlg').close();
      window.pywebview.api.whatsNew = window.pywebview.api.__real_whatsNew; })()""")


def _captcha_2fa(p):
    """Windscribe's puzzle for an account with two-factor on: the code
    field above the picture, the piece over the gap.

    The pictures are drawn here rather than fetched - the real ones come
    from a sign-in, which costs an attempt on somebody's account - at the
    shape theirs are: a 280-wide background and a piece about a fifth of it.
    Shown through the page's own wsShowCaptcha, so a dialog that stops
    matching the app fails here rather than being photographed as it was.
    """
    p.do("""(() => {
      const draw = (w, h, fill) => {
        const c = document.createElement('canvas');
        c.width = w; c.height = h;
        const g = c.getContext('2d');
        g.fillStyle = fill; g.fillRect(0, 0, w, h);
        return c.toDataURL('image/png').split(',')[1];
      };
      ws.need2fa = true;
      ws.token = 'ui-layout';
      wsShowCaptcha({kind: 'slider', background: draw(280, 160, '#3a5f7a'),
                     slider: draw(56, 56, '#d9c27a'), top: 40});
    })()""", 1.0)


def _shut_captcha_2fa(p):
    p.do("wsHideCaptcha(); ws.need2fa = false;")


def _accounts_plan(p):
    """The Accounts screen with Windscribe rows that say what they are
    allowed: a Pro one, a free one partway through its month, and a free one
    past it, whose second line is the longest thing a row can carry.

    Stubbed rows, painted by the page's own acctPaint: the demo's accounts
    were never told a plan, and this is about the row, not the roster.
    """
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="accounts"]', 0.6)
    p.do("""(() => {
      const gb = 1024 ** 3;
      acct.rows = [
        {id: 'a1', provider: 'surfshark', providerName: 'Surfshark',
         label: 'Surfshark', username: 'svc-user', active: true,
         hasPassword: true, signedIn: true, health: null},
        {id: 'w1', provider: 'windscribe', providerName: 'Windscribe',
         label: 'Pro account', username: 'someone', active: false,
         hasPassword: true, signedIn: true, health: null,
         plan: {premium: true, status: 1}, usage: 'Pro', limit: null},
        {id: 'w2', provider: 'windscribe', providerName: 'Windscribe',
         label: 'Free, partway', username: 'free-one', active: false,
         hasPassword: true, signedIn: true, health: null,
         plan: {premium: false, status: 1, used: 3.2 * gb, max: 10 * gb},
         usage: 'Free · 3.2 of 10 GB used', limit: null},
        {id: 'w3', provider: 'windscribe', providerName: 'Windscribe',
         label: 'Free, used up', username: 'free-two', active: true,
         hasPassword: true, signedIn: true,
         health: {state: 'refused', at: Math.floor(Date.now() / 1000) - 120},
         plan: {premium: false, status: 2, used: 10 * gb, max: 10 * gb},
         usage: 'Free · 10 of 10 GB used',
         limit: 'This Windscribe account has used up its free data for the '
           + 'month - 10 of 10 GB, so every server turns it away until it '
           + 'resets on 20 Dec 2026. Use another account, or upgrade it to Pro.'},
      ];
      acctPaint();
      // The rows are on Windscribe's own page, one in from the list.
      showScreen('windscribe');
    })()""", 0.8)


def _testing_running(p):
    """Testing servers part way through, on the pill in the country list."""
    _picker(p)
    p.do("state.testing = 'quick'; state.quickShort = '1,204/2,141'; state.quickP = 0.7; paintQuick();"
         "said(document.getElementById('reachSaid'), 'Handshake 1,204 of 2,141…');", 0.9)


def _testing_done(p):
    """The end of the run: a tick and what it found, for a moment."""
    _picker(p)
    p.do("state.quickAt = Date.now() / 1000; finishQuick(true, '1,529 alive');", 1.0)


def _testing_tip(p):
    """The note on the pill. The real one shows after the pointer rests on
    it; a scene has no pointer, so it is shown the way the stylesheet would."""
    _picker(p)
    p.do("const t = document.getElementById('quickTip');"
         "t.style.opacity = '1'; t.style.transform = 'none';", 0.5)


def _shut_testing(p):
    p.do("clearTimeout(state.quickTick); state.testing = null; state.quickResult = '';"
         "const t = document.getElementById('quickTip'); t.style.opacity = ''; t.style.transform = '';"
         "document.getElementById('quickRun').dataset.phase = '';"
         "said(document.getElementById('reachSaid'), ''); paintQuick();"
         "document.getElementById('picker').close()", 0.4)


def _shut_accounts_plan(p):
    p.do("acctRefresh(); showScreen(null);"
         "document.getElementById('prefs').close()", 0.4)



def _accounts_nordvpn(p):
    """NordVPN's own page with an account on it: the third card, and the
    one whose servers arrive pinned, so its Pin row is not there. A stubbed
    row, painted by the page's own acctPaint - a real one costs a sign-in."""
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="accounts"]', 0.6)
    p.do("""(() => {
      acct.rows = [
        {id: 'n1', provider: 'nordvpn', providerName: 'NordVPN',
         label: 'someone@example.com', username: 'someone@example.com',
         active: true, hasPassword: false, signedIn: true, health: null},
      ];
      acctPaint();
      showScreen('nordvpn');
    })()""", 0.8)


def _accounts_surfshark(p):
    """Surfshark's own page with an account on it: Addresses per server, the
    stepper Get servers reads (app/quickpin.py), above Get and Pin. A stubbed
    row, painted by the page's own acctPaint, as Nord's."""
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="accounts"]', 0.6)
    p.do("""(() => {
      acct.rows = [
        {id: 's1', provider: 'surfshark', providerName: 'Surfshark',
         label: 'Surfshark', username: 'demo-alpha',
         active: true, hasPassword: true, signedIn: true, health: null},
      ];
      acctPaint();
      showScreen('surfshark');
    })()""", 0.8)


def _accounts_firefox(p):
    """Firefox VPN's own page with an account on it. Its servers arrive pinned
    like NordVPN's, and there is no per-city choice: Mozilla lists one a
    country. A stubbed row, as Nord's - a real one costs a sign-in."""
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="accounts"]', 0.6)
    p.do("""(() => {
      acct.rows = [
        {id: 'f1', provider: 'firefox', providerName: 'Firefox VPN',
         label: 'someone@example.com', username: 'someone@example.com',
         active: true, hasPassword: false, signedIn: true, health: null},
      ];
      acctPaint();
      showScreen('firefox');
    })()""", 0.8)


def _add_picker(p):
    """Add account: one row per provider, four of them now."""
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="accounts"]', 0.6)
    p.do("showScreen('addprov')", 0.6)


def _add_nordvpn(p):
    """The add sheet for NordVPN: no username or password of ours - the
    login is NordVPN's own page - so only the name and the one button.
    Opened in its own call: showModal and a read in one would deadlock."""
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="accounts"]', 0.6)
    p.do("acctSetProvider('nordvpn'); acctShowForm(true)", 0.8)


def _add_firefox(p):
    """The add sheet for Firefox VPN: no fields of ours, the login is
    Mozilla's own page. Opened in its own call: showModal and a read in one
    would deadlock."""
    p.click('#settings', 1.0)
    p.click('.menu__row[data-goto="accounts"]', 0.6)
    p.do("acctSetProvider('firefox'); acctShowForm(true)", 0.8)


def _shut_add_nordvpn(p):
    p.do("acctShowForm(false); showScreen(null);"
         "document.getElementById('prefs').close()", 0.4)

def _orb_lost(p):
    """The GPU going away under a running orb, as a driver reset does: the
    still image is meant to take the canvas's place, not Chromium's white box.
    Last in the list, because nothing puts the canvas back."""
    p.do("""(() => {
      const c = document.getElementById('orbCanvas');
      const gl = c && c.getContext('webgl2');
      const lose = gl && gl.getExtension('WEBGL_lose_context');
      if (lose) lose.loseContext();
    })()""", 0.8)
    _out('  orb-lost               ' + str(p.ask(
        "JSON.stringify({canvas: !!document.getElementById('orbCanvas'),"
        " gap: !!document.querySelector('#hero .orb-none')})")))


# Export and Multi connection with a relay key saved: the route strip and
# the per-port mark only exist then, and a test copy has no key. The
# backend's answers are wrapped rather than replaced, so the servers are the
# real list; the ports are made up from its first three rows.
_RELAY_STUB = """(() => {
  const api = window.pywebview.api;
  window.__relayStub = { exportList: api.exportList, multiList: api.multiList,
                         multiStatus: api.multiStatus };
  const relay = { hasKey: true, host: '46.29.34.53', ss: %s, on: true };
  let slots = null;
  const fake = (rows) => {
    if (slots) return slots;
    const f = rows.slice(0, 3).map((r) => r.file);
    slots = [
      { file: f[0], port: 9101, known: true, relay: true, state: 'on',
        traffic: { downRate: 4200000, upRate: 380000 } },
      { file: f[1] || f[0], port: 9102, known: true, relay: false, state: 'off' },
      { file: f[2] || f[0], port: 9103, known: true, relay: true, state: 'failed',
        error: 'Your relay did not come up: it did not answer on 443.' },
    ];
    return slots;
  };
  api.exportList = async () => ({ ...(await window.__relayStub.exportList()), relay });
  api.multiList = async () => {
    const r = await window.__relayStub.multiList();
    return { ...r, relay, slots: fake(r.rows || []) };
  };
  api.multiStatus = async () => ({ ok: true, slots: slots || [] });
})()"""
_RELAY_UNSTUB = ("(() => { const api = window.pywebview.api, o = window.__relayStub;"
                 " if (o) Object.assign(api, o); delete window.__relayStub; })()")


def _relay_screen(slug, ss=True):
    def enter(p):
        _prefs(p)
        p.do(_RELAY_STUB % ('true' if ss else 'false'), 0.2)
        p.click(f'.menu__row[data-goto="{slug}"]', 1.6)
        if slug == 'export':
            # The strip sits under the server list, below the fold.
            p.do("document.getElementById('xpVia').scrollIntoView({block: 'center'})", 0.4)

    def leave(p):
        p.do(_RELAY_UNSTUB, 0.1)
        p.click('#prefsBack', 0.4)
        _shut_prefs(p)
    return enter, leave


SCENES = [
    ('main', None, None),
    ('main-dead', _dead_mark, _no_dead_mark),
    ('main-busy', _busy, _idle),
    ('main-on', _connected, _idle),
    ('main-on-details', lambda p: (_connected(p), _details(p)),
     lambda p: (_details(p), _idle(p))),
    # Left dirty on purpose: the next scene reloads the page, and the long
    # names are worth having in the picture this one leaves behind.
    ('main-failed', _failed, _idle),
    ('main-crowded', _crowded, None),
    ('picker', _picker, _shut_picker),
    ('picker-search', lambda p: (_picker(p), _search(p)),
     lambda p: (_unsearch(p), _shut_picker(p))),
    ('picker-scrolled', lambda p: (_picker(p), _scrolled(p)),
     lambda p: (_unscroll(p), _shut_picker(p))),
    ('picker-exits', lambda p: (_picker(p), _exits(p)), _shut_picker),
    ('picker-states', lambda p: (_picker(p), _states(p)), _shut_picker),
    ('picker-sorted', lambda p: (_picker(p), _sorted(p)),
     lambda p: (_unsorted(p), _shut_picker(p))),
    ('picker-providers', lambda p: (_picker(p), _providers_changed(p)), _providers_back),
    ('picker-landing', lambda p: (_picker(p), _landing(p)), _unlanded),
    ('picker-landed', lambda p: (_picker(p), _landed(p)), _unlanded),
    ('prefs', _prefs, _shut_prefs),
    ('prefs-working', _prefs_working, _shut_prefs_working),
    ('log', _log, _shut_log),
    ('ask-close', lambda p: p.do("askClose()", 0.6),
     lambda p: p.do("document.getElementById('askClose').close()")),
    # The light theme is the one that turns colours over rather than
    # tinting them, so it is the one that can lose a word against its page.
    ('main-white', lambda p: p.do("applyTheme('white'); window.pywebview.api.setTheme('white')", 0.6),
     lambda p: p.do("applyTheme('midnight'); window.pywebview.api.setTheme('midnight')", 0.4)),
    ('main-on-white', lambda p: (p.do("applyTheme('white'); window.pywebview.api.setTheme('white')", 0.4), _connected(p)),
     lambda p: (_idle(p), p.do("applyTheme('midnight'); window.pywebview.api.setTheme('midnight')", 0.4))),
    ('prefs-white', lambda p: (p.do("applyTheme('white'); window.pywebview.api.setTheme('white')", 0.4), _prefs(p)),
     lambda p: (_shut_prefs(p), p.do("applyTheme('midnight'); window.pywebview.api.setTheme('midnight')", 0.4))),
    ('intro', lambda p: p.do("runIntro()", 2.6),
     lambda p: p.do("document.getElementById('introDlg').close()")),
    ('intro-test', lambda p: (p.do("runIntro()", 1.6),
                              [p.click('#introNext', 0.5) for _ in range(3)]),
     lambda p: p.do("document.getElementById('introDlg').close()")),
    ('welcome', *_first('welcomeDlg')),
    ('setup', *_first('setupDlg')),
    ('setup-failed', _setup_failed, _setup_unfail),
    ('setup-proxy', _setup_proxy, _setup_unfail),
    ('main-relay-on', lambda p: p.do(_RELAY_ON, 0.6), lambda p: p.do('relayRefresh()', 0.4)),
    ('picker-relay-on', lambda p: (p.do(_RELAY_ON, 0.4), _picker(p)),
     lambda p: (_shut_picker(p), p.do('relayRefresh()', 0.4))),
    ('relay-sheet', lambda p: p.do('relaySheet(true)', 0.8),
     lambda p: p.do("document.getElementById('relayDlg').close()")),
    ('main-proxy-ask', lambda p: p.do("proxyAsk(document.getElementById('act'),"
                                      "'127.0.0.1:10809','Connect',()=>0,()=>0)", 0.6),
     lambda p: p.do('proxyAskGone()')),
    ('source', _source, _shut_source),
    ('dropped', _dropped, _shut_dropped),
    ('whats-new', _whats_new, _shut_whats_new),
    ('captcha-2fa', _captcha_2fa, _shut_captcha_2fa),
    ('accounts-plan', _accounts_plan, _shut_accounts_plan),
    ('testing-running', _testing_running, _shut_testing),
    ('testing-done', _testing_done, _shut_testing),
    ('testing-tip', _testing_tip, _shut_testing),
    ('accounts-nordvpn', _accounts_nordvpn, _shut_accounts_plan),
    ('accounts-surfshark', _accounts_surfshark, _shut_accounts_plan),
    ('add-picker', _add_picker, _shut_accounts_plan),
    ('add-nordvpn', _add_nordvpn, _shut_add_nordvpn),
    ('accounts-firefox', _accounts_firefox, _shut_accounts_plan),
    ('add-firefox', _add_firefox, _shut_add_nordvpn),
    # The last thing in Settings, so below the fold: scrolled to, then
    # shown asking, as it does when a connection is up.
    ('prefs-reset', lambda p: (_prefs(p), p.do(
        "document.getElementById('netReset').scrollIntoView({block: 'center'});"
        "const b = document.getElementById('netReset'); b.dataset.ask = 'true';"
        "b.textContent = 'Disconnect and reset';"
        "said(document.getElementById('netResetSaid'),"
        "     'Relay is connected. This disconnects it first.', 'work')", 0.5)),
     lambda p: (p.do("const b = document.getElementById('netReset');"
                     "delete b.dataset.ask; b.textContent = 'Reset';"
                     "said(document.getElementById('netResetSaid'), '')"), _shut_prefs(p))),
    # A relay failure that offers Reset network, and where its button goes.
    # Windows' toast stubbed: a layout run has no business notifying.
    ('main-reset-ask', lambda p: p.do(
        "window.__notify = window.pywebview.api.notify;"
        "window.pywebview.api.notify = () => null;"
        "window.onFailed({kind: 'relay-api', detail: 'relay-api: the connection "
        "to your server was cut during the secure handshake'})", 0.8),
     lambda p: (p.do("proxyAskGone(); window.pywebview.api.notify = window.__notify"), _idle(p))),
    ('prefs-reset-called', lambda p: p.do('openReset()', 1.2), _shut_prefs),
    ('export-relay', *_relay_screen('export')),
    ('export-relay-ws', *_relay_screen('export', ss=False)),
    ('multi-relay', *_relay_screen('multi')),
    ('orb-lost', _orb_lost, None),
]


# ---------------------------------------------------------------------------
# Proof that the audit can fail.
#
# A checker that reports "clean" is either good news or broken, and from the
# outside those look identical - which is how a suite ends up green for a
# year while measuring nothing. So before it is allowed to say the app is
# clean, it is handed a page that is deliberately wrong in one of each way
# and has to name every one of them.
#
# Built rather than borrowed from the app, so it does not quietly start
# passing because a button moved.
# ---------------------------------------------------------------------------

PROOF = """
(function () {
  const old = document.getElementById('__proof');
  if (old) old.remove();
  const d = document.createElement('div');
  d.id = '__proof';
  d.style.cssText =
    'position:fixed;left:0;top:0;width:200px;background:#000;z-index:9999';
  d.innerHTML =
    // a 1px indent nobody chose: edge-off
    '<div style="height:20px">aaa</div>' +
    '<div style="height:20px;margin-left:1px">bbb</div>' +
    // pulled up into the one above it: overlap, and gaps that differ
    '<div style="height:20px;margin-top:-10px">ccc</div>' +
    // words in a box too small for them, with nothing to say so: clipped-x
    '<div style="width:30px;overflow:hidden;white-space:nowrap">' +
    'a label far too long for this</div>' +
    // out of the window entirely: offscreen-x
    '<div style="margin-left:300px;width:200px;height:20px">ddd</div>' +
    // text in a box with no size at all: collapsed
    '<div style="width:0;height:0;overflow:hidden">unseeable</div>' +
    // a row that says centre and then does not: mid-off
    '<div style="display:flex;align-items:center;height:40px">' +
    '<span style="height:20px">L</span>' +
    '<span style="height:20px;margin-top:2px">R</span></div>' +
    // three rows ending in the same control, one of which sits elsewhere:
    // column-off. Each row is right on its own, which is the point.
    '<div id="__proofcol">' +
    '<div style="display:flex"><span style="flex:1;height:12px">x</span>' +
    '<i class="pcol" style="display:block;width:20px;height:12px"></i></div>' +
    '<div style="display:flex"><span style="flex:1;height:12px">x</span>' +
    '<i class="pcol" style="display:block;width:20px;height:12px"></i></div>' +
    '<div style="display:flex"><span style="flex:1;height:12px">x</span>' +
    '<i class="pcol" style="display:block;width:20px;height:12px;' +
    'margin-right:6px"></i></div></div>';
  document.body.appendChild(d);
})()
"""

# What the fixture above is wrong in. Every one of these has to come back.
WANTED = ['edge-off', 'overlap', 'gap-uneven', 'clipped-x',
          'offscreen-x', 'collapsed', 'mid-off', 'column-off']


def _prove(p, auditor):
    """Returns (ok, said). Run before anything else is believed."""
    p.w.evaluate_js(auditor + ';null')
    p.do(PROOF, 0.3)
    got = p.w.evaluate_js("window.__audit({scope: '#__proof'})") or {}
    p.do("document.getElementById('__proof').remove()", 0.1)
    found = {f['kind'] for f in got.get('faults', [])}
    missed = [k for k in WANTED if k not in found]
    return not missed, missed


def _settings_screens(p):
    """The settings screens, read off the menu rather than listed here.

    A screen added to the menu is audited from the moment it exists, which
    is the difference between a check that keeps up and one that is a year
    out of date and believed anyway.
    """
    return p.ask("Array.from(document.querySelectorAll('.menu__row[data-goto]'))"
                 ".map(r => r.dataset.goto)") or []


def _out(line):
    """Say it, whatever the console can hold.

    The window is full of characters a Windows console in cp1252 cannot
    encode - the app's own status glyphs among them - and a report that dies
    with UnicodeEncodeError halfway through is worse than one that prints a
    question mark, because it takes the states after it down with it.
    """
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        enc = getattr(sys.stdout, 'encoding', None) or 'ascii'
        print(line.encode(enc, 'replace').decode(enc, 'replace'), flush=True)


def _line(f):
    at = f['at']
    text = f.get('text')
    return (f"      {f['kind']:<12} {at}\n"
            f"                   {f['note']}"
            + (f"\n                   says: {text}" if text else ''))


def run(window, only=None, verbose=False):
    """Walk the states, audit each, print what is wrong."""
    os.makedirs(OUT, exist_ok=True)
    p = Page(window)
    report = {}

    with open(os.path.join(paths.APP_DIR, 'uiaudit.js'), encoding='utf-8') as f:
        auditor = f.read()

    # The page has to have finished booting, or the first scene measures a
    # window that is still empty and calls it clean.
    time.sleep(2.5)
    # This copy's window, by caption AND process. The caption alone is also
    # the caption of a built Relay the person has open, and matching on it
    # photographed their live window for every scene - with their real
    # address in it - while the audit measured this one.
    title = getattr(window, 'title', None) or 'Relay'
    try:
        import ctypes
        import vdesk
        # Not on another desktop: forward there takes the person with it.
        if not vdesk.wanted():
            handle = uishot.find_window(title, os.getpid())
            if handle:
                ctypes.windll.user32.SetForegroundWindow(handle)
            time.sleep(0.4)
    except Exception:
        pass

    def look(name):
        """Inject, measure, photograph. Injected every time rather than once:
        it costs a millisecond and it survives the page being reloaded."""
        p.w.evaluate_js(auditor + ';null')
        got = p.w.evaluate_js('window.__audit({})') or {}
        got['shot'] = uishot.shot(name, OUT, title, os.getpid())
        report[name] = got
        return got

    def visit(name, enter, leave):
        if only and only not in name:
            return
        try:
            if enter:
                enter(p)
            got = look(name)
            kind = ('clean' if not got.get('fails') and not got.get('notes')
                    else f"{got.get('fails', 0)} fails, {got.get('notes', 0)} notes")
            _out(f"  {name:<22} {got.get('measured', 0):>4} boxes   {kind}")
            all_of = got.get('faults', [])
            for fault in all_of:
                if fault.get('sev') == 'fail' or verbose:
                    _out(_line(fault))
            # Notes rolled up unless asked for. They are things worth knowing
            # and not things to do - an 18px button and a name shortened to
            # fit are both deliberate - and printed in full every run they
            # are what teaches a person to skip the whole report.
            rolled = {}
            for f in all_of:
                if f.get('sev') == 'note' and not verbose:
                    rolled[f['kind']] = rolled.get(f['kind'], 0) + 1
            if rolled:
                _out('      notes: ' + ', '.join(
                    f'{n}x {k}' for k, n in sorted(rolled.items()))
                    + '   (--notes to see them)')
        except Exception as e:
            report[name] = {'error': repr(e)}
            _out(f"  {name:<22}   FAILED TO REACH: {e!r}")
        finally:
            try:
                if leave:
                    leave(p)
            except Exception:
                pass

    ok = False
    try:
        _out(f"\nLAYOUT - {p.ask('innerWidth')}x{p.ask('innerHeight')}, "
             f"{time.strftime('%H:%M:%S')}\n")

        ok, missed = _prove(p, auditor)
        report['__self-test'] = {'ok': ok, 'missed': missed}
        _out(f"  {'self-test':<22} "
             + (f"all {len(WANTED)} kinds of fault caught"
                if ok else f"BROKEN - did not catch: {', '.join(missed)}"))

        # A copy with no account opens Settings by itself at boot. Left open,
        # every main-screen state below was a photograph of the sheet, and
        # its audit was of the sheet - clean, and about the wrong thing.
        # Twice: closing the intro lets boot go on, and boot then opens the
        # welcome on a copy with nothing set up.
        for _ in range(2):
            p.do("for (const d of document.querySelectorAll('dialog[open]')) d.close()", 1.0)

        for name, enter, leave in SCENES:
            visit(name, enter, leave)

        # The settings screens, one at a time, from inside the sheet.
        if not only or 'prefs' in only or 'settings' in only:
            try:
                _prefs(p)
                for slug in _settings_screens(p):
                    def enter(pp, slug=slug):
                        pp.click(f'.menu__row[data-goto="{slug}"]')

                    def leave(pp):
                        pp.click('#prefsBack')
                    visit('prefs-' + slug, enter, leave)
            except Exception as e:
                _out(f"  settings screens   FAILED: {e!r}")
            finally:
                _shut_prefs(p)

        states = {k: v for k, v in report.items() if not k.startswith('__')}
        fails = sum(r.get('fails', 0) for r in states.values())
        notes = sum(r.get('notes', 0) for r in states.values())
        clean = sum(1 for r in states.values()
                    if not r.get('fails') and not r.get('notes'))
        _out(f"\nLAYOUT: {fails} fails, {notes} notes across {len(states)} "
             f"states ({clean} clean). Pictures in {OUT}")
        if not ok:
            # Said last, where it cannot be missed: everything above this
            # line is worth nothing if the audit has stopped being able to
            # see.
            _out("  ...but the self-test failed, so a state reported clean "
                 "above means nothing. Fix uiaudit.js first.")
    finally:
        # In a finally because the usual way to read this is `| head`, and a
        # closed pipe kills the run mid-sentence. The file is what the next
        # question gets asked of, so it is written whatever happened.
        path = os.path.join(paths.STATE_DIR, 'ui-layout.json')
        try:
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(report, f, ensure_ascii=False, indent=2)
            _out(f"Full report: {path}")
        except Exception:
            pass
        try:
            window.destroy()
        except Exception:
            pass
