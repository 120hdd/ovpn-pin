/* The page holds no truth of its own.

   Every fact on screen came from the backend, and this file only decides how
   to say it. That matters more than usual: the whole product is a claim about
   where your traffic comes out, made to someone who cannot check it any other
   way. A number invented here, or left on screen after it stopped being true,
   is the one unforgivable bug.

   Fuse is a plain script rather than a module: pywebview serves local files
   over file://, where ES module imports are blocked outright, and the failure
   mode is a page that loads and does nothing at all. */

const $ = (id) => document.getElementById(id);

const state = {
  countries: [],
  picked: 'de',      // Germany until another place is chosen
  mode: 'off',          // off | busy | on | fail
  realIp: null,
  fuse: null,
  cursor: 0,
  systemProxy: true,
  port: 8877,           // where the proxy listens; the backend owns the truth
  hasCredentials: true,
  sweep: null,          // null when idle, otherwise how the run is going
  plan: null,           // the last answer about what a test would cost
  pinning: null,        // the same two, for pinning
  pinPlan: null,
  providers: null,      // which providers the exit list is drawn from
  testing: null,        // which row is being tested, if any
  favourites: [],       // picker codes kept at the top of the list
  sortBy: 'ping',       // ping | name | load
  landed: null,         // a Testing servers run: countries in the order they answered, newest first
  openCities: new Set(),  // countries showing their cities
  openExits: null,      // which row has its individual exits showing
  exits: {},            // and those exits, once fetched, by that row's code
  sources: null,        // which pools there are, and which one is in use
};

const flagUrl = (code) => `url("flags/${code}.svg")`;

/* Seventy-five flags, eight hundred kilobytes, all asked for in the same
   frame the first time the list is drawn - which is the frame the sheet is
   also animating in. That was the stutter on the first open of the exit
   picker and only the first: afterwards they are in the cache and it is
   instant.

   So they are fetched while nothing is waiting for them. Six at a time rather
   than all at once, because seventy-five parallel reads off a disk is the
   same jam moved somewhere quieter, and started from an idle callback so it
   cannot land in front of anything the person is actually doing. */
function warmFlags(codes) {
  const queue = codes.slice();
  const idle = window.requestIdleCallback
    || ((fn) => setTimeout(() => fn({ timeRemaining: () => 8 }), 200));

  const pull = (deadline) => {
    while (queue.length && deadline.timeRemaining() > 2) {
      const img = new Image();
      img.src = `flags/${queue.shift()}.svg`;
    }
    if (queue.length) idle(pull);
  };
  for (let lane = 0; lane < 6 && queue.length; lane += 1) idle(pull);
}

/* One of the symbols inlined at the top of the page. Built rather than
   written as a string, because innerHTML here would take whatever a hostname
   or a company name happens to contain and put it in the document. */
function icon(href, className, title) {
  const NS = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('class', className || 'ico');
  const use = document.createElementNS(NS, 'use');
  use.setAttribute('href', href);
  svg.append(use);
  if (title) {
    const label = document.createElementNS(NS, 'title');
    label.textContent = title;
    svg.append(label);
  }
  return svg;
}

/* A deterministic Fibonacci sphere rendered as glass beads. Depth controls
   scale, blur and opacity, while the brighter sine-shaped crest makes the
   surface read as a travelling particle wave instead of a flat dot cloud. */
function initConnectionCore() {
  const canvas = $('orbCanvas');
  if (!canvas) return;
  canvas.dataset.reach = '1.35';
  // The orb is the twisted sphere (sphere.js); data-orb='old' gives it
  // its colours and turning bead rings in app.css.
  $('hero').dataset.orb = 'old';
  const engine = window.OrbCore;
  /* No WebGL2 (blocked GPU, remote session): no orb rather than a picture
     of a different one. */
  const still = () => {
    if (!canvas.isConnected) return;
    const gap = document.createElement('div');
    gap.className = 'orb-none';
    gap.setAttribute('aria-hidden', 'true');
    canvas.replaceWith(gap);   // and both engines' loops end on isConnected
  };
  /* WebGL2 that started and then went: the GPU process crashed, a driver
     reset, Windows reclaimed the adapter. Chromium paints a lost canvas as a
     white box with a sad face in its corner, and nothing gave it back - one
     person's window opened onto exactly that. The still orb in its place. */
  canvas.addEventListener('webglcontextlost', still, { once: true });
  if (engine && engine.init(canvas)) return;
  still();
}

/* ------------------------------------------------------------- rendering */

/* An IPv6 address is shown shortened - its first two groups and its last -
   so the row stays one line. The whole address is the tooltip and is what
   a click copies. */
function shortIp(value) {
  const v = String(value || '');
  if (!v.includes(':') || v.length <= 22) return v;
  const g = v.split(':').filter(Boolean);
  return g.length > 3 ? `${g[0]}:${g[1]}:…:${g[g.length - 1]}` : v;
}

function setIp(el, value, fresh) {
  el.dataset.full = value;
  el.title = shortIp(value) !== value ? `${value} - click to copy` : 'Click to copy';
  value = shortIp(value);
  if (el.textContent === value) return;
  el.textContent = value;
  fitText(el);
  if (fresh) {
    el.classList.remove('fresh');
    void el.offsetWidth;
    el.classList.add('fresh');
  }
}

/* An address too long for its box steps down in size until it fits, rather
   than losing its end to an ellipsis - an IPv6 address cut short is a
   different address. Half a pixel at a time, never below 9px. */
function fitText(el, floor = 9) {
  el.style.fontSize = '';
  let size = parseFloat(getComputedStyle(el).fontSize);
  while (el.scrollWidth > el.clientWidth + 0.5 && size > floor) {
    size -= 0.5;
    el.style.fontSize = `${size}px`;
  }
}

let refitting = 0;
window.addEventListener('resize', () => {
  clearTimeout(refitting);
  refitting = setTimeout(() => ['realIp', 'exitIp'].forEach((id) => fitText($(id))), 120);
});

/* Not connected is how the app starts; disconnected is what it says after a
   connection has ended, until the next one starts. They look different on
   the home screen, so the word and the state follow state.ended. */
function idleWord() { return state.ended ? 'DISCONNECTED' : 'NOT CONNECTED'; }

function setStatus(word, kind, where, host) {
  if (kind === 'busy' || kind === 'on' || kind === 'fail') state.ended = false;
  const s = $('status');
  if (s.textContent !== word) {
    s.classList.remove('fresh');
    void s.offsetWidth;
    s.classList.add('fresh');
  }
  s.textContent = word;
  s.dataset.state = kind;
  $('statusWhere').innerHTML = where || '&nbsp;';
  $('statusWhere').removeAttribute('title');
  delete $('statusWhere').dataset.why;
  $('statusHost').innerHTML = host || '&nbsp;';
  // Not keyed on the clock inside it, which ticks every second.
  freshen(document.querySelector('.home-meta'), `${kind}|${$('statusWhere').textContent.replace(/\d+:\d+(:\d+)?/g, '')}|${host || ''}`);
}

/* What the app has to say goes into the messages behind the bell, not
   across the screen. The same sentence twice in a row is one message with
   a newer time. bad marks an error; the bell's count turns red for those. */
const notes = [];
let notesSeen = 0;

/* Restart a short arrival animation on el (its .fresh class), but only
   when what it shows has really changed. */
function freshen(el, key) {
  if (!el || el.dataset.freshKey === key) return;
  const first = el.dataset.freshKey === undefined;
  el.dataset.freshKey = key;
  if (first) return;                 // the first paint is not a change
  el.classList.remove('fresh');
  void el.offsetWidth;
  el.classList.add('fresh');
}

function setHint(text, bad) {
  const t = String(text || '').trim();
  if (!t) return;
  const last = notes[notes.length - 1];
  if (last && last.text === t) {
    last.at = Date.now();
    last.bad = last.bad || !!bad;
  } else {
    notes.push({ text: t, bad: !!bad, at: Date.now() });
    if (notes.length > 60) notes.splice(0, notes.length - 60);
  }
  if (!$('notes').hidden) notesSeen = notes.length;
  paintNotes();
  // An error is a Windows notification too, so it is seen with the window
  // behind something else or down in the tray.
  if (bad) {
    try { window.pywebview.api.notify(t); } catch (err) { /* no backend */ }
  }
}

function paintNotes() {
  const unread = notes.slice(notesSeen);
  const bell = $('notesOpen');
  bell.dataset.n = String(Math.min(unread.length, 99));
  bell.dataset.bad = String(unread.some((n) => n.bad));
  const list = $('notesList');
  list.replaceChildren(...notes.slice().reverse().map((n, i) => {
    const li = document.createElement('li');
    li.className = 'home-notes__item' + (n.bad ? ' is-bad' : '');
    if (notes.length - 1 - i >= notesSeen) li.classList.add('is-new');
    const mark = document.createElement('i');
    mark.className = 'home-notes__mark';
    mark.setAttribute('aria-hidden', 'true');
    const text = document.createElement('span');
    text.className = 'home-notes__text';
    text.textContent = n.text;
    const when = document.createElement('time');
    when.className = 'home-notes__when';
    const secs = Math.round((Date.now() - n.at) / 1000);
    when.textContent = secs < 45 ? 'just now' : secs < 3600 ? `${Math.round(secs / 60)} min ago`
      : new Date(n.at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
    li.append(mark, text, when);
    return li;
  }));
  $('notesNone').hidden = notes.length > 0;
  $('notesClear').hidden = notes.length === 0;
}

function notesPanel(open) {
  $('notes').hidden = !open;
  $('notesOpen').setAttribute('aria-expanded', String(open));
  if (open) {
    paintNotes();                 // drawn with the new ones still marked
    notesSeen = notes.length;
    $('notesOpen').dataset.n = '0';
    $('notesOpen').dataset.bad = 'false';
    document.addEventListener('pointerdown', notesOutside, true);
  } else {
    document.removeEventListener('pointerdown', notesOutside, true);
    paintNotes();
  }
}
function notesOutside(e) {
  if (!$('notes').contains(e.target) && !$('notesOpen').contains(e.target)) notesPanel(false);
}
$('notesOpen').addEventListener('click', () => notesPanel($('notes').hidden));
$('notesClear').addEventListener('click', () => { notes.length = 0; notesSeen = 0; paintNotes(); });
$('notes').addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); notesPanel(false); $('notesOpen').focus(); }
});

// The app files the United Kingdom under `uk`; Windscribe's filenames say
// `gb`. The engine folds them together, so anything reading a code out of a
// filename has to fold it the same way or it will look for a country that is
// not in the list.
const CANON = { gb: 'uk' };
const canonCode = (c) => CANON[(c || '').toLowerCase()] || (c || '').toLowerCase();

/* A country's name from its code even when it is not in the list on offer:
   "Germany", not "DE". */
function countryName(code) {
  const cc = String(code || '').toUpperCase();
  if (!cc) return '';
  try {
    return new Intl.DisplayNames(['en'], { type: 'region' })
      .of(cc === 'UK' ? 'GB' : cc) || cc;
  } catch (err) {
    return cc;
  }
}

function nameOf(code) {
  if (code === 'auto') return 'Whichever answers first';
  // A named exit says the country and the host it was pinned from. The
  // filename carries both - "at-vie.ws.at-007.totallyacdn.com_1.2.3.4.ovpn" -
  // which is why it can be read back without the exits list to hand.
  if ((code || '').startsWith('file:')) {
    // The sweep writes its measured time onto the front of a filename, so
    // "05.2s-id-jak.prod..." begins with the time and not the country - and
    // reading the first two characters put "05" on the front of the app.
    const file = code.slice(5).replace(/^\d+\.\d+s-/, '');
    const c = state.countries.find((x) => x.code === canonCode(file.slice(0, 2)));
    const host = file.replace(/^[a-z]{2}-[a-z0-9]{3}\.(?:prod|ws)\./i, '')
      .replace(/_\d{1,3}(?:\.\d{1,3}){3}\.ovpn$/, '')
      .split('.')[0];
    return `${c ? c.name : file.slice(0, 2).toUpperCase()} · ${host}`;
  }
  const [place, via] = (code || '').toLowerCase().split(':');
  const [where, city] = place.split('/');
  const c = state.countries.find((x) => x.code === where);
  let name = c ? c.name : countryName(where);
  if (city) {
    const found = (c && c.cityList || []).find((x) => x.code === city);
    name = found ? `${name} · ${found.name}` : `${name} · ${city.toUpperCase()}`;
  }
  return via ? `${name} · ${PROVIDER_NAMES[via] || via}` : name;
}

function render() {
  const act = $('act');
  const visualState = state.mode === 'fail' ? 'fail'
    : (state.mode === 'off' && state.ended ? 'ended' : state.mode);
  act.dataset.mode = state.blocked && state.mode !== 'busy' && state.mode !== 'on'
    ? 'held' : state.mode === 'fail' ? 'off' : state.mode;
  // Owned here rather than switched off once in boot(). Adding an account is
  // a repaint and not a restart, so a button disabled at boot stayed disabled
  // for the rest of the session no matter what was signed in afterwards.
  act.disabled = !state.hasCredentials;
  $('card').dataset.busy = String(state.mode === 'busy');
  $('card').dataset.state = visualState;
  $('hero').dataset.state = visualState;
  document.querySelector('.app').dataset.state = visualState;
  const orb = $('orb');
  orb.setAttribute('aria-disabled', String(!state.hasCredentials));
  orb.setAttribute('aria-label', ({
    off: 'Connect', ended: 'Connect', fail: 'Connect', busy: 'Cancel', on: 'Disconnect',
  })[visualState]);
  $('swap').dataset.state = visualState;
  $('routeLabel').textContent = ({
    // Said when there is something to press: the orb is the button.
    off: state.hasCredentials ? 'SECURE RELAY' : 'READY TO RELAY',
    busy: 'FINDING AN EXIT',
    on: 'RELAYING',
    ended: 'RELAY STOPPED',
    fail: 'COULD NOT CONNECT',
  })[visualState];
  freshen($('routeLabel'), $('routeLabel').textContent);
  $('pick').disabled = state.mode === 'busy';
  $('more').hidden = state.mode !== 'on';
  // Put away the moment the route goes, rather than left showing the last
  // figures it had. It opens again on its own when a reading arrives - which
  // is the only thing that proves there is anything to meter.
  if (state.mode !== 'on') flux.stop();
  if (state.mode !== 'on') {
    $('details').hidden = true;
    $('more').setAttribute('aria-expanded', 'false');
  }

  // Through nameOf, which knows the four shapes a pick can take. Looking
  // the code up in the country list only ever worked for the plainest of
  // them, so choosing France-through-Windscribe put the string
  // "fr:windscribe" on the front of the app.
  const where = String(state.picked || '').startsWith('file:')
    ? canonCode(state.picked.slice(5).replace(/^\d+\.\d+s-/, '').slice(0, 2))
    : String(state.picked || '').split(/[:/]/)[0];
  const c = state.countries.find((x) => x.code === where);
  const live = state.mode === 'on' && state.live && state.live.code
    ? state.countries.find((x) => x.code === state.live.code) : null;
  // Nothing chosen yet: the card says so, and Connect opens the list.
  // Its flag even when the place is not in the list on offer right now.
  // "Whichever answers first" has no place of its own until it connects;
  // then the card names, and flies the flag of, the country that answered.
  const auto = state.picked === 'auto';
  const named = auto ? live
    : state.picked ? (c || (where ? { code: where } : null)) : live;
  $('pickLabel').textContent = auto ? (live ? live.name : nameOf('auto'))
    : state.picked ? nameOf(state.picked)
      : (live ? live.name : 'Choose a location');
  $('pickFlag').style.backgroundImage = named ? flagUrl(named.code) : '';
  freshen($('pickFlag'), named ? named.code : '');
  freshen($('pickLabel'), $('pickLabel').textContent);
  // Behind the top of the window: where the traffic comes out when it is
  // up, else where it is meant to.
  const shown = state.mode === 'on' && state.live && state.live.code
    ? state.live.code : (c ? c.code : '');
  $('wash').style.backgroundImage = shown ? flagUrl(shown) : '';
  // The route globe round the orb: from where this PC is to where it goes.
  if (window.netRing) {
    window.netRing.route(state.realCc || 'ir', shown, state.countries.map((x) => x.code));
  }
  freshen($('wash'), shown);
  relayPaintChip();
}

/* --------------------------------------------------------------- picker */

function openPicker() {
  const began = performance.now();
  state.freeze = null;
  $('list').dataset.key = '';
  $('search').value = '';
  $('searchMain').classList.remove('is-typed');
  state.cursor = 0;
  drawList('');
  window.pywebview.api.sources().then((r) => {
    if (r && r.ok) { state.sources = r; paintSourceHead(); }
  }).catch(() => {});
  $('picker').showModal();
  slideSort();
  setTimeout(() => $('search').focus(), 30);
  // What a stutter actually is: one frame that took far longer than the rest.
  // Timing this function measured the part that was never slow, and timing to
  // the second frame afterwards still stopped the clock before the compositor
  // had finished. So the frames themselves are sampled for a second, and the
  // worst one is the number worth arguing about.
  if (window.__pickerMs === undefined) window.__pickerMs = [];
  const frames = [];
  let last = began;
  const sample = (now) => {
    frames.push(Math.round(now - last));
    last = now;
    if (now - began < 900) requestAnimationFrame(sample);
    else {
      const worst = Math.max(...frames);
      let at = 0;
      for (let i = 0, run = 0; i < frames.length; i += 1) {
        run += frames[i];
        if (frames[i] === worst) { at = run; break; }
      }
      window.__pickerMs.push({
        toFirstFrame: frames[0],
        worstFrame: worst,
        worstAtMs: at,          // how long after the click it happened
        frames: frames.length,
      });
    }
  };
  requestAnimationFrame(sample);
}

/* The way back out of the favourites, at the foot of that list. The line
   above the list does switch it, but it reads as a heading: a list of two
   with nothing saying the rest is only hidden looks like a list of two. */
function favouritesFoot() {
  const foot = document.createElement('div');
  foot.className = 'favfoot';
  const say = document.createElement('span');
  say.textContent = 'Only your favorites are shown.';
  const all = document.createElement('button');
  all.type = 'button';
  all.className = 'favfoot__all';
  all.textContent = 'Show all locations';
  all.addEventListener('click', () => useSource('all'));
  foot.append(say, all);
  return foot;
}

function drawList(query) {
  const list = $('list');
  const q = (query || '').trim();

  // Seventy-five rows, each with a flag behind it, rebuilt from nothing every
  // time the sheet opened - and the sheet's own entrance animation running
  // over the top of it. Nothing about that list changes between one open and
  // the next unless the query or the chosen country has, so it is only built
  // when one of them has.
  // The provider selection belongs in here too. What a country row says now
  // depends on which providers back it, and two different selections can
  // leave the same number of countries standing - so a key counting only
  // countries lets the list keep rows for a provider that has been switched
  // off, with counts from before it was.
  const key = `${q}|${state.picked}|${state.countries.length}`
    + `|${(state.providers || []).join(',')}`
    + `|${[...state.openCities].sort().join(',')}`
    + `|${state.sortBy}|${(state.favourites || []).join(',')}`
    + `|${(state.sources || {}).source || ''}`;
  if (list.dataset.key === key) return;
  list.dataset.key = key;

  // Where the reader was. replaceChildren() empties the list, which drops
  // the scroll to nothing - so opening a country halfway down the list threw
  // the page back to the top and lost the row that had just been clicked.
  const wasAt = list.scrollTop;
  list.replaceChildren();

  // How many is on the line above the list (#listCount, beside the pool's
  // name), as it was before the redesign.
  paintTotals();

  let found = sortCountries(
    q ? state.fuse.search(q).map((r) => r.item) : state.countries);
  // The order a quick run found the list in, held while its results land:
  // rows that move out from under the pointer are worse than numbers that
  // are briefly out of order. Fastest first puts them in place.
  if (!q && state.freeze) {
    const at = new Map(state.freeze.order.map((code, i) => [code, i]));
    const pos = (c) => (at.has(c.code) ? at.get(c.code) : 1e9);
    found = found.slice().sort((a, b) => pos(a) - pos(b));
  }
  // A Testing servers run in progress: whatever has answered so far on top,
  // the latest first (see liftCountry), the rest in the order they were in.
  if (!q && state.landed && state.landed.length) {
    const at = new Map(state.landed.map((code, i) => [code, i]));
    const pos = (c) => (at.has(c.code) ? at.get(c.code) : 1e9);
    found = found.slice().sort((a, b) => pos(a) - pos(b));
  }
  const untimedAt = -1;
  /* The sign columns, worked out once for the whole list and from every
     country in it rather than from the ones a search left on screen - a
     column that appears and disappears as you type is worse than one that
     is sometimes empty. */
  const tagCols = tagColumns();
  if (!found.length) {
    $('listCount').textContent = '0';
    const e = document.createElement('p');
    e.className = 'empty';
    e.textContent = q ? `No country matches “${q}”.`
      : inFavourites() ? 'No favorites yet. Tap the heart on a place in All.'
        : 'No servers here yet.';
    list.append(e);
    if (inFavourites()) list.append(favouritesFoot());
    return;
  }

  /* One row per way in, when there is more than one.

     A country both providers reach is one place with two doors, and which
     door is a real choice: they are different companies at different
     addresses, and on this line one is often filtered where the other is
     not. Showing "France - 24 relays" and picking for you hides the only
     decision worth making there.

     The country's own row stays, and stays first, because it means
     "whichever answers" - which is what most people want most of the time.
     The rows under it are for when it is not. */


  const buildGroup = (c, i) => {
    const head = [];
    if (i === untimedAt) {
      const split = document.createElement('p');
      split.className = 'listsplit';
      split.innerHTML = 'Not tested yet <b></b>';
      split.querySelector('b').textContent = String(found.length - untimedAt);
      head.push(split);
    }
    return head.concat(card(c));
  };

  /* The country as a card, the way the phone draws it: the row, and when it
     is open its cities in a panel inside the same card. Lit when the pick is
     anywhere in it - a city or one server as much as the country - so the
     list says where you are without a tick. */
  const card = (c) => {
    const box = document.createElement('div');
    box.className = 'group' + (pickIsIn(c) ? ' is-in' : '');
    const [row, ...cities] = groupOf(c);
    box.append(row);
    if (cities.length) {
      box.classList.add('is-open');
      const inner = document.createElement('div');
      inner.className = 'group__in';
      inner.append(...cities);
      box.append(inner);
    }
    return [box];
  };

  const groupOf = (c) => {
    /* One row per place, and a sign for who backs it.

       A country reached by both used to split into a row per provider, and
       the rows underneath said less than the sign does: "Surfshark, 23
       relays" with nothing measured about any of them, taking a line each
       and pushing the next country off the screen. Which provider an exit
       comes from is a fact about the row, not another row. */
    const out = [build(c)];

    /* The cities inside it, and only when asked for.

       Every country's cities laid out at once was sixty-nine rows of them
       above the fold, which is a list of cities pretending to be a list of
       countries. Windscribe's own client keeps them shut until you open one,
       and the plus on the row is the whole affordance.

       A country with one city is already that city; opening it would show
       the same place again with a smaller font. */
    const cityList = c.cityList || [];
    if (cityList.length > (inFavourites() ? 0 : 1) && state.openCities.has(c.code)) {
      let at = 0;
      // Starred cities first; the rest keep the order the core gave.
      const starred = (x) => (isFavourite(`${c.code}/${x.code}`) ? 0 : 1);
      for (const city of cityList.slice().sort((a, b) => starred(a) - starred(b))) {
        // Both providers in one city is two ways into one place, the same
        // as it is for a country - so it splits the same way rather than
        // merging into a row that cannot say which you would get.
        const r = buildCity(c, city);
        r.style.setProperty('--i', at++);
        out.push(r);
      }
      if (out.length > 1) out[out.length - 1].classList.add('is-last');
    }
    return out;
  };

  const build = (c, via, heads) => {
    const code = via ? `${c.code}:${via}` : c.code;
    let tagsFor = null;
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'row' + (state.picked === code ? ' is-picked' : '')
      + (via ? ' row--via' : '') + (heads ? ' row--heads' : '');
    row.dataset.code = code;
    row.style.setProperty('--flag', flagUrl(c.code));
    // The flag as a thing on the row rather than a wash behind it. A
    // quarter of the row tinted the colour of a flag is a decoration that
    // reads as a state - and with a time, a load and a verdict now on the
    // same line, the line needs the room more than it needs the picture.
    // A round flag at the start of the row (the look from before the
    // redesign, which drew it as cloth across the card's left edge).
    const chip = document.createElement('span');
    chip.className = via ? 'flag flag--dot' : 'flag';
    if (!via) chip.style.setProperty('--flag', flagUrl(c.code));
    row.append(chip);

    const copy = document.createElement('span');
    copy.className = 'row__copy';
    const name = document.createElement('span');
    name.className = 'row__name';
    name.textContent = c.name;
    // "Bosnia and Herzegovina" is 10px wider than the line in a 380px
    // window; a size down fits it whole rather than cutting it with dots.
    if (c.name.length > 20) name.dataset.long = '';
    const meta = document.createElement('span');
    meta.className = 'row__meta';
    // How many addresses a country has is what decides whether picking it
    // will work, so that is the number shown rather than a speed nobody can
    // act on.
    // The count and the time, without the country's code in front: the name
    // above already says which country, and the code was what pushed the
    // time off the end of the line in a 400px window.
    meta.textContent = `${c.count} relay${c.count === 1 ? '' : 's'}`;
    if (via) {
      // The provider is the name here, because the country is already said
      // by the row directly above it.
      name.textContent = PROVIDER_NAMES[via] || via;
      const n = (c.by || {})[via] || 0;
      const ok = (c.byOk || {})[via] || 0;
      const ping = (c.byPing || {})[via];
      // This provider's own tally. The country's would call a provider
      // nobody has asked about blocked, on the strength of the other one
      // having been measured.
      const tried = (c.byTested || {})[via] || 0;
      meta.textContent = `${n} relay${n === 1 ? '' : 's'}`
        + (ping !== undefined && ping !== null ? ` · ${msSaid(ping)}` : '')
        + (tried && !ok ? (tried >= n ? ' · blocked' : '') : '')
        + (tried && ok && ok < n ? ` · ${ok}/${n}` : '');
      row.dataset.state = !tried ? 'untested'
        : ok ? (ok < tried ? 'some' : 'ok')
          : (tried >= n ? 'blocked' : 'some');
    } else if (heads) {
      // Short, because the rows underneath say it better and this line
      // now has to hold a time as well.
      // "any" only when there is nothing better to say. Once there is a
      // time on the line it is the rows underneath that mean "any", and the
      // word was only pushing the time off the end.
      const said_ = reachSaid(c);
      meta.textContent = meta.textContent + (said_ || ' · any');
      row.dataset.state = reachState(c);
    } else {
      // The phone's line: the time first, with a dot in its colour, then
      // where and how many. Nothing in front before it has been asked,
      // because "untested" and "blocked" must not look alike.
      row.dataset.state = reachState(c);
      // The counts and nothing else: no time and no city name on a country.
      // Only a state worth stopping for leads the line.
      const cities = c.cityList || [];
      const places = cities.length > 1 ? `${cities.length} cities` : '';
      meta.textContent = '';
      if (state.testing === c.code) {
        const lead = document.createElement('span');
        lead.className = 'row__lead';
        lead.dataset.level = 'work';
        lead.textContent = 'testing…';
        meta.append(lead);
      } else if (c.tested && !c.ok && c.tested >= c.count) {
        // Every exit turning the account away is not this line blocking
        // the country, and the fix is in Accounts rather than in waiting:
        // so it says which, in amber rather than red.
        const lead = document.createElement('span');
        lead.className = 'row__lead';
        const turned = (c.refused || 0) >= c.tested;
        lead.dataset.level = turned ? 'acct' : 'high';
        lead.textContent = turned ? 'Account refused' : 'Blocked here';
        meta.append(lead);
      }
      // The line as it was before the redesign: the country's code, how many
      // relays, then what the last test found - a time when it answered,
      // nothing at all before it has been asked. "11 relays" breaks before
      // the number, never inside it. A blocked or refused country says that
      // instead, in front, with the rest kept as the line's tooltip.
      // A time leads the line, in its colour, as the phone has it and as a
      // test run shows it landing: at the end it was the first thing cut
      // off, and with the list fastest first it is the thing being read.
      const timed = !meta.firstChild && c.tested && c.ok
        && c.ping !== null && c.ping !== undefined;
      if (timed) {
        const lead = document.createElement('span');
        lead.className = 'row__live';
        lead.dataset.level = pingLevel(c.ping);
        lead.textContent = msSaid(c.ping);
        meta.append(lead);
      }
      const rest = [c.code.toUpperCase(), places,
                    `${c.count} relay${c.count === 1 ? '' : 's'}`]
        .filter(Boolean).map((s) => s.replace(/ /g, '\u00a0')).join(' \u00b7 ')
        + (timed ? '' : reachSaid(c));
      // The lead labels only: a slow time is "high" too, and is not a block.
      const blocked = meta.firstChild && meta.firstChild.classList
        && meta.firstChild.classList.contains('row__lead')
        && ['high', 'acct'].includes(meta.firstChild.dataset.level);
      if (blocked) meta.title = rest.replace(/\u00a0/g, ' ');
      // A time leads with its own dot and gap, no separator after it.
      else meta.append((meta.childNodes.length && !timed ? ' \u00b7 ' : '') + rest);
      copy.append(name, meta);
      // Who backs the place, as signs in fixed columns at the end of the
      // row: one slot per provider, always in the same order, and an empty
      // slot where a country has nobody - so the S is always under the S
      // and the star and plus never shift by the width of a missing sign.
      const tags = document.createElement('span');
      tags.className = 'row__tags';
      const by = c.by || {};
      for (const k of tagCols) {
        tags.append((by[k] || 0) > 0
          ? providerTag(k, by[k], (c.byTested || {})[k] || 0,
                        (c.byOk || {})[k] || 0, (c.byPing || {})[k])
          : tagGap());
      }
      row.dataset.tags = '1';
      tagsFor = tags;
    }
    // A provider or group row: its name and its line, nothing more.
    if (!copy.childNodes.length) copy.append(name, meta);
    // No tick. The chosen row is outlined instead - see .row.is-picked.
    row.append(copy);
    if (tagsFor) row.append(tagsFor);
    // The phone's chevron, inside the row at its right-hand end.
    if (!via) {
      const many = (c.cityList || []).length > (inFavourites() ? 0 : 1);
      // A country with cities opens into them; one without opens straight
      // into its hosts, because there is no middle to show. Either way it is
      // the same plus in the same place - what it reveals is the row's
      // business, not the reader's.
      const opens = many || c.count > 1;
      row.append(railFor(code, opens ? (many ? 'expand' : 'exits') : null,
                         many ? state.openCities.has(c.code)
                              : state.openExits === c.code));
    } else if (!heads) {
      row.append(railFor(code, null));
    }
    return row;
  };

  // A screenful now, the rest once the frame is over. Seventy-five of these
  // built in one go was measured at about 165ms of the first open's stutter -
  // and sixty-seven of them are below the fold, where nobody is waiting for
  // them. content-visibility already stops those being painted; this stops
  // them being built in the frame that matters.
  $('listCount').textContent = String(found.length);

  const AT_ONCE = 14;
  found.slice(0, AT_ONCE).forEach((c, i) => list.append(...buildGroup(c, i)));
  markCursor();
  // Restored after the first batch, and again once the tail lands: the list
  // is not tall enough to hold the old position until the rest of it is
  // there, and a scrollTop set past the end is silently clamped.
  if (wasAt) list.scrollTop = wasAt;

  // And the tail a handful at a time. Appending all sixty-one in one idle
  // callback only moved the long frame later - the sheet arrived instantly
  // and then froze for a fifth of a second while they landed. No single
  // batch is now big enough to miss a frame.
  const rest = found.slice(AT_ONCE);
  const foot = inFavourites() ? favouritesFoot() : null;
  if (!rest.length) { if (foot) list.append(foot); return; }
  // Idle time, but never waiting longer than a few frames for it: anything
  // animating without a pause leaves no idle time at all, and the list then
  // stopped at fourteen countries until it did.
  const later = window.requestIdleCallback
    ? (fn) => window.requestIdleCallback(fn, { timeout: 60 })
    : (fn) => setTimeout(fn, 16);
  let at = 0;
  const more = () => {
    // Only while this is still the list on screen. A search typed while the
    // tail was queued would otherwise have the old countries land under it.
    if (list.dataset.key !== key) return;
    const batch = document.createDocumentFragment();
    rest.slice(at, at + AT_ONCE).forEach((c, i) =>
      batch.append(...buildGroup(c, AT_ONCE + at + i)));
    list.append(batch);
    if (wasAt && list.scrollTop !== wasAt) list.scrollTop = wasAt;
    at += AT_ONCE;
    if (at < rest.length) later(more);
    else if (foot) list.append(foot);
  };
  later(more);
}

function rows() { return Array.from($('list').querySelectorAll('.row')); }

/* Opening and closing a block of the list by its height, so what is below it
   moves down or up rather than jumping. Nothing is rebuilt: the rest of the
   list stays exactly as it was, which is what stopped the blink. */
const SLIDE_MS = 340;
function reducedMotion() {
  return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}
function clearSlide(el) {
  for (const k of ['overflow', 'maxHeight', 'opacity', 'transition', 'transform']) el.style[k] = '';
}
function slideOpen(el) {
  if (reducedMotion()) return;
  const h = el.scrollHeight;
  el.style.overflow = 'hidden';
  el.style.maxHeight = '0px';
  el.style.opacity = '0';
  el.style.transform = 'translateY(-4px)';
  void el.offsetHeight;
  el.style.transition = `max-height ${SLIDE_MS}ms cubic-bezier(.2,.7,.2,1), `
    + `opacity ${SLIDE_MS - 60}ms ease, transform ${SLIDE_MS}ms cubic-bezier(.2,.7,.2,1)`;
  el.style.maxHeight = `${h}px`;
  el.style.opacity = '1';
  el.style.transform = 'none';
  setTimeout(() => clearSlide(el), SLIDE_MS + 40);
}
function slideClose(el, then) {
  if (reducedMotion()) { then(); return; }
  el.style.overflow = 'hidden';
  el.style.maxHeight = `${el.scrollHeight}px`;
  void el.offsetHeight;
  el.style.transition = `max-height ${SLIDE_MS - 60}ms cubic-bezier(.4,0,.2,1), opacity 180ms ease`;
  el.style.maxHeight = '0px';
  el.style.opacity = '0';
  setTimeout(then, SLIDE_MS - 40);
}

/* A country's cities, opened or closed in place. */
function toggleCities(code) {
  const row = document.querySelector(`#list .group > .row[data-code="${CSS.escape(code)}"]`);
  const group = row && row.parentElement;
  const c = state.countries.find((x) => x.code === code);
  if (!group || !c) {
    if (state.openCities.has(code)) state.openCities.delete(code);
    else state.openCities.add(code);
    $('list').dataset.key = '';
    drawList($('search').value.trim());
    return;
  }
  const btn = row.querySelector('[data-expand]');
  // The list's own memory of what it drew no longer matches: the next full
  // draw (a search, a sort) builds it again from the state.
  $('list').dataset.key = '';
  if (state.openCities.has(code)) {
    state.openCities.delete(code);
    if (btn) btn.dataset.on = 'false';
    const inner = group.querySelector(':scope > .group__in');
    if (!inner) return;
    slideClose(inner, () => {
      inner.remove();
      if (!group.querySelector('.exits')) group.classList.remove('is-open');
    });
    return;
  }
  state.openCities.add(code);
  if (btn) btn.dataset.on = 'true';
  const starred = (x) => (isFavourite(`${c.code}/${x.code}`) ? 0 : 1);
  const cities = (c.cityList || []).slice().sort((a, b) => starred(a) - starred(b));
  const inner = document.createElement('div');
  inner.className = 'group__in';
  cities.forEach((city, i) => {
    const r = buildCity(c, city);
    r.style.setProperty('--i', i);
    if (i === cities.length - 1 && cities.length > 1) r.classList.add('is-last');
    inner.append(r);
  });
  group.append(inner);
  group.classList.add('is-open');
  slideOpen(inner);
}

/* Beside the title: how many countries and servers the list holds. */
function paintTotals() {
  const list = state.countries || [];
  const servers = list.reduce((n, c) => n + (c.count || 0), 0);
  $('pickerTotals').textContent = list.length
    ? `${list.length} countr${list.length === 1 ? 'y' : 'ies'} · ${servers} server${servers === 1 ? '' : 's'}`
    : '';
}

function markCursor() {
  const all = rows();
  if (!all.length) return;
  state.cursor = Math.max(0, Math.min(state.cursor, all.length - 1));
  all.forEach((r, i) => r.classList.toggle('is-cursor', i === state.cursor));
  all[state.cursor].scrollIntoView({ block: 'nearest' });
}

async function choose(code) {
  state.picked = code;
  shut($('picker'));
  render();
  window.pywebview.api.remember(code);

  /* And connect to it, because that is what picking one is for.

     It used to close the sheet and leave the Connect button lit, which is a
     second decision about a choice already made - and the sheet was opened
     from that same button, so the round trip was: press Connect, choose a
     place, press Connect. Choosing is the answer to the question the button
     asked.

     Already connected, it moves rather than stopping - by asking to connect
     while connected, which the engine treats as a switch (Engine.connect):
     the old worker goes, Windows stays pointed at the port, and in Tunnel
     mode the adapter stays up for the new exit. It used to call Disconnect
     first, which took the adapter down - a UAC prompt to bring it back on
     every switch, and seconds on the bare line in between with the kill
     switch on (2026-12-10). */
  if (state.mode === 'busy') return;
  const switching = state.mode === 'on';
  state.mode = 'busy';
  render();
  setStatus(switching ? 'SWITCHING' : 'CONNECTING', 'busy',
    switching ? 'Moving to the new one' : 'Looking for a server', '');
  setHint('');
  proxyAskGone();
  const r = await window.pywebview.api.connect(code);
  if (!r.ok) { state.mode = 'off'; render(); }
}

/* --------------------------------------------------- events from the app */

const STAGES = {
  probing: 'Looking for a server',
  starting: 'Opening the connection',
  routing: 'Pointing Windows at it',
  verifying: 'Checking it really works',
  account: 'Trying the next account',
  checking: 'Asking other servers whether the account works',
  refreshing: 'Getting a fresh Windscribe credential',
  relay: 'Reaching your relay',
  relayCheck: 'Asking which servers your relay reaches',
  stalled: 'The server stopped answering. Looking for another',
};

window.onProgress = (p) => {
  if (p.phase === 'account') state.acctMoved = true;
  const detail = (p.phase === 'probing' && p.total)
    ? `${p.asked || 0} of ${p.total} asked`
    : (p.phase === 'relayCheck' && p.total)
      ? `${p.done || 0} of ${p.total} asked from your server`
      // Through the relay, which exit is being asked to carry an upload.
      : (p.phase === 'starting' && p.city) ? p.city
        : p.phase === 'account' ? (p.label || '') : '';
  setStatus('CONNECTING', 'busy', STAGES[p.phase] || 'Working', detail);
};

window.onConnected = (status) => {
  if (state.acctMoved) { state.acctMoved = false; acctRefresh(); }
  state.mode = 'on';
  state.blocked = false;
  // Came up over a block the kill switch left and could not lift: what uses
  // the Windows proxy works, and nothing else does until it is lifted.
  if (status.exitWarning) setHint(status.exitWarning, true);
  // The status carries the port it is really on, and after a move that is
  // the newer of the two answers - this one comes from the engine, while
  // state.port is whatever the last painted sheet was told.
  if (status.port) state.port = status.port;
  const e = status.exit || {};
  const seen = e.seen_as || {};

  // Until the independent check answers there is no verified exit address,
  // and e.ip is the PROXY's address, not the one websites see - they differ.
  // Showing it here would put a number under "Seen as" that nothing has
  // checked, which is the one thing this readout must never do.
  const confirmed = seen.ip || null;
  const measured = (seen.country || '').toLowerCase();
  const claimed = (e.country || '').toLowerCase();
  const place = measured ? nameOf(measured) : nameOf(claimed);
  // Where the traffic really leaves, for the flag behind the screen and the
  // card when the pick was "whichever answers first".
  state.live = { code: canonCode(measured || claimed) };

  setIp($('exitIp'), confirmed || (e.unconfirmed ? 'unconfirmed' : 'checking…'),
        !!confirmed);
  $('exitPlace').textContent = measured ? place : `${place} (checking)`;
  // How long it has been up, ticking beside the place - the desktop's
  // version of the Android notification's timer.
  state.since = status.since || Date.now() / 1000;
  setStatus('CONNECTED', 'on',
            `${place}<span class="status__clock mono" id="statusClock"></span>`,
            e.host || '');
  paintClock();
  lanPane.refresh();
  $('detIn').textContent = `${e.ip || '—'}:443`;
  $('detOut').textContent = confirmed || '—';
  $('detVia').textContent = e.host || '—';

  setHint(measured && claimed && measured !== claimed
    ? `Sold as ${nameOf(claimed)}, but its traffic really comes out in ${place}. What websites see is the second one.`
    : (e.unconfirmed
        ? 'Connected, but the independent check did not answer. If pages load, it is fine.'
        : (state.systemProxy
            ? 'Everything on this PC now goes through this connection.'
            : `Serving on 127.0.0.1:${state.port}. Windows was left alone, so point what you want at it.`)));
  render();
  // The push comes once a second; this is so a window opened onto a
  // connection that was already up does not sit with an empty meter for the
  // first of those seconds.
  window.pywebview.api.traffic().then(window.onTraffic, () => {});
};

function clockText(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const two = (n) => String(n).padStart(2, '0');
  const h = Math.floor(s / 3600), m = Math.floor(s / 60) % 60;
  return h ? `${h}:${two(m)}:${two(s % 60)}` : `${m}:${two(s % 60)}`;
}

function paintClock() {
  const el = document.getElementById('statusClock');
  if (!el || state.mode !== 'on' || !state.since) return;
  el.textContent = clockText(Date.now() / 1000 - state.since);
}
setInterval(paintClock, 1000);

window.onFailed = (err) => {
  // A limit found is written onto the account too, and the roster shows it.
  if (state.acctMoved || err.kind === 'windscribe-limit') {
    state.acctMoved = false;
    acctRefresh();
  }
  state.mode = 'fail';
  setIp($('exitIp'), '—', false);
  $('exitPlace').textContent = 'not connected';
  setStatus('FAILED', 'fail', 'Could not connect', '');
  const say = {
    'all-refused': (() => {
      // What the servers said, when the engine kept it: "6 timed out,
      // 2 filtered" is this line blocking the place, where waiting helps
      // less than another location does.
      const why = (err.detail || '').replace(/^all-refused:?\s*/, '');
      const line = /timed out|filtered/.test(why) && !/refused|other/.test(why);
      if (state.picked === 'auto') {
        return 'No server accepted just now'
          + (why ? ` (${why})` : '') + '. '
          + (line ? 'This line may be blocking them: try again later.'
                  : 'Try again in a moment.');
      }
      return `No ${nameOf(state.picked)} server accepted just now`
        + (why ? ` (${why})` : '') + '. '
        + (line ? 'This line may be blocking them: choose another location, or try again later.'
                : 'Try again, or let it take whichever answers first.');
    })(),
    // Not the same failure as the one above, and the wrong advice for it.
    // A 407 is the account being turned away, and it is the same account at
    // every address - so every exit saying it is one fact repeated, not a
    // bad moment. "Wait and try again" was what this used to say, and
    // waiting is the one thing that cannot help.
    'credentials-refused':
      // The count comes from the engine, which is the only thing that knows
      // it, and it is the whole of the evidence - one exit refusing proves
      // nothing, thirty of them proves this.
      `${(err.detail || '').replace(/^credentials-refused:\s*/, '')
        || 'Every server turned this account away'}. `
      + 'So this is the account rather than the servers. Check the service '
      + 'username and password on the provider\'s manual-setup page — they '
      + 'are not the email you log in with, and they change when you reset '
      + 'them there.',
    // Windscribe's API said why every server refused: the account is past
    // its allowance - a used-up free month, a lapsed Pro plan, a ban. The
    // sentence is the backend's, with the numbers and the reset date in it.
    'windscribe-limit':
      (err.detail || '').replace(/^windscribe-limit:\s*/, '')
      || 'This Windscribe account has used up what it is allowed.',
    'no-servers': 'No servers in that folder for that country.',
    // Every server here said 407, but servers elsewhere took the same
    // account a moment later: so it is this place, and the password is fine.
    'place-refused':
      `${(err.detail || '').replace(/^place-refused:\s*/, '')
        || 'Every server here turned this account away'}, but servers `
      + 'elsewhere accept it - so it is this place, not your password. '
      + 'Choose another location, or try this one again later.',
    // The servers are there, but only a provider that is switched off (or
    // has no account just now) runs them - so the fix is in Accounts, not
    // in the list.
    'provider-off': (() => {
      const who = (err.detail || '').replace(/^provider-off:\s*/, '').split(',')
        .filter(Boolean).map(p => PROVIDER_NAMES[p] || p);
      const names = who.join(' and ') || 'Another provider';
      return `Only ${names} has servers there, and it is switched off or has `
        + 'no account. Turn it on in Settings → Accounts, or choose another '
        + 'location.';
    })(),
    'no-credentials': 'The username and password file is missing, so there is nothing to sign in with.',
    // Its own message, because the fix is a different one: these exits were
    // fetched from Windscribe and only its credential opens them, and that
    // credential is signed in for rather than typed.
    'no-windscribe-credentials':
      'These are Windscribe servers, and there is no Windscribe credential on '
      + 'file. Sign in to Windscribe in Settings.',
    'no-nordvpn-credentials':
      'These are NordVPN servers, and there is no NordVPN credential on '
      + 'file. Sign in to NordVPN in Settings.',
    'no-firefox-credentials':
      'These are Firefox VPN servers, and nobody is signed in to Firefox VPN. '
      + 'Sign in in Settings.',
    'cancelled': 'Cancelled.',
    'did-not-start': 'The connection opened but did not come up. Try once more.',
    // Not "try once more", because trying again is the one thing that cannot
    // work: something else holds the port and will go on holding it. Almost
    // always a second copy of this app - quitting it from its tray is what
    // puts the port back and puts Windows back with it.
    'port-taken': `Port ${err.port || 'the one in Settings'} is held by `
      + 'something else, most likely another copy of this app that is still '
      + 'running. Quit that one from its tray icon, or give this one a '
      + 'different port in Settings, and connect again.',
    // Only from a port change: the old worker was stopped and the new one
    // never answered, so there is nothing up and the sheet has the detail.
    'moved-and-died': 'The port changed, but the connection did not come back up on it. Connect again.',
    // Settings says to reach the servers through a proxy of your own, and
    // that proxy is not taking connections - the servers were never asked.
    'upstream-proxy': `Could not connect: ${(err.detail || '')
      .replace(/^upstream-proxy:\s*/, '')}. Start it, or set the proxy to `
      + 'lookups only in Proxy & sharing.',
    // The upstream relay: the server itself, or its API choosing the exit.
    'relay-down': `Your relay did not answer: ${(err.detail || '')
      .replace(/^relay-down:\s*/, '')}. Turn the relay off to connect `
      + 'without it, or test it in Settings → Upstream relay server.',
    // Not the server at all: antivirus would not let the client program on
    // this PC start. Saying "did not answer" here sent people to check a
    // server that was fine.
    'relay-blocked': `Windows security blocked ${(err.detail || '')
      .replace(/^relay-blocked:\s*/, '') || 'the relay client'} from running, `
      + 'so the relay could not start. Your server is not the problem. Allow '
      + 'it in Windows Security → Protection history, or turn the relay off '
      + 'to connect without it.',
    // The server answering and refusing is one thing; the request never
    // getting there is another, and "would not take" blamed the server for
    // a connection this PC or the line had cut.
    // The server is up and could not carry anything to the exit asked for:
    // its own network filters it, or nothing came back through it. The
    // detail is already a sentence about which.
    'relay-exit': `Your relay is up, but ${(err.detail || '')
      .replace(/^relay-exit:\s*/, '')}.`,
    'relay-api': (() => {
      const why = (err.detail || '').replace(/^relay-api:\s*/, '');
      return /^the server (answered|refused)/.test(why)
        ? `Your relay is up, but it would not take the exit: ${why}.`
        : `Your relay is up, but setting the exit on it failed: ${why}.`;
    })(),
  };
  // A failure without its own sentence says what it was, rather than
  // "try once more" over a reason nobody gets to read.
  const why = (err.detail || '').trim();
  const reset = wantsReset(err);
  const msg = (say[err.kind]
    || (why ? `Could not connect: ${why.slice(0, 160)}` : 'Could not connect. Try once more.'))
    + (reset ? ' If it keeps happening, try Settings → Reset network.' : '');
  // The reason under the word, where the eye already is after pressing
  // Connect - it used to go only behind the bell, and the screen said
  // "Could not connect" over a sentence that said why. Its first sentence
  // here, the whole of it on hover and a click away in the messages.
  const first = (msg.match(/^.*?[.!?](?=\s|$)/) || [msg])[0];
  const where = $('statusWhere');
  where.textContent = first;
  where.title = msg;
  where.dataset.why = '1';
  setHint(msg, err.kind !== 'cancelled');
  if (err.kind === 'upstream-proxy' && !err.blocked) {
    const where = ((err.detail || '').match(/\(([^()]+:\d+)\)\s*$/) || [])[1] || '';
    proxyAsk($('act'), where, 'Connect', connectDirectOnce, onAct);
  } else if (reset) {
    resetAsk($('act'), onAct);
  }
  state.blocked = !!err.blocked;
  if (err.blocked) {
    setStatus('BLOCKED', 'fail', first, '');
    $('statusWhere').title = msg;
    $('statusWhere').dataset.why = '1';
    setHint('The kill switch is still holding the line from the last connection. '
      + 'Pick another location, or press Disconnect to let the internet back.');
  }
  render();
};

$('statusWhere').addEventListener('click', () => {
  if ($('statusWhere').dataset.why) notesPanel(true);
});

/* Something the backend noticed on its own, with nowhere else to say it -
   how much of a free Windscribe month is gone, say. Into the messages. */
window.onNotice = (n) => setHint((n && n.text) || '', !!(n && n.bad));

window.onDisconnected = (info, locked) => {
  state.mode = 'off';
  state.ended = true;
  state.live = null;
  state.blocked = false;
  setIp($('exitIp'), '—', false);
  $('exitPlace').textContent = 'not connected';
  setStatus(idleWord(), 'off', locked ? 'Offline until you connect' : '', '');
  const routed = info && info.minutes
    ? ` Routed for ${info.minutes} minute${info.minutes === 1 ? '' : 's'}.` : '';
  setHint(locked
    ? `Disconnected. The lock is on, so this PC stays offline until you connect or turn it off.${routed}`
    : `Windows is back to normal.${routed}`);
  render();
  lanPane.refresh();
};

/* The kill switch at work: the connection went, and Windows is left pointed
   at Relay on purpose so nothing leaves on the bare line. The button reads
   Disconnect - the one way to let the internet back - and picking a place
   reconnects. */
function showBlocked(why) {
  state.mode = 'off';
  state.blocked = true;
  state.live = null;
  setIp($('exitIp'), '—', false);
  $('exitPlace').textContent = 'blocked';
  setStatus('BLOCKED', 'fail', why || 'The connection dropped. Nothing goes out until you reconnect', '');
  render();
}

window.onBlocked = (b) => {
  const how = b && b.reason === 'adapter'
    ? 'The tunnel stopped, and Windows Firewall is holding everything but Relay.'
    : 'The connection dropped.';
  showBlocked(how.replace(/\.$/, '') + ' — nothing leaves until you reconnect');
  setHint(`${how} The kill switch is keeping your own address hidden: pick a location to reconnect, or press Disconnect to let the internet back.`, true);
};

/* It went by itself and the kill switch is off: Windows is back as
   Disconnect would leave it, and the page says the connection is gone. */
window.onDropped = () => {
  state.blocked = false;
  window.onDisconnected(null);
  setStatus('DROPPED', 'fail', 'The connection went by itself', '');
  setHint('The connection dropped, and Windows went back to your own line (the kill switch is off).', true);
};

/* The exit watch (main.Api._watch_exit). Still connected the whole time it
   looked, so neither of these changes the state: they say why the place
   changed by itself, or why it did not when it could not. */
window.onExitSwitched = (s) => {
  const was = (s && s.from) ? s.from : 'The server you were on';
  // The one picked by hand, swapped on the way in (Api._through_relay).
  if (s && s.why === 'throttled') {
    setHint(`${was} answers your server but carries almost nothing from there, so Relay connected you through ${s.to || 'another server'} ${s.near || 'nearby'} instead.`);
    return;
  }
  setHint(`${was} stopped answering, so Relay moved you to another server in the same country.`);
};

window.onExitStalled = (s) => {
  const mins = (s && s.minutes) || 1;
  setHint(`The server stopped answering, and no other one here answered either, so your line may be down. Relay is staying put and will look again in ${mins} min. Pick a location to try now.`, true);
};

/* The Window screen: the tray menu's switches, plus keeping the connection
   when the window closes. Each flip is saved at once; the answer repaints
   the switches, so a refusal cannot leave one showing a lie. */
function paintWindowOptions(opts) {
  for (const sw of document.querySelectorAll('.toggle[data-option]')) {
    sw.setAttribute('aria-checked', String(!!opts[sw.dataset.option]));
  }
  paintDrag(!!opts.lockWindow);
}

/* There is no Windows frame: the header, and each sheet's heading, are what
   the window is dragged by - unless its position is locked, in which case
   they are just a header. pywebview looks the regions up on every press, so
   adding and removing the class is all locking takes. */
for (const h of document.querySelectorAll('.sheet__heading')) h.classList.add('drag-zone');

/* A sheet covers the whole window, header and all, so each one carries the
   window's own minimise and close in a strip along its top - the strip is
   also something to drag the window by. What's new is the exception: it
   floats as a card in the middle with the header still showing behind it,
   so its own close is the only one it needs - given the strip, it showed a
   minimise and two crosses. */
for (const sheet of document.querySelectorAll('dialog.sheet:not(.sheet--notes)')) {
  const bar = document.createElement('div');
  bar.className = 'winbar drag-zone';
  for (const [label, icon, act, extra] of [
    ['Minimise', '#i-minus', () => window.pywebview.api.minimizeWindow(), ''],
    ['Close', '#i-x', closeRequest, ' icon--shut'],
  ]) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = `icon icon--win${extra}`;
    // Named for the window, so it is never mistaken for the sheet's own
    // close button by a screen reader or by anything finding buttons by name.
    b.setAttribute('aria-label', `${label} window`);
    b.innerHTML = `<svg class="ico" aria-hidden="true"><use href="${icon}"/></svg>`;
    b.addEventListener('click', act);
    bar.appendChild(b);
  }
  sheet.prepend(bar);
}

function paintDrag(locked) {
  state.dragLocked = !!locked;
  for (const el of document.querySelectorAll('.drag-zone')) {
    el.classList.toggle('pywebview-drag-region', !locked);
  }
}
paintDrag(false);

/* The window moves by any part of it that is not a control: a press on a
   card, a heading, empty space - but not on a button, a field, a switch, a
   row that picks something, or a scrollbar. Marked on the press itself, in
   the capture phase, so pywebview's own handler finds the region when the
   press reaches it; cleared again when the button comes up. */
const NOT_A_HANDLE = 'button, input, textarea, select, a, label, summary, '
  + '[role="button"], [role="switch"], [role="tab"], [contenteditable], '
  + '.toggle, .seg, .chip, .stepper, .rail, .star, .rowtest, .expand, '
  + '.row, .exit, .srow--go, .menu__row, .info, .info__bubble, canvas, #orbCanvas, .home-stage';
let dragMark = null;
window.addEventListener('mousedown', (e) => {
  if (e.button !== 0 || state.dragLocked) return;
  const t = e.target;
  if (!(t instanceof Element) || t.closest(NOT_A_HANDLE)) return;
  // A press on a scrollbar lands on the element that scrolls, beyond its
  // client area: that is scrolling, not moving the window.
  if (t.clientWidth && (e.offsetX > t.clientWidth || e.offsetY > t.clientHeight)) return;
  if (t.classList.contains('pywebview-drag-region')) return;
  t.classList.add('pywebview-drag-region');
  dragMark = t;
}, true);
window.addEventListener('mouseup', () => {
  if (dragMark) { dragMark.classList.remove('pywebview-drag-region'); dragMark = null; }
}, true);

$('winMin').addEventListener('click', () => window.pywebview.api.minimizeWindow());
$('winClose').addEventListener('click', () => closeRequest());

window.onWindowOptions = (opts) => paintWindowOptions(opts || {});

for (const sw of document.querySelectorAll('.toggle[data-option]')) {
  sw.addEventListener('click', async () => {
    const on = sw.getAttribute('aria-checked') !== 'true';
    sw.setAttribute('aria-checked', String(on));
    const r = await window.pywebview.api.setWindowOption(sw.dataset.option, on);
    if (r && r.window) paintWindowOptions(r.window);
  });
}

$('keepOnClose').addEventListener('click', async () => {
  const sw = $('keepOnClose');
  const on = sw.getAttribute('aria-checked') !== 'true';
  sw.setAttribute('aria-checked', String(on));
  const r = await window.pywebview.api.setKeepOnClose(on);
  if (r) sw.setAttribute('aria-checked', String(!!r.keepOnClose));
});

/* The tray menu asks through here instead of calling the API itself, so that
   connecting from it walks the same steps as the button - the busy state,
   the stages, switching away from a connection already up - and the window
   says the same thing afterwards. Off the call stack, because the caller is
   a synchronous evaluate_js and these are async and take seconds. */
window.onTray = (ask) => {
  setTimeout(() => {
    if (ask.do === 'act') onAct();
    else if (ask.do === 'pick' && ask.code) choose(ask.code);
  }, 0);
};

window.onRealIp = (info) => {
  state.realIp = info && info.ip;
  if (info && info.country) { state.realCc = String(info.country).toLowerCase(); render(); }
  setIp($('realIp'), (info && info.ip) || 'unknown', true);
  $('realPlace').textContent = (info && info.country)
    ? nameOf(info.country) : 'could not check';
};

/* ----------------------------------------------------------------- flux */

/* The meter under the core: how much has gone each way, and how fast it is
   going right now.

   Every number here came from the worker process, which counts the bytes it
   forwards. Nothing on this page adds anything up - the totals are read, not
   accumulated - so a window closed and reopened onto a live connection shows
   the same figures it would have shown had it never been away.

   Kilobytes are 1024 here, not 1000. This is the one app on the machine
   whose numbers a person will hold up next to Explorer's and Task Manager's,
   and being right by the standard while disagreeing with everything they can
   compare against is a way of being wrong. */

const BYTE_UNITS = ['B', 'KB', 'MB', 'GB', 'TB'];

/* Three significant figures, always - 4.82 MB, 48.2 MB, 482 MB - so the
   figure stays the same width as it grows and the eye is not dragged sideways
   once a minute by a column that got longer. Bytes are whole: there is no
   such thing as 4.82 bytes. */
function splitBytes(n) {
  let value = Math.max(0, n || 0);
  let unit = 0;
  while (value >= 1024 && unit < BYTE_UNITS.length - 1) { value /= 1024; unit += 1; }
  const digits = unit === 0 ? 0 : (value >= 100 ? 0 : (value >= 10 ? 1 : 2));
  return [value.toFixed(digits), BYTE_UNITS[unit]];
}

/* Under half a kilobyte a second is a connection with nothing on it - a
   keep-alive, a clock sync - and printing "0 KB/s" for it invites the reader
   to wonder what broke. It did not break; nothing is being asked of it. */
function rateWords(bps) {
  if (!(bps > 512)) return 'idle';
  const [value, unit] = splitBytes(bps);
  return `${value} ${unit}/s`;
}

const flux = {
  el: $('flux'),
  canvas: $('fluxWave'),
  ctx: null,
  legs: null,
  live: false,

  /* One point per reading and not one more. An earlier version of this drew
     ten points a second by interpolating between readings and then rolled a
     travelling sine over the result to keep it moving. It looked like the
     sea, which is exactly what was wrong with it: every crest on screen was
     something this file had invented, and a meter that decorates its own
     line has stopped being a meter.

     So the structure here is the plain one, done properly. Three things,
     each doing one job:

       - a filter, so the line is calm. An exponential moving average over
         the readings, which is what every throughput graph worth reading
         uses and which is a statement about the data rather than an effect
         laid over it.
       - an interpolation, so the line is smooth. Monotone cubic - Fritsch
         and Carlson's - which passes through every point exactly and cannot
         overshoot between them. A Catmull-Rom or a plain quadratic will
         invent a bump wherever the data turns sharply, and an invented bump
         is the same lie as the sine was, just quieter.
       - a scroll, so the line is alive. Sub-pixel, from the clock, so it
         glides continuously between readings that arrive once a second.

     Nothing moves that the connection did not move. */
  span: 60,                  /* a minute of readings, at one a second */
  every: 1000,               /* how far apart they are meant to be */
  pts: [],                   /* the filtered readings, newest last */
  at: 0,                     /* when the newest one landed */

  /* How much of each new reading to believe at once. Two thirds: enough that
     a real change shows up inside two seconds, little enough that the
     second-to-second jitter of a download does not shake the line. */
  SMOOTH: 0.66,

  /* What is on screen against what was last reported. Readings land once a
     second and bytes do not arrive in once-a-second lumps, so the figures
     are walked toward the truth rather than dropped onto it. */
  shown: { down: 0, up: 0, downRate: 0, upRate: 0 },
  want: { down: 0, up: 0, downRate: 0, upRate: 0 },

  /* Each half of the band is scaled to its own peak. Shared, upload would be
     a flat line under every download that ever happened - true, and useless
     to have drawn. The two totals beside it are what carry the magnitudes;
     the wave carries the shape. */
  peak: { down: 32768, up: 8192 },
  floor: { down: 32768, up: 8192 },

  frame: null,
  said: {},
  box: { w: 0, h: 0 },
  ink: null,
  drawn: 0,

  arm() {
    if (!this.legs) {
      this.legs = {
        down: this.dress('fluxDownSum'),
        up: this.dress('fluxUpSum'),
        downRate: $('fluxDownRate'),
        upRate: $('fluxUpRate'),
      };
      this.ctx = this.canvas.getContext('2d');
      // Both of these are layout reads, and the loop below writes text on
      // the way past. Reading the canvas's size and the palette inside the
      // frame meant a forced reflow every frame to learn two things that
      // change when the window is resized and never otherwise. The observer
      // reports the size when it changes; the palette is read once.
      const skin = getComputedStyle(this.el);
      this.ink = {
        down: skin.getPropertyValue('--flux-down').trim() || '#61efbf',
        up: skin.getPropertyValue('--flux-up').trim() || '#9c8cff',
      };
      new ResizeObserver((seen) => {
        const r = seen[0].contentRect;
        this.box = { w: Math.round(r.width), h: Math.round(r.height) };
      }).observe(this.canvas);
      const now = this.canvas.getBoundingClientRect();
      this.box = { w: Math.round(now.width), h: Math.round(now.height) };
    }
    if (this.live) return;
    this.live = true;
    // Filled with silence rather than started empty. An empty buffer draws a
    // stub of a line in the right-hand corner and nothing else for the first
    // minute, which looks like an instrument that has not warmed up. Zeroes
    // are also the truth: the route came up a moment ago and nothing had
    // gone through it before that.
    this.pts = Array.from({ length: this.span }, () => ({ d: 0, u: 0 }));
    this.at = performance.now();
    this.shown = { down: 0, up: 0, downRate: 0, upRate: 0 };
    this.want = { down: 0, up: 0, downRate: 0, upRate: 0 };
    this.peak = { down: this.floor.down, up: this.floor.up };
    this.said = {};
    this.el.dataset.live = 'true';
    this.paint();
    this.run();
  },

  /* The digits and the unit are separate elements so the unit can be set
     smaller without the number being set in two sizes. Built once here
     rather than written into the page as markup on every reading - a
     figure that changes once a second is not a place to be reparsing HTML. */
  dress(id) {
    const host = $(id);
    host.textContent = '';
    const digits = document.createElement('span');
    const unit = document.createElement('i');
    unit.className = 'flux__unit';
    host.append(digits, unit);
    return { digits, unit };
  },

  stop() {
    if (!this.live) return;
    this.live = false;
    this.el.dataset.live = 'false';
    if (this.frame) { cancelAnimationFrame(this.frame); this.frame = null; }
    setFlow(0);
  },

  /* A reading from the worker: one point on the line, filtered, and the two
     totals, which are the worker's own count and are simply believed. */
  take(t) {
    this.arm();
    const down = Math.max(0, t.downRate || 0);
    const up = Math.max(0, t.upRate || 0);
    const was = this.pts[this.pts.length - 1] || { d: 0, u: 0 };
    this.pts.push({ d: was.d + (down - was.d) * this.SMOOTH,
                    u: was.u + (up - was.u) * this.SMOOTH });
    while (this.pts.length > this.span) this.pts.shift();
    this.at = performance.now();

    this.want = { down: t.down || 0, up: t.up || 0, downRate: down, upRate: up };
    // A total that went backwards is a new worker on a new port, not a
    // correction - there is nothing to ease toward, so it is taken whole.
    if (this.want.down < this.shown.down) this.shown.down = this.want.down;
    if (this.want.up < this.shown.up) this.shown.up = this.want.up;
    setFlow(pace(down + up));
    if (slowMotion.matches) { this.settle(1); this.paint(); }
  },

  /* Walk the shown figures toward the reported ones. `k` is how much of the
     remaining gap to close, worked out from the frame time so the pace is
     the same whether this is running at 30fps or 144. */
  settle(k) {
    for (const key of ['down', 'up', 'downRate', 'upRate']) {
      const gap = this.want[key] - this.shown[key];
      this.shown[key] += Math.abs(gap) < 0.5 ? gap : gap * k;
    }
  },

  paint() {
    const [dn, dunit] = splitBytes(this.shown.down);
    const [un, uunit] = splitBytes(this.shown.up);
    this.say('down', this.legs.down.digits, dn);
    this.say('dunit', this.legs.down.unit, dunit);
    this.say('up', this.legs.up.digits, un);
    this.say('uunit', this.legs.up.unit, uunit);
    this.say('drate', this.legs.downRate, rateWords(this.shown.downRate));
    this.say('urate', this.legs.upRate, rateWords(this.shown.upRate));
    this.draw();
  },

  /* Written only when it changed. At sixty frames a second, assigning six
     identical strings back into the document is sixty layout invalidations
     an app spends on nothing. */
  say(key, el, text) {
    if (this.said[key] === text) return;
    this.said[key] = text;
    el.textContent = text;
  },

  run() {
    if (slowMotion.matches) return;
    let last = performance.now();
    const tick = (now) => {
      this.frame = requestAnimationFrame(tick);
      if (!this.live) return;
      if (document.hidden) { last = now; return; }
      const dt = Math.min(now - last, 250) / 1000;
      last = now;
      this.settle(1 - Math.exp(-dt * 7));
      this.paint();
    };
    this.frame = requestAnimationFrame(tick);
  },

  draw() {
    const ctx = this.ctx;
    if (!ctx) return;
    const { w, h } = this.box;
    if (!w || !h) return;
    const dpr = Math.min(devicePixelRatio || 1, 2);
    if (this.canvas.width !== w * dpr || this.canvas.height !== h * dpr) {
      this.canvas.width = w * dpr;
      this.canvas.height = h * dpr;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    /* The rule sits low, not in the middle. Download gets three fifths of
       the band because download is what the question is usually about. */
    const rule = Math.round(h * 0.62) + 0.5;
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.075)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, rule);
    ctx.lineTo(w, rule);
    ctx.stroke();

    /* The scale is eased, and asymmetrically: it reaches a new peak in about
       a second and lets go of an old one over the best part of a minute. A
       scale that tracked the peak exactly would rescale the whole line the
       moment the tallest point in it scrolled off the left-hand edge, which
       reads as the line twitching for no reason. */
    const dt = Math.min(0.25, (performance.now() - this.drawn) / 1000) || 0;
    this.drawn = performance.now();
    for (const [key, pick] of [['down', (s) => s.d], ['up', (s) => s.u]]) {
      let top = 0;
      for (let i = 0; i < this.pts.length; i += 1) {
        top = Math.max(top, pick(this.pts[i]));
      }
      const target = Math.max(this.floor[key], top * 1.15);
      const k = 1 - Math.exp(-dt * (target > this.peak[key] ? 3 : 0.35));
      this.peak[key] += (target - this.peak[key]) * k;
    }

    /* How far between two readings we are. The whole line is shifted left by
       this much of one step, which is what makes it glide rather than jump
       once a second. */
    const frac = slowMotion.matches
      ? 0 : Math.min(1, (performance.now() - this.at) / this.every);
    const step = w / (this.span - 1);

    this.band(ctx, w, rule, rule - 3, (s) => s.d, this.peak.down,
              this.ink.down, 0.34, 0.92, step, frac, -1);
    this.band(ctx, w, rule, h - rule - 2, (s) => s.u, this.peak.up,
              this.ink.up, 0.24, 0.76, step, frac, 1);

    /* Where the line is now. The one lit thing in the band, and the only
       reason the eye knows which end is the present. */
    const head = this.pts[this.pts.length - 1];
    if (!slowMotion.matches && head && head.d > 512) {
      const y = rule - Math.min(1, head.d / this.peak.down) * (rule - 3);
      ctx.fillStyle = this.ink.down;
      ctx.shadowColor = this.ink.down;
      ctx.shadowBlur = 7;
      ctx.beginPath();
      ctx.arc(w - frac * step, y, 1.6, 0, Math.PI * 2);
      ctx.fill();
      ctx.shadowBlur = 0;
    }

    /* The trace comes out of nothing on the left rather than being sliced
       off by the edge of the canvas. */
    const fade = ctx.createLinearGradient(0, 0, w * 0.24, 0);
    fade.addColorStop(0, 'rgba(0, 0, 0, 1)');
    fade.addColorStop(1, 'rgba(0, 0, 0, 0)');
    ctx.globalCompositeOperation = 'destination-out';
    ctx.fillStyle = fade;
    ctx.fillRect(0, 0, w * 0.24, h);
    ctx.globalCompositeOperation = 'source-over';
  },

  /* One direction: a filled area off the rule with the trace on top of it.
     `sign` is -1 for the half that grows upward and 1 for the half that
     hangs below, which is the only difference between them. */
  band(ctx, w, rule, room, pick, peak, colour, wash, ink, step, frac, sign) {
    const n = this.pts.length;
    if (n < 2) return;
    const ys = new Array(n);
    for (let i = 0; i < n; i += 1) {
      ys[i] = rule + sign * Math.min(1, pick(this.pts[i]) / peak) * room;
    }
    // The newest reading sits on the right-hand edge the moment it lands and
    // has slid one step left by the time the next one does.
    const x0 = w - (n - 1) * step - frac * step;

    const trace = () => {
      ctx.beginPath();
      curve(ctx, x0, step, ys);
    };

    const grad = ctx.createLinearGradient(0, rule + sign * room, 0, rule);
    grad.addColorStop(0, tint(colour, wash));
    grad.addColorStop(1, tint(colour, 0));
    trace();
    // Closed along the rule. The last point is up to one step short of the
    // right edge while a reading is in flight, so the fill is carried across
    // that gap flat rather than sloping down into the corner.
    ctx.lineTo(w, ys[n - 1]);
    ctx.lineTo(w, rule);
    ctx.lineTo(x0, rule);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    trace();
    ctx.lineTo(w, ys[n - 1]);
    ctx.strokeStyle = tint(colour, ink);
    ctx.lineWidth = 1.25;
    ctx.lineJoin = 'round';
    ctx.lineCap = 'round';
    ctx.stroke();
  },
};

/* Monotone cubic through evenly spaced points - Fritsch & Carlson, 1980.
   The tangent at each point is the average of the slopes either side of it,
   then held back to three times the smaller of the two; that limit is the
   whole trick, and it is what stops the curve rising above a peak or dipping
   below a trough that the data never went to.

   The alternative - a Catmull-Rom, or the quadratic-through-midpoints that
   is the usual two-line answer - is smoother to write and wrong in exactly
   the way that matters here: it overshoots. On a graph whose entire job is
   to say how much went through, a curve that bulges past the highest reading
   is drawing traffic that never happened. */
function curve(ctx, x0, step, ys) {
  const n = ys.length;
  const slope = new Array(n - 1);
  for (let i = 0; i < n - 1; i += 1) slope[i] = (ys[i + 1] - ys[i]) / step;

  const m = new Array(n);
  m[0] = slope[0];
  m[n - 1] = slope[n - 2];
  for (let i = 1; i < n - 1; i += 1) {
    if (slope[i - 1] * slope[i] <= 0) {
      m[i] = 0;                       /* a turning point stays a turning point */
    } else {
      const t = (slope[i - 1] + slope[i]) / 2;
      const cap = 3 * Math.min(Math.abs(slope[i - 1]), Math.abs(slope[i]));
      m[i] = Math.sign(t) * Math.min(Math.abs(t), cap);
    }
  }

  ctx.moveTo(x0, ys[0]);
  const third = step / 3;
  for (let i = 0; i < n - 1; i += 1) {
    const x = x0 + i * step;
    ctx.bezierCurveTo(x + third, ys[i] + m[i] * third,
                      x + step - third, ys[i + 1] - m[i + 1] * third,
                      x + step, ys[i + 1]);
  }
}

/* #61efbf at four tenths. Written out rather than handed to the canvas as a
   colour with an alpha channel, because the palette is authored as six-digit
   hex in the stylesheet and reading it back is the only way these stay in
   step with it. */
function tint(hex, alpha) {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return hex;
  const n = parseInt(m[1], 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

/* How hard the line is working, from nothing to flat out, on a log scale -
   the difference between silence and a trickle matters as much as the
   difference between a trickle and a torrent, and on a straight scale the
   first one is invisible. Full at about sixteen megabytes a second. */
function pace(bps) {
  return Math.max(0, Math.min(1, Math.log10(1 + bps / 2048) / Math.log10(8193)));
}

/* The core answers the meter. The shader reads this to quicken the goo and
   the stylesheet reads it to swell the two satellites - so the connection
   visibly works harder without a second number being printed anywhere. */
function setFlow(v) {
  window.__flow = v;
  $('hero').style.setProperty('--flow', v.toFixed(3));
}

const slowMotion = matchMedia('(prefers-reduced-motion: reduce)');

window.onTraffic = (t) => {
  if (window.netRing) window.netRing.feed(t && t.live && state.mode === 'on' ? t : null);
  if (!t || !t.live || state.mode !== 'on') {
    flux.stop();
    $('logOpen').dataset.live = 'false';
    return;
  }
  flux.take(t);
  // The dot on the header icon, so the log announces itself as somewhere
  // worth looking without anything being opened to find that out.
  $('logOpen').dataset.live =
    String((t.downRate || 0) + (t.upRate || 0) > 512);
};

/* ------------------------------------------------------------------ log */

/* What is using the connection, and where it went.

   Every row came from the worker's ledger, which counts the same bytes the
   meter counts, at the same moment and under the same lock. Nothing here is
   estimated and nothing is inferred from anything else on the page.

   Two groupings over the one set of rows. The worker keys its ledger by
   destination *and* program together, which is what makes both possible
   without asking it twice: grouped one way it says where the traffic went,
   grouped the other it says what sent it. A single flat list would have had
   to pick one of those questions and leave the other unanswered.

   Hostnames and program names are whatever a program on this machine asked
   for, so they are put into the page as text nodes and never as markup. */

const log = {
  by: 'host',            /* or 'app' */
  poll: null,
  rows: [],
  open: false,

  show() {
    if (this.open) return;
    this.open = true;
    $('log').showModal();
    this.slide();
    this.pull();
    // The worker rewrites the list every other second, so asking faster
    // would be reading the same answer twice.
    this.poll = setInterval(() => this.pull(), 2000);
  },

  hide() {
    this.open = false;
    clearInterval(this.poll);
    this.poll = null;
    shut($('log'));
  },

  async pull() {
    let said = null;
    try {
      said = await window.pywebview.api.hosts();
    } catch (err) {
      said = null;
    }
    if (!this.open) return;
    this.rows = (said && said.live && said.rows) || [];
    this.draw(said);
  },

  group() {
    if (this.by === 'host') {
      // Already one row per destination and program. Rows for the same host
      // from two different programs are folded together here, and the
      // programs become the caption.
      return this.fold((r) => r.host, (r) => r.app);
    }
    return this.fold((r) => r.app || 'Not identified', (r) => r.host);
  },

  /* Rows keyed by `name`, remembering the distinct `other` values that went
     into each - which is what the second line of the row says. */
  fold(name, other) {
    const out = new Map();
    for (const r of this.rows) {
      const key = name(r);
      let g = out.get(key);
      if (!g) {
        g = { key, up: 0, down: 0, hits: 0, live: 0, others: new Set() };
        out.set(key, g);
      }
      g.up += r.up;
      g.down += r.down;
      g.hits += r.hits;
      g.live += r.live;
      const o = other(r);
      if (o) g.others.add(o);
    }
    return [...out.values()].sort((a, b) => (b.up + b.down) - (a.up + a.down));
  },

  draw(said) {
    const list = $('logList');
    const groups = this.group();
    list.textContent = '';

    if (!groups.length) {
      const p = document.createElement('p');
      p.className = 'lnone';
      p.textContent = said && said.live
        ? 'Nothing has gone through yet. Open something and it will show up here.'
        : 'Nothing is routed right now. Connect, and this fills in as your programs start talking.';
      list.append(p);
      $('logSum').textContent = '—';
      $('logFoot').textContent = '';
      $('logOpen').dataset.live = 'false';
      return;
    }

    const top = groups[0].up + groups[0].down;
    let up = 0;
    let down = 0;
    let live = 0;
    for (const g of groups) { up += g.up; down += g.down; live += g.live; }

    // Short words and no spaces inside the figures. This shares a line with
    // the two tabs in a 400px window, and the first thing that went was the
    // upload total off the right-hand end where nobody could see it had.
    const [dn, du] = splitBytes(down);
    const [un, uu] = splitBytes(up);
    $('logSum').textContent =
      `${groups.length} ${this.by === 'host' ? 'hosts' : 'programs'}`
      + `  ·  ↓${dn}${du}  ↑${un}${uu}`;
    $('logOpen').dataset.live = live > 0 ? 'true' : 'false';

    for (const g of groups) list.append(this.row(g, top));

    // Said only when it is true. The worker keeps the hundred busiest pairs
    // and nothing else, and a list that quietly stopped at a hundred while
    // looking complete is the kind of thing this app is meant not to do.
    //
    // Counted in the worker's own rows rather than in the groups above: the
    // groups fold two rows into one wherever a host was reached by two
    // programs, so a number taken from them would not be the number the
    // worker left out.
    const missing = ((said && said.total) || 0) - this.rows.length;
    $('logFoot').textContent = missing > 0
      ? `${missing} quieter ${missing === 1 ? 'one is' : 'ones are'} counted in the meter but not listed here.`
      : '';
  },

  row(g, top) {
    const el = document.createElement('div');
    el.className = 'lrow';
    el.style.setProperty('--share',
      `${Math.max(1.5, ((g.up + g.down) / (top || 1)) * 100).toFixed(1)}%`);

    const name = document.createElement('p');
    name.className = 'lrow__name';
    if (g.live > 0) {
      const dot = document.createElement('i');
      dot.className = 'lrow__live';
      name.append(dot);
    }
    const who = document.createElement('span');
    who.className = 'lrow__who';
    who.textContent = g.key;
    name.append(who);

    const [sn, su] = splitBytes(g.up + g.down);
    const sum = document.createElement('p');
    sum.className = 'lrow__sum mono';
    sum.textContent = `${sn} ${su}`;

    const sub = document.createElement('p');
    sub.className = 'lrow__sub';
    sub.textContent = this.caption(g);

    const [dn, du] = splitBytes(g.down);
    const [un, uu] = splitBytes(g.up);
    const split = document.createElement('p');
    split.className = 'lrow__split mono';
    const d = document.createElement('b');
    d.textContent = `↓${dn}${du}`;
    const u = document.createElement('i');
    u.textContent = `↑${un}${uu}`;
    split.append(d, document.createTextNode('  '), u);

    el.append(name, sum, sub, split);
    return el;
  },

  /* The other half of the pair, and how many times it was asked for. One
     name when there is one, a count when there are several - "4 programs"
     says as much as four names would in a row that is 200px wide. */
  caption(g) {
    const many = g.others.size;
    const asked = `${g.hits} connection${g.hits === 1 ? '' : 's'}`;
    if (!many) {
      return this.by === 'host'
        ? `not identified · ${asked}` : asked;
    }
    if (many === 1) return `${[...g.others][0]} · ${asked}`;
    const what = this.by === 'host' ? 'programs' : 'destinations';
    return `${many} ${what} · ${asked}`;
  },

  pick(by) {
    if (this.by === by) return;
    this.by = by;
    for (const b of $('logPair').querySelectorAll('.pair__opt')) {
      b.setAttribute('aria-selected', String(b.dataset.by === by));
    }
    this.slide();
    this.draw({ live: true, total: this.rows.length });
  },

  /* The lit backing, moved to sit under whichever word is chosen. Measured
     rather than hard-coded: the two words are different lengths, and they
     are different lengths again in every language this is ever translated
     into. */
  slide() {
    const chosen = $('logPair').querySelector('[aria-selected="true"]');
    const bar = $('logPair').querySelector('.pair__slide');
    if (!chosen || !bar) return;
    bar.style.width = `${chosen.offsetWidth}px`;
    bar.style.transform = `translateX(${chosen.offsetLeft - 2}px)`;
  },
};

/* -------------------------------------------------------------- actions */

async function onAct() {
  if (state.mode === 'busy') {
    setStatus('CANCELLING', 'off', 'Stopping', '');
    await window.pywebview.api.cancel();
    return;
  }
  if (state.mode === 'on' || state.blocked) {
    setStatus('DISCONNECTING', 'off', 'Putting Windows back', '');
    const r = await window.pywebview.api.disconnect();
    if (r && r.held) {
      // The firewall's part would not lift (a refused UAC prompt): still
      // blocked, and said as that rather than "back to normal".
      showBlocked(r.error);
      return;
    }
    state.blocked = false;
    window.onDisconnected(r && r.session, r && r.locked);
    return;
  }
  // Nowhere chosen: choosing is the first step, and picking connects.
  if (!state.picked) { openPicker(); return; }
  proxyAskGone();
  state.mode = 'busy';
  render();
  setStatus('CONNECTING', 'busy', 'Looking for a server', '');
  setHint('');
  const r = await window.pywebview.api.connect(state.picked);
  if (!r.ok) { state.mode = 'off'; render(); }
}

/* The clipboard, and a brief mark on whatever was clicked to say so. Split
   from copyIp because the thing that gets the mark is not always the thing
   that holds the text - for the install command it is the button beside it. */
async function copyText(el, text) {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) {
    await window.pywebview.api.copy(text);
  }
  el.classList.add('copied');
  setTimeout(() => el.classList.remove('copied'), 700);
}

async function copyIp(el) {
  const text = (el.dataset.full || el.textContent || '').trim();
  if (!text || text === '—' || text === '…' || text === 'unknown') return;
  await copyText(el, text);
}

/* ------------------------------------------------------------ the way out */

/* One sentence each, and each one says what it costs as well as what it
   gives. A strip of three words with no explanation would make the middle
   and the right look like settings; they are three different machines
   carrying the traffic, and the difference is worth a line. */
const WAY_SAID = {
  surfshark: 'Surfshark’s own proxy. Nothing to set up, and every '
    + 'country below is available. Uploads are the catch — on this line '
    + 'they crawl or stall outright.',
};


/* Every provider the app knows, in the order they are shown. */
const PROVIDER_KEYS = ['surfshark', 'windscribe', 'nordvpn', 'firefox'];

/* Which ways out can work right now: a provider needs an account and its
   servers. */
function waysOpen() {
  // One way out for now - the provider's own servers. The chip draws itself
  // again once there is a second to choose between.
  const provider = !!state.hasCredentials && (state.serverCount || 0) > 0;
  return provider ? ['surfshark'] : [];
}

function paintWay() {
  const way = 'surfshark';
  state.way = way;
  const ready = true;

  if (state.serverCount !== undefined) {
    const open = waysOpen();
    for (const b of $('way').querySelectorAll('.seg__opt')) {
      b.hidden = !open.includes(b.dataset.way);
    }
    // One way left is nothing to choose, so the button is not drawn at all.
    $('wayChip').hidden = open.length < 2;
  }

  $('way').dataset.way = way;
  $('wayWrap').dataset.way = way;
  for (const b of $('way').querySelectorAll('.seg__opt')) {
    b.setAttribute('aria-pressed', String(b.dataset.way === way));
  }
  // The picker belongs to the two ways that have a country in them.
  document.querySelector('.stack').dataset.way = way;

  $('wayWhy').textContent = WAY_SAID[way];
  $('wayChipLabel').textContent = 'Provider';
  freshen($('wayChipLabel'), way);
  $('wayChip').querySelector('use').setAttribute('href', '#i-layers');
  $('wayChip').classList.toggle('is-bad', !ready);
  const note = $('wayNote');
  said(note, '');
  note.classList.remove('is-swapping');
  void note.offsetWidth;                       // restart it, do not queue it
  note.classList.add('is-swapping');
}

async function chooseWay(way) {
  // One way for now: nothing to save.
  if (way === state.way) return;
  state.way = way;
  paintWay();
}

/* ------------------------------------------------- how Windows is routed */

/* Under the switch that says whether Windows is routed, and out of reach
   while it is off: neither answer does anything then. Tunnel is out of reach
   in a copy with no sing-box.exe, unless it is somehow already chosen - then
   it stays pressable, so it can be chosen away from. */
function paintRouteWith() {
  const seg = $('routeWith');
  const off = !state.systemProxy;
  const busyNow = seg.dataset.busy === '1';
  seg.dataset.with = state.routeWith === 'tun' ? 'tun' : 'proxy';
  $('prefRouteWith').dataset.off = off ? '1' : '0';
  for (const b of seg.querySelectorAll('.seg__opt')) {
    b.setAttribute('aria-pressed', String(!off && b.dataset.with === seg.dataset.with));
    b.disabled = busyNow
      || (b.dataset.with === 'tun' && !state.tunReady && seg.dataset.with !== 'tun');
  }
  $('routeHow').textContent = off
    ? 'Windows is not sent through Relay right now: it only answers programs '
      + `pointed at 127.0.0.1:${state.port || 8877} by hand. Pick one to turn it on.`
    : seg.dataset.with === 'tun'
      ? 'A network adapter carries every program, including the ones that '
        + 'ignore the Windows proxy. If it will not come up, Relay uses the proxy.'
      : 'Relay sets the Windows proxy. Browsers and most programs follow it; '
        + 'a program that ignores it still goes out directly.';
  // Which programs a split tunnel can tell apart depends on this answer.
  splitPane.note();
  if (busyNow) return;
  said($('routeWithSaid'), !state.tunReady
    ? 'Tunnel needs sing-box.exe beside Relay, and this copy does not have it.'
    : (seg.dataset.with === 'tun' && !state.elevated
      ? 'Windows will ask for administrator approval each time this connects.'
      : ''));
}

/* It moves on the press, holds while the machine answers, and goes back if
   the answer is no. With a connection up the answer can take a while - it is
   a UAC prompt waiting for a person. */
for (const b of $('routeWith').querySelectorAll('.seg__opt')) {
  b.addEventListener('click', async () => {
    const seg = $('routeWith');
    const want = b.dataset.with;
    if (seg.dataset.busy === '1') return;
    // Either answer means Windows goes through Relay.
    if (!state.systemProxy) {
      seg.dataset.busy = '1';
      let on = null;
      try { on = await window.pywebview.api.setSystemProxy(true); } catch (err) { on = null; }
      seg.dataset.busy = '0';
      if (on && on.ok === false) {
        said($('routeWithSaid'), on.error || 'Windows would not take that.', 'bad');
        paintRouteWith();
        return;
      }
      state.systemProxy = true;
      $('sysProxy').setAttribute('aria-checked', 'true');
      paintRouteWith();
    }
    if (want === state.routeWith) return;
    const was = state.routeWith;
    state.routeWith = want;
    seg.dataset.busy = '1';
    paintRouteWith();
    if (want === 'tun' && state.mode === 'on') {
      said($('routeWithSaid'), 'Bringing up the network adapter…', 'work');
    }
    busy(null, true);
    let r = null;
    try { r = await window.pywebview.api.setRouteWith(want); } catch (err) { r = null; }
    busy(null, false);
    seg.dataset.busy = '0';
    if (!r || r.ok === false) {
      state.routeWith = (r && r.routeWith) || was;
      paintRouteWith();
      said($('routeWithSaid'), (r && r.error) || 'Windows would not take that.', 'bad');
      return;
    }
    state.routeWith = r.routeWith || want;
    paintRouteWith();
  });
}

/* A chip with a way to take it off. Built, not written as a string: these
   are whatever somebody typed, or names the backend sent. */
function removableChip(value, label) {
  const li = document.createElement('li');
  li.dataset.value = value;
  const c = document.createElement('span');
  c.className = 'chip chip--x';
  const name = document.createElement('span');
  name.className = 'chip__name';
  name.textContent = label || value;
  const x = document.createElement('button');
  x.type = 'button';
  x.className = 'chip__x';
  x.title = 'Remove';
  x.setAttribute('aria-label', `Remove ${label || value}`);
  x.append(icon('#i-x', 'ico'));
  c.append(name, x);
  li.append(c);
  return li;
}

/* A list that drops down under the row of buttons it belongs to, with a
   filter at the top. Shared by the running programs and the places. */
function dropList(pop, opener, find) {
  let open = false;
  function outside(e) {
    if (!pop.contains(e.target) && !opener.contains(e.target)) hide(false);
  }
  function show() {
    open = true;
    pop.hidden = false;
    opener.setAttribute('aria-expanded', 'true');
    find.focus({ preventScroll: true });
    pop.scrollIntoView({ block: 'nearest' });
    document.addEventListener('pointerdown', outside, true);
  }
  function hide(refocus) {
    if (!open) return;
    open = false;
    pop.hidden = true;
    opener.setAttribute('aria-expanded', 'false');
    document.removeEventListener('pointerdown', outside, true);
    if (refocus) opener.focus({ preventScroll: true });
  }
  pop.addEventListener('keydown', (e) => {
    const rows = [...pop.querySelectorAll('.runpop__opt')];
    const at = rows.indexOf(document.activeElement);
    if (e.key === 'Escape') {
      // Here and not in the sheet's handler: Escape puts the list away, not
      // the screen behind it.
      e.preventDefault();
      e.stopPropagation();
      hide(true);
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      (rows[Math.min(at + 1, rows.length - 1)] || find).focus();
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      (at > 0 ? rows[at - 1] : find).focus();
    }
  });
  pop.addEventListener('focusout', (e) => {
    const to = e.relatedTarget;
    if (open && to && !pop.contains(to) && to !== opener) hide(false);
  });
  return { show, hide, isOpen: () => open };
}

/* ------------------------------------------------------------ split tunnel */

/* The pane holds a draft. What the backend says is in force is state.split;
   the two only become one again on Apply - with a tunnel up, applying
   restarts the adapter, and that should happen once, not once per chip. A
   repaint from the backend replaces the draft only while it is untouched. */
const splitPane = (() => {
  const pane = $('prefSplit');
  const seg = $('splitMode');
  const apps = $('splitApps');
  const sites = $('splitSites');
  const input = $('splitSite');
  const siteSaid = $('splitSiteSaid');
  const apply = $('splitApply');
  const told = $('splitApplied');
  const runBtn = $('splitRunning');
  const find = $('splitRunFind');
  const runList = $('splitRunList');
  const runNone = $('splitRunNone');
  const pop = dropList($('splitRun'), runBtn, find);

  const MODES = ['off', 'bypass', 'only'];
  const SAID = {
    off: 'Everything goes through Relay. The list waits here until one of the other two is chosen.',
    bypass: 'Everything goes through Relay except what is listed, which goes straight out.',
    only: 'Only what is listed goes through Relay; everything else goes straight out.',
  };
  // The pill is what is in force, not what is on screen.
  const PILL = { off: 'off', bypass: 'except list', only: 'only list' };

  let draft = null;
  let answer = null;    // the last Apply's {text, kind}, until the next edit
  let applying = false;
  let running = [];
  let siteErr = '';     // 'local' | 'rejected'

  const tidy = (s) => ({
    mode: MODES.includes(s && s.mode) ? s.mode : 'off',
    iran: !!(s && s.iran),
    apps: Array.isArray(s && s.apps) ? s.apps.map(String) : [],
    domains: Array.isArray(s && s.domains) ? s.domains.map(String) : [],
    iranOff: Array.isArray(s && s.iranOff) ? s.iranOff.map(String) : [],
  });
  const copy = (s) => ({ ...s, apps: s.apps.slice(), domains: s.domains.slice(),
                         iranOff: s.iranOff.slice() });
  // Order-blind: taking a chip off and putting it back is not a change.
  const key = (list) => list.map((v) => v.toLowerCase()).sort().join('\n');
  const same = (a, b) => !!a && !!b && a.mode === b.mode && a.iran === b.iran
    && key(a.apps) === key(b.apps) && key(a.domains) === key(b.domains)
    && key(a.iranOff || []) === key(b.iranOff || []);
  const listOf = (kind) => (kind === 'program' ? apps : sites);
  const valuesOf = (kind) => (kind === 'program' ? draft.apps : draft.domains);
  const rowFor = (list, value) => [...list.children].find((li) => li.dataset.value === value);

  function take(info) {
    if (!info || !info.split) {
      if (!state.split) pane.hidden = true;
      return;
    }
    const was = state.split;
    state.split = tidy(info.split);
    if (info.splitLists) state.splitLists = info.splitLists;
    if (!draft || same(draft, was)) draft = copy(state.split);
    paint();
  }

  function paint() {
    if (!draft) { pane.hidden = true; return; }
    pane.hidden = false;
    const d = draft;
    seg.dataset.split = d.mode;
    pane.dataset.off = d.mode === 'off' ? '1' : '0';
    for (const b of seg.querySelectorAll('.seg__opt')) {
      b.setAttribute('aria-pressed', String(b.dataset.split === d.mode));
    }
    $('splitSaid').textContent = SAID[d.mode];
    $('splitIran').setAttribute('aria-checked', String(d.iran));
    paintLists();
    chips(apps, d.apps);
    chips(sites, d.domains);
    note();
    $('splitEmpty').hidden = !(d.mode === 'only' && !d.iran
                               && !d.apps.length && !d.domains.length);
    const mode = (state.split || {}).mode || 'off';
    $('splitPill').dataset.state = mode === 'off' ? '' : 'on';
    $('splitPill').textContent = PILL[mode];
    if (applying) return;
    const dirty = !same(d, state.split);
    apply.disabled = !dirty;
    if (answer) said(told, answer.text, answer.kind);
    else said(told, dirty ? 'Applying…' : '');
  }

  /* The counts are the backend's, read off the lists it ships. Zero of both
     is a copy without them, and saying so beats a switch that matches
     nothing while looking as though it matches all of Iran. */
  function paintLists() {
    const l = state.splitLists;
    const n = (x) => Number(x || 0).toLocaleString('en-US');
    $('splitIranSaid').textContent = !l
      ? 'Iranian domains and Iranian address ranges'
      : (l.domains || l.ranges)
        ? `${n(l.domains)} domains and ${n(l.ranges)} address ranges`
        : 'The lists are missing from this copy, so this has nothing to match';
    const out = draft && draft.iranOff.length;
    if (out) $('splitIranSaid').textContent += ` · ${out} taken out`;
  }

  /* Through the proxy setting the only traffic Relay ever sees is what a
     program chose to send it, so a program that ignores the setting is not
     "except" anything - it was never coming through in the first place. */
  function note() {
    $('splitAppsNote').textContent = state.routeWith === 'tun'
      ? 'Every program is affected.'
      : 'With the proxy setting only programs that use it are affected. '
        + 'Choose Tunnel above to cover every program.';
  }

  /* Matched up by value rather than rebuilt, so focus on a remove button
     survives a repaint that changes nothing. */
  function chips(list, values) {
    const have = new Map([...list.children].map((li) => [li.dataset.value, li]));
    const keep = new Set(values);
    for (const [v, li] of have) if (!keep.has(v)) li.remove();
    let at = list.firstElementChild;
    for (const v of values) {
      const li = have.get(v) || removableChip(v);
      if (li === at) at = at.nextElementSibling;
      else list.insertBefore(li, at);
    }
  }

  let soon = null;
  function edited() {
    answer = null;
    paint();
    if (pop.isOpen()) marks();
    // No Apply button: the change goes in a moment after the last edit, so
    // a run of edits restarts an adapter once rather than once per edit.
    clearTimeout(soon);
    soon = setTimeout(commit, 700);
  }

  function add(kind, values) {
    if (!draft) return;
    const into = valuesOf(kind);
    let fresh = 0;
    for (const v of values) {
      const hit = into.find((x) => x.toLowerCase() === v.toLowerCase());
      // Already in: the chip that is there lights up instead.
      if (hit) {
        const li = rowFor(listOf(kind), hit);
        if (li) lit(li.firstElementChild);
        continue;
      }
      into.push(v);
      fresh += 1;
    }
    if (fresh) edited();
  }

  function leave(li, kind) {
    if (!li) return;
    const value = li.dataset.value;
    const near = li.nextElementSibling || li.previousElementSibling;
    const held = li.contains(document.activeElement);
    const into = valuesOf(kind);
    const i = into.indexOf(value);
    if (i >= 0) into.splice(i, 1);
    edited();
    if (!held) return;
    const to = (near && near.isConnected && near.querySelector('.chip__x'))
      || (kind === 'program' ? $('splitPick') : input);
    to.focus({ preventScroll: true });
  }

  for (const [list, kind] of [[apps, 'program'], [sites, 'site']]) {
    list.addEventListener('click', (e) => {
      const x = e.target.closest('.chip__x');
      if (x) leave(x.closest('li'), kind);
    });
    list.addEventListener('keydown', (e) => {
      if (e.key !== 'Delete' && e.key !== 'Backspace') return;
      const x = e.target.closest('.chip__x');
      if (!x) return;
      e.preventDefault();
      leave(x.closest('li'), kind);
    });
  }

  for (const b of seg.querySelectorAll('.seg__opt')) {
    b.addEventListener('click', () => {
      if (!draft || draft.mode === b.dataset.split) return;
      draft.mode = b.dataset.split;
      edited();
    });
  }

  $('splitIran').addEventListener('click', () => {
    if (!draft) return;
    draft.iran = !draft.iran;
    edited();
  });

  /* A Windows dialog. The button holds until it has closed, so a second one
     cannot be asked for behind it. */
  $('splitPick').addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    pop.hide(false);
    busy(btn, true);
    let r = null;
    try { r = await window.pywebview.api.pickApps(); } catch (err) { r = null; }
    busy(btn, false);
    btn.focus({ preventScroll: true });
    if (!r || r.error) {
      answer = { text: (r && r.error) || 'The program picker would not open.', kind: 'bad' };
      paint();
      return;
    }
    add('program', (Array.isArray(r.apps) ? r.apps : []).map(String));
  });

  /* Commas and new lines separate entries, so a list pasted from somewhere
     else goes in as the several chips it is. The backend has the real say
     on Apply. */
  function addSites() {
    const parts = input.value.split(/[,;\n]+/).map((s) => s.trim()).filter(Boolean);
    if (!parts.length) {
      siteErr = 'local';
      said(siteSaid, 'Type a site, an address or a range first.', 'bad');
      input.focus({ preventScroll: true });
      return;
    }
    const spaced = parts.find((p) => /\s/.test(p));
    if (spaced) {
      siteErr = 'local';
      said(siteSaid, `“${spaced}” has a space in it.`, 'bad');
      return;
    }
    if (siteErr === 'local') { siteErr = ''; said(siteSaid, ''); }
    add('site', parts);
    input.value = '';
  }

  $('splitSiteAdd').addEventListener('click', addSites);
  // Enter adds; it does not apply. Applying can restart the adapter.
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); addSites(); }
  });
  input.addEventListener('input', () => {
    if (siteErr === 'local') { siteErr = ''; said(siteSaid, ''); }
  });

  /* ----------------------------------------------------- running now */

  function marks() {
    const mine = new Set(draft.apps.map((a) => a.toLowerCase()));
    for (const b of runList.querySelectorAll('.runpop__opt')) {
      b.setAttribute('aria-pressed', String(mine.has(b.dataset.app.toLowerCase())));
    }
  }

  function drawRunning() {
    const q = find.value.trim().toLowerCase();
    const shown = running.filter((a) => a.toLowerCase().includes(q));
    runList.replaceChildren(...shown.map((a) => {
      const li = document.createElement('li');
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'runpop__opt';
      b.dataset.app = a;
      const name = document.createElement('span');
      name.className = 'runpop__name';
      name.textContent = a;
      b.append(name, icon('#i-check', 'ico runpop__check'));
      li.append(b);
      return li;
    }));
    marks();
    runNone.hidden = shown.length > 0;
    runNone.textContent = running.length
      ? `Nothing running matches “${find.value.trim()}”.`
      : 'Windows named nothing running that could be listed.';
  }

  runBtn.addEventListener('click', async () => {
    if (pop.isOpen()) { pop.hide(true); return; }
    if (!draft || runBtn.dataset.busy === '1') return;
    busy(runBtn, true);
    let r = null;
    try { r = await window.pywebview.api.runningApps(); } catch (err) { r = null; }
    busy(runBtn, false);
    running = r && Array.isArray(r.apps) ? r.apps.map(String) : [];
    find.value = '';
    drawRunning();
    if (!r || r.error) {
      runNone.hidden = false;
      runNone.textContent = (r && r.error) || 'Windows would not say what is running.';
    }
    pop.show();
  });

  function toggleRunning(b) {
    const a = b.dataset.app;
    const hit = draft.apps.find((x) => x.toLowerCase() === a.toLowerCase());
    if (hit) {
      draft.apps.splice(draft.apps.indexOf(hit), 1);
      edited();
      return;
    }
    add('program', [a]);
  }

  find.addEventListener('input', drawRunning);
  runList.addEventListener('click', (e) => {
    const b = e.target.closest('.runpop__opt');
    if (b) toggleRunning(b);
  });
  find.addEventListener('keydown', (e) => {
    // Type, Enter: the first match goes in. Only ever in.
    if (e.key !== 'Enter') return;
    e.preventDefault();
    const first = runList.querySelector('.runpop__opt');
    if (first && first.getAttribute('aria-pressed') !== 'true') toggleRunning(first);
  });

  /* ------------------------------------------------------------ apply */

  /* What is in force afterwards is whatever the backend says, not what was
     sent. With a tunnel up the answer waits on the adapter coming back -
     possibly behind a UAC prompt, so possibly behind a person. */
  async function commit() {
    if (applying || !draft || same(draft, state.split)) return;
    pop.hide(false);
    const want = copy(draft);
    const before = state.split;
    const tunUp = state.mode === 'on' && state.systemProxy && state.routeWith === 'tun'
      && !(want.mode === 'off' && (!before || before.mode === 'off'));
    applying = true;
    answer = null;
    busy(apply, true);
    said(told, tunUp
      ? `Restarting the network adapter with the new list…${
        state.elevated ? '' : ' Windows may ask for approval.'}`
      : 'Applying…', 'work');
    let r = null;
    try { r = await window.pywebview.api.setSplit(want); } catch (err) { r = null; }
    applying = false;
    busy(apply, false);
    // Edited while it was out: that edit is newer than the answer.
    const moved = !same(draft, want);
    if (!r || r.ok === false) {
      if (r && r.split) state.split = tidy(r.split);
      answer = { text: (r && r.error) || 'That could not be applied.', kind: 'bad' };
    } else {
      state.split = tidy(r.split || want);
      if (!moved) draft = copy(state.split);
      const rejected = Array.isArray(r.rejected) ? r.rejected.map(String) : [];
      siteErr = rejected.length ? 'rejected' : '';
      said(siteSaid, rejected.length
        ? `Left out — not a site, address or range: ${rejected.join(', ')}`
        : '', 'bad');
      const now = r.applied === 'now';
      let text;
      if (state.split.mode !== 'off') {
        text = !now ? 'Saved. It takes effect the next time Relay connects.'
          : tunUp ? 'In force — the adapter is back up with the new list.'
            : 'In force on the connection that is up now.';
      } else if (before && before.mode !== 'off') {
        text = now ? 'Off. Everything goes through Relay again.'
          : 'Saved. It is off from the next time Relay connects.';
      } else {
        text = 'Saved. The list is kept for when it is turned on.';
      }
      answer = { kind: 'good', text };
    }
    paint();
  }

  apply.addEventListener('click', commit);

  function flipIran(v) {
    if (!draft) return;
    const at = draft.iranOff.indexOf(v);
    if (at < 0) draft.iranOff.push(v);
    else draft.iranOff.splice(at, 1);
    edited();
  }

  return { take, paint, note, hide: () => pop.hide(false),
           iranOff: () => (draft ? draft.iranOff : []), flipIran };
})();

/* ------------------------------------------------------- share on Wi-Fi */

/* Off, the proxy listens on this machine only. On, it listens on the LAN
   too, which needs a Windows Firewall rule - the backend asks for it with a
   UAC prompt, so the page says so before the click. */
/* Export for phones. The list is every server on offer, quickest first;
   up to twelve can be ticked, and the rest stop taking ticks at twelve. */
/* Multi connection: more exits, each on a port of its own, with Windows
   pointed at none of them. The list of ports on top - each a server, a port
   you can change while it is stopped, a switch, and what it is moving - and
   the servers to add from underneath, the same rows as the export screen. */
const multiPane = (() => {
  const api = () => window.pywebview.api;
  const NAMES = { surfshark: 'Surfshark', windscribe: 'Windscribe', nordvpn: 'NordVPN',
    firefox: 'Firefox VPN' };
  const MARKS = { surfshark: '#i-ss', windscribe: '#i-ws', nordvpn: '#i-nv', firefox: '#i-ff' };
  let rows = [];                 // the servers, from multiList
  let byFile = new Map();
  let slots = [];                // from the backend, as they stand
  let max = 12;
  let provider = 'all';
  let open = false;
  let timer = null;
  let relay = null;              // multiList's word on the relay: hasKey, host, on
  const busy = new Set();        // ports with a start or stop in flight
  const editing = new Set();     // ports whose field has focus: not repainted

  const countryName = (cc) => {
    const c = state.countries.find((x) => x.code === cc);
    return c ? c.name : nameOf(cc);
  };
  const shortHost = (h) => String(h || '').split('.')[0];
  const whoOf = (r) => (r && MARKS[r.provider] ? r.provider : 'surfshark');

  function mark(who, cls = 'xp__logo') {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', `${cls} xp__logo--${who}`);
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', MARKS[who]);
    svg.append(use);
    return svg;
  }

  function icon(id) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'ico');
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', `#${id}`);
    svg.append(use);
    return svg;
  }

  function take(r) {
    if (r && Array.isArray(r.slots)) slots = r.slots;
    paintTag();
  }

  function paintTag() {
    const on = slots.filter((s) => s.state === 'on').length;
    $('mcTag').hidden = !on;
    $('mcTag').textContent = on ? `${on} on` : '';
  }

  /* ---------------------------------------------------------- the ports */

  function slotRow(s) {
    const r = byFile.get(s.file);
    const who = whoOf(r);
    const el = document.createElement('div');
    el.className = 'mc__row';
    el.setAttribute('role', 'listitem');
    el.dataset.state = s.state;
    el.dataset.port = s.port;

    const flag = document.createElement('i');
    flag.className = 'xp__flag';
    if (r) flag.style.backgroundImage = flagUrl(r.country);

    const copy = document.createElement('span');
    copy.className = 'xp__copy';
    const b = document.createElement('b');
    b.textContent = r ? (r.cityName ? `${countryName(r.country)} · ${r.cityName}` : countryName(r.country))
      : 'No longer in the list';
    const small = document.createElement('small');
    small.className = 'mono';
    small.textContent = r ? `${shortHost(r.host)}  ${r.ip}` : s.file;
    const name = document.createElement('span');
    name.className = 'mc__name';
    name.title = NAMES[who];
    name.append(b, mark(who));
    // The exit's line: where it is, and whether the way there is the relay.
    const sub = document.createElement('span');
    sub.className = 'mc__sub';
    sub.append(small);
    copy.append(name, sub);

    const sw = document.createElement('button');
    sw.type = 'button';
    sw.className = 'toggle';
    sw.setAttribute('role', 'switch');
    sw.setAttribute('aria-label', `Port ${s.port}`);
    sw.setAttribute('aria-checked', String(s.state === 'on' || s.state === 'starting'));
    sw.disabled = busy.has(s.port) || s.state === 'starting' || !s.known;
    sw.append(document.createElement('span'));
    sw.addEventListener('click', () => flip(s.port, s.state === 'on' || s.state === 'starting'));

    const line = document.createElement('div');
    line.className = 'mc__line';
    const dot = document.createElement('i');
    dot.className = 'mc__dot';
    const addr = document.createElement('span');
    addr.className = 'mc__addr mono';
    addr.textContent = '127.0.0.1:';
    const port = document.createElement('input');
    port.className = 'mc__port mono';
    port.type = 'text';
    port.inputMode = 'numeric';
    port.maxLength = 5;
    port.spellcheck = false;
    port.value = String(s.port);
    port.setAttribute('aria-label', 'Port');
    const locked = s.state === 'on' || s.state === 'starting';
    port.readOnly = locked;
    port.title = locked ? 'Stop it to change the port' : 'Change the port';
    port.addEventListener('focus', () => editing.add(s.port));
    port.addEventListener('blur', () => editing.delete(s.port));
    port.addEventListener('change', () => { editing.delete(s.port); setPort(s.port, port); });
    port.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') port.blur();
      if (e.key === 'Escape') { port.value = String(s.port); port.blur(); }
    });
    const cp = document.createElement('button');
    cp.type = 'button';
    cp.className = 'mc__icon';
    cp.title = 'Copy the address';
    cp.setAttribute('aria-label', `Copy 127.0.0.1:${s.port}`);
    cp.append(icon('i-copy'));
    cp.addEventListener('click', () => copyText(cp, `127.0.0.1:${s.port}`));

    const meta = document.createElement('span');
    meta.className = 'mc__meta mono';
    if (s.state === 'on' && s.traffic) {
      meta.textContent = `↓${rateWords(s.traffic.downRate)} ↑${rateWords(s.traffic.upRate)}`;
    } else if (s.state === 'starting') {
      meta.textContent = 'starting…';
    } else if (s.state === 'failed') {
      meta.textContent = 'did not start';
    } else {
      meta.textContent = '';
    }

    const rm = document.createElement('button');
    rm.type = 'button';
    rm.className = 'mc__icon mc__rm';
    rm.title = 'Remove';
    rm.setAttribute('aria-label', `Remove port ${s.port}`);
    rm.append(icon('i-x'));
    rm.disabled = busy.has(s.port);
    rm.addEventListener('click', () => remove(s.port));

    if ((relay && relay.hasKey) || s.relay) {
      const via = document.createElement('button');
      via.type = 'button';
      via.className = 'mc__via';
      via.textContent = 'relay';
      via.setAttribute('aria-pressed', String(!!s.relay));
      via.setAttribute('aria-label', `Port ${s.port} through your relay`);
      via.disabled = locked || busy.has(s.port) || !(relay && relay.hasKey);
      const where = relay && relay.host ? ` (${relay.host})` : '';
      via.title = locked ? 'Stop it to change the route'
        : s.relay ? `Goes through your relay${where}. Click to go straight to the exit.`
          : `Goes straight to the exit. Click to go through your relay${where}.`;
      via.addEventListener('click', () => setVia(s.port, !s.relay));
      sub.append(via);
    }
    line.append(dot, addr, port, cp, meta, rm);
    el.append(flag, copy, sw, line);
    if (s.state === 'failed' && s.error) {
      const why = document.createElement('p');
      why.className = 'mc__why';
      why.textContent = s.error;
      el.append(why);
    }
    return el;
  }

  function paintSlots() {
    // A field being typed into is left alone: repainting it every second
    // and a half would take the number out from under the cursor.
    if (editing.size) return paintMeters();
    const list = $('mcSlots');
    list.textContent = '';
    for (const s of slots) list.append(slotRow(s));
    $('mcNone').hidden = slots.length > 0;
    $('mcActs').hidden = !slots.length;
    const on = slots.filter((s) => s.state === 'on').length;
    $('mcSum').textContent = `${on} of ${slots.length} on`;
    $('mcStartAll').disabled = slots.every((s) => s.state === 'on' || s.state === 'starting' || !s.known);
    $('mcStopAll').disabled = !slots.some((s) => s.state === 'on');
    $('mcCount').textContent = `${slots.length} / ${max}`;
    $('mcCount').dataset.full = String(slots.length >= max);
    $('mcViaWhy').hidden = !(relay && relay.hasKey);
    paintTag();
  }

  function paintMeters() {
    for (const s of slots) {
      const el = document.querySelector(`#mcSlots .mc__row[data-port="${s.port}"] .mc__meta`);
      if (el && s.state === 'on' && s.traffic) {
        el.textContent = `↓${rateWords(s.traffic.downRate)} ↑${rateWords(s.traffic.upRate)}`;
      }
    }
  }

  /* ------------------------------------------------------ the servers */

  function build() {
    const list = $('mcList');
    list.textContent = '';
    const frag = document.createDocumentFragment();
    for (const r of rows) {
      const who = whoOf(r);
      const row = document.createElement('div');
      row.className = 'xp__row mc__pick';
      row.setAttribute('role', 'listitem');
      if (r.ok === false) row.dataset.dead = 'true';
      const add = document.createElement('button');
      add.type = 'button';
      add.className = 'mc__add';
      add.setAttribute('aria-label', `Add ${r.host}`);
      add.append(icon('i-plus'));
      add.addEventListener('click', () => addServer(r.file));
      const flag = document.createElement('i');
      flag.className = 'xp__flag';
      flag.style.backgroundImage = flagUrl(r.country);
      const copy = document.createElement('span');
      copy.className = 'xp__copy';
      const b = document.createElement('b');
      b.textContent = r.cityName ? `${countryName(r.country)} · ${r.cityName}` : countryName(r.country);
      const small = document.createElement('small');
      small.className = 'mono';
      small.textContent = `${shortHost(r.host)}  ${r.ip}`;
      copy.append(b, small);
      const meta = document.createElement('span');
      meta.className = 'xp__meta';
      const t = document.createElement('span');
      t.className = 'mono';
      t.textContent = r.ok && r.ms != null ? `${Math.round(r.ms)} ms` : r.ok === false ? 'no answer' : '';
      const by = document.createElement('span');
      by.className = 'xp__by';
      by.title = NAMES[who];
      by.append(mark(who));
      meta.append(t, by);
      row.append(add, flag, copy, meta);
      r.el = row; r.add = add; r.who = who;
      r.hay = `${countryName(r.country)} ${r.country} ${r.cityName || ''} ${r.host} ${r.ip} ${NAMES[who]}`.toLowerCase();
      frag.append(row);
    }
    list.append(frag);
  }

  function paintPick() {
    const q = $('mcSearch').value.trim().toLowerCase();
    const inList = new Set(slots.map((s) => s.file));
    const full = slots.length >= max;
    const per = { surfshark: 0, windscribe: 0, nordvpn: 0, firefox: 0 };
    let shown = 0;
    for (const r of rows) {
      if (!r.el) continue;
      per[r.who] += 1;
      const visible = (provider === 'all' || r.who === provider) && (!q || r.hay.includes(q));
      r.el.hidden = !visible;
      if (visible) shown += 1;
      const added = inList.has(r.file);
      r.el.dataset.on = String(added);
      r.add.disabled = full && !added;
      r.add.title = added ? 'Already in the list - add it again on another port'
        : full ? `At most ${max}` : 'Add on the next free port';
    }
    for (const b of document.querySelectorAll('#mcWho [data-who]')) {
      b.setAttribute('aria-pressed', String(b.dataset.who === provider));
      const n = b.querySelector('.xp__n');
      if (n) n.textContent = b.dataset.who === 'all' ? per.surfshark + per.windscribe + per.nordvpn + per.firefox : per[b.dataset.who];
    }
    $('mcEmpty').hidden = shown > 0;
  }

  function paint() { paintSlots(); paintPick(); }

  /* ------------------------------------------------------- the actions */

  async function addServer(file) {
    // Through the relay when the relay is what the card is using: whoever
    // turned it on did so because the exits are slow to reach without it.
    const viaRelay = !!(relay && relay.hasKey && relay.on);
    const r = await api().multiAdd(file, null, viaRelay);
    if (!r || !r.ok) { said($('mcSaid'), (r && r.error) || 'Could not add it.', 'bad'); return; }
    said($('mcSaid'), `Added on port ${r.slot.port}${r.slot.relay ? ', through your relay' : ''}. Turn it on when you need it.`, 'good');
    take(r); paint();
  }

  async function setVia(port, on) {
    busy.add(port);
    paint();
    let r;
    try { r = await api().multiRelay(port, on); } catch (e) { r = { ok: false, error: String(e) }; }
    busy.delete(port);
    take(r);
    if (r && r.ok) said($('mcSaid'), on ? `${port} goes through your relay.` : `${port} goes straight to its exit.`, 'good');
    else said($('mcSaid'), (r && r.error) || 'Could not change it.', 'bad');
    paint();
  }

  async function setPort(old, input) {
    const want = input.value.trim();
    if (want === String(old)) return;
    const r = await api().multiPort(old, want);
    if (!r || !r.ok) {
      said($('mcSaid'), (r && r.error) || 'Could not change the port.', 'bad');
      input.value = String(old);
      return;
    }
    said($('mcSaid'), `Now on ${r.port}.`, 'good');
    take(r); paint();
  }

  async function flip(port, isOn) {
    busy.add(port);
    if (!isOn) {
      slots = slots.map((s) => (s.port === port ? { ...s, state: 'starting' } : s));
      said($('mcSaid'), `Starting ${port}…`, 'work');
    }
    paint();
    let r;
    try { r = isOn ? await api().multiStop(port) : await api().multiStart(port); } catch (e) { r = { ok: false, error: String(e) }; }
    busy.delete(port);
    take(r);
    if (r && r.ok) said($('mcSaid'), isOn ? `Stopped ${port}.` : `127.0.0.1:${port} is on.`, 'good');
    else said($('mcSaid'), (r && r.error) || 'It did not start.', 'bad');
    paint();
  }

  async function remove(port) {
    busy.add(port);
    const r = await api().multiRemove(port);
    busy.delete(port);
    take(r);
    said($('mcSaid'), r && r.ok ? `Removed ${port}.` : (r && r.error) || '', r && r.ok ? '' : 'bad');
    paint();
  }

  async function startAll() {
    $('mcStartAll').disabled = true;
    // One at a time: each signs in to the account, and a burst of sign-ins
    // is exactly what a provider reads as abuse.
    for (const s of slots.slice()) {
      if (s.state === 'on' || s.state === 'starting' || !s.known) continue;
      // eslint-disable-next-line no-await-in-loop
      await flip(s.port, false);
    }
  }

  async function stopAll() {
    const r = await api().multiStopAll();
    take(r);
    said($('mcSaid'), 'All stopped.', '');
    paint();
  }

  async function poll() {
    if (!open) return;
    let r;
    try { r = await api().multiStatus(); } catch (e) { r = null; }
    if (r && r.ok && open) {
      // A row mid-start or mid-stop keeps what the click made it.
      const mine = new Map(slots.filter((s) => busy.has(s.port)).map((s) => [s.port, s]));
      slots = r.slots.map((s) => mine.get(s.port) || s);
      paintSlots();
    }
    timer = setTimeout(poll, 1500);
  }

  async function load() {
    let r;
    try { r = await api().multiList(); } catch (e) { r = null; }
    if (!r || !r.ok) { said($('mcSaid'), 'Could not read the server list.', 'bad'); return; }
    max = r.max || 12;
    relay = r.relay || null;
    const rank = (x) => (x.ok ? 0 : x.ok === false ? 2 : 1);
    rows = r.rows.slice().sort((a, b) => rank(a) - rank(b)
      || (a.ms ?? 1e9) - (b.ms ?? 1e9)
      || countryName(a.country).localeCompare(countryName(b.country)));
    byFile = new Map(rows.map((x) => [x.file, x]));
    take(r);
    build();
    paint();
  }

  $('mcSearch').addEventListener('input', paintPick);
  for (const b of document.querySelectorAll('#mcWho [data-who]')) {
    b.addEventListener('click', () => { provider = b.dataset.who; paintPick(); });
  }
  $('mcStartAll').addEventListener('click', startAll);
  $('mcStopAll').addEventListener('click', stopAll);

  // The menu says how many are on, from the start.
  setTimeout(async () => {
    try { take(await api().multiStatus()); } catch (e) { /* not ready yet */ }
  }, 1500);

  return {
    screen(slug) {
      const was = open;
      open = slug === 'multi';
      if (open && !was) { said($('mcSaid'), ''); load().then(() => { clearTimeout(timer); timer = setTimeout(poll, 1500); }); }
      if (!open) { clearTimeout(timer); timer = null; }
    },
  };
})();

const exportPane = (() => {
  const api = () => window.pywebview.api;
  let rows = [];                  // each with .el and .box once built
  let max = 12;
  const chosen = new Set();       // by file name, kept across searches
  let onlyChosen = false;
  let provider = 'all';
  let loaded = false;
  let relay = null;               // exportList's word on the relay
  let via = 'straight';           // or 'relay'
  let viaChosen = false;          // once picked, a reload does not undo it
  const NAMES = { surfshark: 'Surfshark', windscribe: 'Windscribe', nordvpn: 'NordVPN',
    firefox: 'Firefox VPN' };
  const MARKS = { surfshark: '#i-ss', windscribe: '#i-ws', nordvpn: '#i-nv', firefox: '#i-ff' };

  const countryName = (cc) => {
    const c = state.countries.find((x) => x.code === cc);
    return c ? c.name : nameOf(cc);
  };
  const shortHost = (h) => String(h || '').split('.')[0];
  const timeOf = (r) => (r.ok && r.ms != null ? `${Math.round(r.ms)} ms`
    : r.ok === false ? 'no answer' : '');

  function defaultName() {
    const codes = [...new Set(rows.filter((r) => chosen.has(r.file)).map((r) => r.country))];
    const d = new Date();
    const day = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    return `relay-${codes.slice(0, 4).join('-') || 'phone'}-${day}`;
  }

  function mark(who) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', `xp__logo xp__logo--${who}`);
    svg.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', MARKS[who] || MARKS.surfshark);
    svg.append(use);
    return svg;
  }

  /* Built once per load. Ticking and searching only change what is shown
     and what can be ticked - fifteen hundred rows rebuilt on every tick
     made the box lag behind the click. */
  function build() {
    const list = $('xpList');
    list.textContent = '';
    const frag = document.createDocumentFragment();
    for (const r of rows) {
      const who = MARKS[r.provider] ? r.provider : 'surfshark';
      const row = document.createElement('label');
      row.className = 'xp__row';
      if (r.ok === false) row.dataset.dead = 'true';
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.addEventListener('change', () => {
        if (box.checked) { if (chosen.size < max) chosen.add(r.file); } else chosen.delete(r.file);
        if ($('xpName').dataset.auto !== 'false') $('xpName').value = defaultName();
        if (onlyChosen && !chosen.size) onlyChosen = false;
        paint();
      });
      const flag = document.createElement('i');
      flag.className = 'xp__flag';
      flag.style.backgroundImage = flagUrl(r.country);
      const copy = document.createElement('span');
      copy.className = 'xp__copy';
      const b = document.createElement('b');
      b.textContent = r.cityName ? `${countryName(r.country)} · ${r.cityName}` : countryName(r.country);
      const small = document.createElement('small');
      small.className = 'mono';
      small.textContent = `${shortHost(r.host)}  ${r.ip}`;
      copy.append(b, small);
      const meta = document.createElement('span');
      meta.className = 'xp__meta';
      const t = document.createElement('span');
      t.className = 'mono';
      t.textContent = timeOf(r);
      const logo = mark(who);
      const by = document.createElement('span');
      by.className = 'xp__by';
      by.title = NAMES[who];
      by.append(logo);
      meta.append(t, by);
      row.append(box, flag, copy, meta);
      r.el = row; r.box = box; r.who = who;
      r.hay = `${countryName(r.country)} ${r.country} ${r.cityName || ''} ${r.host} ${r.ip} ${NAMES[who]}`.toLowerCase();
      frag.append(row);
    }
    list.append(frag);
  }

  function paint() {
    const q = $('xpSearch').value.trim().toLowerCase();
    const full = chosen.size >= max;
    let shown = 0;
    const per = { surfshark: 0, windscribe: 0, nordvpn: 0, firefox: 0 };
    for (const r of rows) {
      if (!r.el) continue;
      per[r.who] += 1;
      const on = chosen.has(r.file);
      const visible = (!onlyChosen || on) && (provider === 'all' || r.who === provider)
        && (!q || r.hay.includes(q));
      r.el.hidden = !visible;
      if (visible) shown += 1;
      r.el.dataset.on = String(on);
      r.box.checked = on;
      r.box.disabled = !on && full;
    }
    for (const b of document.querySelectorAll('#xpWho [data-who]')) {
      b.setAttribute('aria-pressed', String(b.dataset.who === provider));
      const n = b.querySelector('.xp__n');
      if (n) n.textContent = b.dataset.who === 'all' ? per.surfshark + per.windscribe + per.nordvpn + per.firefox : per[b.dataset.who];
    }
    $('xpEmpty').hidden = shown > 0 || !loaded;
    $('xpCount').textContent = `${chosen.size} / ${max}`;
    $('xpCount').dataset.full = String(full);
    $('xpOnly').hidden = !chosen.size;
    $('xpOnly').setAttribute('aria-pressed', String(onlyChosen));
    $('xpGo').disabled = !chosen.size;
    $('xpGo').textContent = chosen.size ? `Export ${chosen.size}` : 'Export';
  }

  async function load() {
    let r;
    try { r = await api().exportList(); } catch (e) { r = null; }
    if (!r || !r.ok) {
      said($('xpSaid'), 'Could not read the server list.', 'bad');
      return;
    }
    max = r.max || 12;
    relay = r.relay || null;
    if (!(relay && relay.ss)) via = 'straight';
    else if (!viaChosen) via = relay.on ? 'relay' : 'straight';
    paintVia();
    // Answering first, quickest first; then untested; then the ones that
    // did not answer - the same order the picker uses.
    const rank = (x) => (x.ok ? 0 : x.ok === false ? 2 : 1);
    rows = r.rows.slice().sort((a, b) => rank(a) - rank(b)
      || (a.ms ?? 1e9) - (b.ms ?? 1e9)
      || countryName(a.country).localeCompare(countryName(b.country)));
    const there = new Set(rows.map((x) => x.file));
    for (const f of [...chosen]) if (!there.has(f)) chosen.delete(f);
    build();
    loaded = true;
    if (!$('xpName').value) $('xpName').value = defaultName();
    paint();
  }

  function paintVia() {
    const has = !!(relay && relay.hasKey);
    $('xpVia').hidden = !has;
    // Through the relay the file holds no provider login - the server does,
    // and the file holds the password of the server's export ports.
    const warn = document.querySelector('#xpCard .xp__warn');
    if (warn) {
      warn.textContent = has && via === 'relay'
        ? 'Each server becomes a port on your relay that leaves by that exit, '
          + 'and the file holds their password. Anyone you give it to can use '
          + 'your relay and the accounts behind it, so share it only with '
          + 'people you trust.'
        : "The file holds your account's login. Anyone you give it to can use "
          + 'the account, so share it only with people you trust.';
    }
    if (!has) return;
    const seg = $('xpViaSeg');
    seg.dataset.via = via;
    for (const b of seg.querySelectorAll('.seg__opt')) {
      b.setAttribute('aria-pressed', String(b.dataset.via === via));
      if (b.dataset.via === 'relay') b.disabled = !relay.ss;
    }
    $('xpViaNote').hidden = !!relay.ss;
    const p = $('xpPath');
    p.textContent = '';
    const hop = (t) => { const x = document.createElement('span'); x.textContent = t; return x; };
    const wire = () => document.createElement('i');
    p.append(hop('phone'), wire());
    if (via === 'relay') {
      const b = document.createElement('b');
      b.textContent = relay.host;
      p.append(b, wire());
    }
    p.append(hop('exit'));
    p.setAttribute('aria-label', via === 'relay' ? `Phone, then your relay ${relay.host}, then the exit` : 'Phone straight to the exit');
  }

  async function go() {
    const name = $('xpName').value.trim();
    $('xpGo').disabled = true;
    $('xpShow').hidden = true;
    said($('xpSaid'), 'Choose where to save it…', 'work');
    let r;
    try { r = await api().exportConfigs([...chosen], name, via === 'relay' ? 'relay' : null); } catch (e) { r = { ok: false, error: String(e) }; }
    $('xpGo').disabled = !chosen.size;
    if (r && r.ok) {
      said($('xpSaid'), `Saved ${r.count} server${r.count === 1 ? '' : 's'}${r.relay ? ', through your relay,' : ''} to ${r.path}`
        // Set on the server and working, but only until it restarts.
        + (r.relay && r.persisted === false
          ? '. Your relay could not save them, so they last until it restarts.' : ''), 'good');
      $('xpShow').hidden = false;
    } else if (r && r.cancelled) {
      said($('xpSaid'), '');
    } else {
      said($('xpSaid'), (r && r.error) || 'Nothing was written.', 'bad');
      if (r && r.field === 'name') $('xpName').focus();
    }
  }

  $('xpSearch').addEventListener('input', paint);
  $('xpOnly').addEventListener('click', () => { onlyChosen = !onlyChosen; paint(); });
  for (const b of document.querySelectorAll('#xpWho [data-who]')) {
    b.addEventListener('click', () => { provider = b.dataset.who; paint(); });
  }
  $('xpName').addEventListener('input', () => { $('xpName').dataset.auto = 'false'; });
  $('xpClear').addEventListener('click', () => {
    chosen.clear(); onlyChosen = false;
    $('xpName').dataset.auto = 'true';
    $('xpName').value = defaultName();
    said($('xpSaid'), ''); $('xpShow').hidden = true;
    paint();
  });
  $('xpGo').addEventListener('click', go);
  for (const b of $('xpViaSeg').querySelectorAll('.seg__opt')) {
    b.addEventListener('click', () => {
      if (b.disabled || b.dataset.via === via) return;
      via = b.dataset.via; viaChosen = true;
      paintVia();
    });
  }
  $('xpShow').addEventListener('click', async () => {
    const r = await api().showExport();
    if (r && !r.ok) said($('xpSaid'), r.error, 'bad');
  });

  return {
    screen(slug) { if (slug === 'export') load(); },
  };
})();

const lanPane = (() => {
  const api = () => window.pywebview.api;
  let on = false;
  let pressing = false;
  let asking = false;
  let applied = null;      // 'now' | 'next' from the last switch press
  let snap = null;         // the last lanShareState answer
  let timer = null;
  let note = null;         // {text, kind} from the last press, until the next
  let notice = '';         // why sharing was turned off at start, until it is on
  let pwSet = false;       // whether a password is kept (never the password)
  let pwShown = '';        // the password, while Show is pressed
  let pwAsking = false;    // the password form is open

  const supported = () => typeof api().setLanShare === 'function'
    && typeof api().lanShareState === 'function';
  const visible = () => state.screen === 'proxy' && $('prefs').open;

  function paint() {
    const sw = $('lanSwitch');
    sw.setAttribute('aria-checked', String(on));
    sw.dataset.busy = pressing ? '1' : '0';
    sw.disabled = pressing;
    $('lanBody').hidden = !on || pwAsking;
    $('lanUac').hidden = on;
    $('lanPwAsk').hidden = !pwAsking;
    said($('lanSaid'), note ? note.text : (!on && notice ? notice : ''),
         note ? note.kind : (notice ? 'bad' : ''));
    if (!on) return;
    $('lanPw').textContent = pwShown || '\u2022'.repeat(8);
    $('lanPwShow').textContent = pwShown ? 'Hide' : 'Show';

    const s = snap || {};
    const addrs = s.addrs || [];
    const main = addrs[0];
    $('lanAddr').textContent = main || (snap ? 'no address found' : 'looking…');
    $('lanPort').textContent = String(s.port || state.port);
    $('lanCopyAddr').hidden = !main;

    // Every other way in, small. adapters carry the network's name when
    // Windows has one.
    const names = new Map((s.adapters || []).map((a) => [a.ip, a]));
    const more = addrs.slice(1).map((ip) => {
      const a = names.get(ip);
      const tag = a ? [a.name, a.network].filter(Boolean).join(', ') : '';
      return tag ? `${ip} (${tag})` : ip;
    });
    $('lanOthers').textContent = more.length ? `Also reachable at ${more.join(' · ')}` : '';
    $('lanOthers').hidden = !more.length;

    const n = s.clients | 0;
    $('lanClients').textContent = snap
      ? (n ? `${n} device${n === 1 ? '' : 's'} used it in the last five minutes.`
        : 'No other device has used it yet.')
      : '';

    const fw = s.firewall;
    const fwSaid = !snap ? ''
      : fw === 'ok' ? 'Windows lets other devices in.'
        : fw === 'missing' ? 'Windows is blocking other devices: the firewall rule for this port is missing.'
          : fw === 'public-network' ? 'Windows treats this Wi-Fi as Public and blocks other devices. Set it to Private in Windows settings.'
            : 'Could not check the Windows firewall.';
    said($('lanFw'), fwSaid,
         fw === 'missing' || fw === 'public-network' ? 'bad' : (fw === 'ok' ? 'good' : ''));
    $('lanFix').hidden = !(snap && fw === 'missing');

    // On but not listening: the setting is saved and the proxy has not been
    // restarted with it.
    $('lanLater').hidden = !(applied === 'next' || (snap && s.listening === false));
  }

  async function poll() {
    if (asking || !on || !supported()) return;
    asking = true;
    try {
      const r = await api().lanShareState();
      if (r) snap = r;
      if (r && typeof r.on === 'boolean' && r.on !== on && !pressing) on = r.on;
    } catch (err) { /* keep the last answer */ }
    asking = false;
    paint();
  }

  function stop() { clearInterval(timer); timer = null; }

  function schedule() {
    if (timer) return;
    timer = setInterval(() => {
      if (!on || !visible()) { stop(); return; }
      poll();
    }, 10000);
  }

  /* A password a phone can be typed: 14 characters from letters and digits
     that cannot be mistaken for each other (no 0/O, 1/l/I). */
  function suggest() {
    const abc = 'abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789';
    const n = new Uint32Array(14);
    crypto.getRandomValues(n);
    return Array.from(n, (x) => abc[x % abc.length]).join('');
  }
  const pwValid = (t) => t.length >= 8 && t.length <= 128 && /^[\x20-\x7e]+$/.test(t);

  function askPassword() {
    pwAsking = true;
    note = null;
    $('lanPwIn').value = '';
    $('lanPwRule').classList.remove('is-bad');
    paint();
    $('lanPwIn').focus();
  }

  async function set(want, password) {
    if (pressing) return;
    if (want && password === undefined && !pwSet) { askPassword(); return; }
    pressing = true;
    note = { text: want ? 'Waiting for Windows to ask permission…' : 'Turning off…', kind: 'work' };
    paint();
    let r;
    try {
      r = password === undefined ? await api().setLanShare(want)
        : await api().setLanShare(want, password);
    } catch (err) { r = { ok: false, error: String(err) }; }
    pressing = false;
    if (r && r.needPassword) {
      pwSet = false;
      askPassword();
      note = { text: r.error, kind: 'bad' };
      paint();
      return;
    }
    if (r && r.ok) {
      if (password !== undefined) { pwSet = true; pwShown = ''; }
      pwAsking = false;
      notice = '';
      on = !!r.lanShare;
      applied = r.applied || null;
      note = r.warning ? { text: r.warning, kind: 'bad' }
        : (r.firewallLeft
          ? { text: 'Off. The firewall rule was left behind; with nothing listening it lets nothing in.', kind: '' }
          : null);
    } else {
      if (r && typeof r.lanShare === 'boolean') on = r.lanShare;
      note = { text: (r && r.error) || 'Could not change it.', kind: 'bad' };
    }
    if (on) { snap = null; schedule(); }
    paint();
    if (on) poll();
  }

  async function fix() {
    $('lanFix').disabled = true;
    note = { text: 'Waiting for Windows to ask permission…', kind: 'work' };
    paint();
    let r;
    try { r = await api().fixLanShareFirewall(); } catch (err) { r = { ok: false, error: String(err) }; }
    $('lanFix').disabled = false;
    note = r && r.ok ? null : { text: (r && r.error) || 'Could not add the rule.', kind: 'bad' };
    if (r && r.firewall && snap) snap.firewall = r.firewall;
    paint();
    poll();
  }

  $('lanSwitch').addEventListener('click', () => {
    if (pwAsking) { pwAsking = false; paint(); return; }
    set(!on);
  });
  $('lanPwMake').addEventListener('click', () => {
    $('lanPwIn').value = suggest();
    $('lanPwRule').classList.remove('is-bad');
  });
  $('lanPwCancel').addEventListener('click', () => { pwAsking = false; note = null; paint(); });
  $('lanPwAsk').addEventListener('submit', (e) => {
    e.preventDefault();
    const pw = $('lanPwIn').value;
    if (!pwValid(pw)) {
      $('lanPwRule').classList.add('is-bad');
      $('lanPwRule').textContent = pw.length < 8
        ? 'At least 8 characters.'
        : 'Only English letters, digits, spaces and punctuation: a phone has to be able to type it.';
      return;
    }
    $('lanPwRule').textContent = 'English letters, digits, spaces and punctuation.';
    set(true, pw);
  });
  $('lanPwChange').addEventListener('click', askPassword);
  async function fetchPw() {
    let r;
    try { r = await api().lanSharePassword(); } catch (err) { r = null; }
    return r && r.ok ? r.password : '';
  }
  $('lanPwShow').addEventListener('click', async () => {
    pwShown = pwShown ? '' : await fetchPw();
    paint();
  });
  $('lanCopyPw').addEventListener('click', async (e) => {
    const btn = e.currentTarget;
    copyText(btn, await fetchPw());
  });
  $('lanFix').addEventListener('click', fix);
  $('lanCopyAddr').addEventListener('click', (e) => {
    copyText(e.currentTarget, (snap && snap.addrs && snap.addrs[0]) || '');
  });
  $('lanCopyPort').addEventListener('click', (e) => {
    copyText(e.currentTarget, String((snap && snap.port) || state.port));
  });

  return {
    take(info) {
      const has = 'lanShare' in info && supported();
      $('prefLan').hidden = !has;
      if (!has) return;
      if (!pressing) on = !!info.lanShare;
      if ('lanSharePasswordSet' in info) pwSet = !!info.lanSharePasswordSet;
      if ('lanShareNotice' in info) notice = info.lanShareNotice || '';
      paint();
      if (on && visible()) { poll(); schedule(); }
    },
    screen(slug) {
      if (slug === 'proxy' && on) { poll(); schedule(); } else if (slug !== 'proxy') stop();
    },
    /* Connected or not: whether it is listening has probably changed. */
    refresh() { if (on && visible()) poll(); },
  };
})();

/* ---------------------------------------------------------------- prefs */

function paintPrefs(info) {
  // The demo copy says so, on the bar, and offers its made-up accounts.
  state.demo = !!info.demo;
  document.documentElement.dataset.demo = state.demo ? '1' : '0';
  $('sysProxy').setAttribute('aria-checked', String(state.systemProxy));
  if (info.theme) applyTheme(info.theme);
  state.onClose = info.onClose || '';
  paintOnClose();
  if (info.window) paintWindowOptions(info.window);
  $('keepOnClose').setAttribute('aria-checked', String(!!info.keepOnClose));
  if (info.port) state.port = info.port;
  paintPort();
  $('folderPath').textContent = info.folder || '—';
  $('folderCount').textContent =
    `${info.serverCount || 0} servers · ${state.countries.length} countries`;
  state.serverCount = info.serverCount || 0;
  if (info.reachPerProvider) state.reachPer = info.reachPerProvider;
  paintReachPer();
  if (info.nordPerCity !== undefined) state.nordPer = info.nordPerCity;
  if (info.ssPerHost !== undefined) state.ssPer = info.ssPerHost;
  if (info.quickAt) state.quickAt = info.quickAt;
  paintQuick();
  paintNordPer();
  paintSsPer();
  paintAbout(info);
  paintSafety(info);
  paintPrivacy(info.privacy);
  paintUpdate(info.update);
  paintFailover(info.failover);

  // Whether anything can connect at all. What is signed in as what is the
  // roster's business now, and it paints itself - but the rest of the window
  // still needs to know whether there is a credential behind the button.
  const had = state.hasCredentials;
  state.hasCredentials = info.hasCredentials !== false;
  // The front of the app is left saying NOT SET UP by boot(), which is the
  // only place that can be said - and nothing said otherwise once an account
  // arrived. So signing in through the very sheet boot() opened put a green
  // "Saved and in use" behind a window still reading NOT SET UP and refusing
  // to connect, and only a restart cleared it.
  if (!had && state.hasCredentials && state.mode === 'off') {
    setStatus(idleWord(), 'off', '', '');
    setHint(`${state.countries.length} countries ready.`);
  }

  paintWay();
  paintSetStatus(info);
  if (info.routeWith) state.routeWith = info.routeWith;
  if ('tunReady' in info) state.tunReady = info.tunReady !== false;
  state.elevated = !!info.elevated;
  splitPane.take(info);
  paintRouteWith();
  lanPane.take(info);
  // #authUser, #authPass and #authSaid were the credentials pane, and they
  // went the same way #authPill did when the accounts roster replaced it.
  // Filling them in stayed behind, and $('authUser').value threw on every
  // repaint of this sheet.
  //
  // It cost the whole Settings screen. paintPrefs is called first, so the
  // throw took everything after it with it: paintSort, paintUse, the
  // acctRefresh that fills the roster, and render() - which is what actually
  // draws the sheet. The cog opened onto a pane that never painted.
  //
  // acctRefresh does this job now, and it reads the roster rather than a
  // single username, which is the whole reason the pane was replaced.
}

/* The settings home's top row: how many providers can connect and how
   Windows is routed. And the small counts on the rows under it. */
function paintSetStatus(info) {
  const per = (info && info.providerState) || {};
  const ready = Object.keys(per).filter((k) => per[k].usable).length;
  const tun = (info && info.routeWith) === 'tun';
  const routed = state.systemProxy;
  const put = (id, text, on) => {
    $(id).textContent = text;
    $(id + 'Dot').dataset.on = on ? '1' : '0';
  };
  put('setAcct', ready ? `${ready} ready` : 'none', ready > 0);
  put('setRoute', routed ? (tun ? 'Tunnel' : 'Proxy') : 'Off', routed);
  $('setAcctTag').textContent = String(ready);
  $('setPortTag').textContent = String(info && info.port || state.port || '');
  $('setServersTag').textContent = String((info && info.serverCount) || 0);
}

/* paintAuthPill lived here, and painted an #authPill that the accounts roster
   replaced. The element went; the call did not - and $('authPill') is null, so
   every boot threw on the line after `state.hasCredentials` was set.

   Nothing above it was affected and everything below it was: paintWay() never
   ran, so the Provider / Your server / Server + exit strip kept whatever it
   was last left showing, and tunnelPlan() was never asked for, so the tunnel
   pane stayed empty. Both looked like features that had not been written.

   It was invisible on the desktop because pywebview has no console anybody
   watches. It surfaced the first time the same page ran in a WebView, where
   an unhandled rejection goes to logcat with a line number. */

/* Putting a sheet away, rather than dropping it.

   They rose in over 167ms and vanished on the frame they were closed. The
   arrival said where the page came from and the departure said nothing, so
   going back felt like the app losing the page rather than closing it - and
   it is the half of the motion that tells you the thing you were reading is
   behind the thing you are looking at now.

   The animation is hung on an attribute and never on the element. There is a
   hard-won note above .sheet in the stylesheet about this: a rule that keeps
   a closed dialog laid out is how this app once shipped completely unusable,
   reporting open === false while eating every click. [open][data-closing]
   only ever matches a dialog that is still open.

   The timer is not a belt-and-braces flourish. animationend does not fire if
   the animation never starts - reduced motion, a display change mid-flight,
   a sheet closed twice - and a sheet left half-shut is exactly the failure
   that note is about. */
const SHUT_MS = 130;

function shut(dlg) {
  if (!dlg || !dlg.open) return;
  if (dlg.dataset.closing === '1') return;
  dlg.dataset.closing = '1';
  let done = false;
  const finish = () => {
    if (done) return;
    done = true;
    delete dlg.dataset.closing;
    dlg.close();
  };
  dlg.addEventListener('animationend', finish, { once: true });
  setTimeout(finish, SHUT_MS + 80);
}

function said(el, text, kind) {
  el.textContent = text || '';
  el.classList.toggle('is-bad', kind === 'bad');
  el.classList.toggle('is-good', kind === 'good');
  // 'work' is not a colour, it is a tense. The sentence is the same one it
  // was going to be either way; while the answer is still out, the light
  // passes along it.
  el.classList.toggle('is-work', kind === 'work');
}

/* ------------------------------------------------------- while it is out */

/* A button in this sheet that goes off and asks something used to say so by
   disabling itself, which the page draws at 45% - the same thing it does to a
   control you are not allowed to press. Test on a sleeping tunnel is four
   seconds of a real round trip and it read as a button that had broken.

   busy() is the whole of the answer: still unpressable, and now saying which
   kind of unpressable it is. The rim turns, the label takes the amber this
   app already uses for work in progress, and a screen reader is told the same
   thing by aria-busy rather than left to infer it from a disabled attribute
   that has meant "no" everywhere else.

   It also counts. Anything in flight anywhere in the sheet lifts data-work on
   the dialog, which is what the floor reads. */
let inFlight = 0;

function busy(el, on) {
  if (el) {
    el.disabled = on;
    el.dataset.busy = on ? '1' : '0';
    if (on) el.setAttribute('aria-busy', 'true');
    else el.removeAttribute('aria-busy');
  }
  // Guarded rather than trusted. A handler that returns early on an error
  // path and never releases would otherwise leave the field running amber
  // for the rest of the session, and a floor that is always busy says
  // nothing at all.
  inFlight = Math.max(0, inFlight + (on ? 1 : -1));
  paintWork();
}

function paintWork() {
  $('prefs').dataset.work =
    (inFlight || state.sweep || state.pinning) ? '1' : '0';
}

async function refreshPrefs() {
  const info = await window.pywebview.api.info();
  state.countries = info.countries || state.countries;
  state.fuse = new Fuse(state.countries, {
    keys: ['name', 'code', 'alias'], threshold: 0.4, ignoreLocation: true,
  });
  paintPrefs(info);
  state.favourites = info.favourites || state.favourites;
  state.sortBy = info.sortBy || state.sortBy;
  paintSort();
  paintUse(info);
  // Its own call, and allowed to fail on its own. Who this app signs in as
  // is a question for the roster, and folding it into info() would mean an
  // unreadable accounts file could keep the rest of the sheet from painting.
  acctRefresh().catch(() => {});
  render();
  return info;
}

/* ---------------------------------------------------------------- port */

function paintPort() {
  $('routeAddr').textContent = `127.0.0.1:${state.port}`;
  // Never while it is being typed in. The field is committed on leaving it,
  // not on every keystroke - moving a live connection is a worker restart,
  // and doing that four times to type "9050" would be four restarts.
  if (document.activeElement !== $('listenPort')) {
    $('listenPort').value = String(state.port);
  }
}

async function commitPort() {
  const typed = $('listenPort').value.trim();
  if (typed === String(state.port)) { said($('portSaid'), ''); return; }

  const moving = state.mode === 'on';
  if (moving) said($('portSaid'), 'Moving the connection…');
  const r = await window.pywebview.api.setPort(typed);

  // Whatever happened, the field goes back to the port that is really being
  // listened on. A refused number left sitting in the box is a window
  // claiming a port nothing is on.
  state.port = r.port || state.port;
  $('listenPort').value = String(state.port);
  paintPort();

  if (!r.ok) { said($('portSaid'), r.error, 'bad'); return; }
  if (r.moved) {
    said($('portSaid'), `Moved. Windows is now pointed at 127.0.0.1:${state.port}.`, 'good');
  } else if (r.busy) {
    said($('portSaid'),
         `Saved, but something already holds ${state.port} — until that stops, `
         + 'this will not come up.', 'bad');
  } else {
    said($('portSaid'), `Saved. It will listen on ${state.port}.`, 'good');
  }
}

/* ------------------------------------------------------------- sign-in */

/* ------------------------------------------ pinning them to real addresses */

/* The line under the middle node of the flow. It is the only one of the three
   that can be wrong, so it is the only one that says anything. */
const PIN_DIRECT_SAID =
  'No proxy at all. Where DNS is answered honestly this is all you need; '
  + 'where it is not, this stops and says so rather than writing an address '
  + 'that was invented to send you nowhere.';
const PIN_PROXY_SAID =
  'v2rayN, Nekoray, Clash and sing-box all listen on 10808 unless you moved '
  + 'them, and serve HTTP on 10809.';

function lockPin(locked) {
  for (const id of ['pinPick', 'pinOutPick', 'pinPort', 'pinMax', 'pinTest',
                    'pinMaxUp', 'pinMaxDown']) {
    $(id).disabled = locked;
  }
  for (const b of $('pinRoute').querySelectorAll('.seg__opt')) b.disabled = locked;
}

/* The reason a config produced nothing, in the width there is for it. The
   whole sentence stays on the row as its title - this is the column, not the
   explanation. */
function shortWhy(detail) {
  const said = (detail || '').toLowerCase();
  if (said.startsWith('could not resolve')) return 'not resolved';
  if (said.startsWith('no remote line')) return 'no remote';
  return said.split(',')[0].slice(0, 20) || 'skipped';
}

const PIN_MARK = {
  reachable: { href: '#i-check', className: 'is-served', title: 'answers' },
  unreachable: { href: '#i-x', className: 'is-quiet', title: 'no answer' },
  skipped: { href: '#i-x', className: 'is-refused', title: 'nothing written' },
  forged: { href: '#i-x', className: 'is-refused', title: 'thrown away' },
};

/* A tally is 150px tall and shows about ten rows. The runs behind them
   produce four hundred, every one was kept, and every one arrived with its
   own rise animation into a scroll container that kept getting deeper - which
   is why the pane crawled by the end of a pin run and the whole screen felt
   heavy afterwards. A screenful and a half is more than anyone scrolls back
   through, and the files on disk are the actual record. */
const TALLY_KEEP = 60;

function tallyPrepend(list, li) {
  if (li.parentNode !== list) list.prepend(li);
  while (list.children.length > TALLY_KEEP) list.lastElementChild.remove();
}

function pinRow(outcome, name, note, title) {
  const li = document.createElement('li');
  li.dataset.outcome = outcome;
  if (title) li.title = title;

  const who = document.createElement('span');
  who.className = 'tally__name';
  who.textContent = name;

  const what = document.createElement('span');
  what.className = 'tally__took mono';
  what.textContent = note;

  li.append(who, what);
  // Colour alone does not say reachable from not, so the ones that were
  // knocked on carry a mark as well.
  const mark = PIN_MARK[outcome];
  if (mark) li.append(icon(mark.href, `ico tally__mark ${mark.className}`,
                           mark.title));
  tallyPrepend($('pinTally'), li);
}

function drawPin(p) {
  const meter = $('pinMeter');

  if (p.phase === 'starting') {
    state.pinning = { total: p.total || 0, done: 0 };
    paintWork();
    $('pinTally').replaceChildren();
    $('pinTally').hidden = false;
    $('pinUse').hidden = true;
    meter.hidden = false;
    $('pinBar').style.width = '0%';
    $('pinGo').dataset.mode = 'running';
    lockPin(true);
    said($('pinSaid'), p.route === 'proxy'
      ? `Asking through 127.0.0.1:${p.port}…`
      : 'Asking directly…');
    return;
  }

  const run = state.pinning || (state.pinning = { total: 0, done: 0 });

  if (p.phase === 'route') {
    // It answered, which is more than the socket test knew: something is
    // there and it carried a real lookup.
    $('pinRouteStep').dataset.live = 'on';
    said($('pinRouteSaid'), p.via === 'direct'
      ? 'Answering directly.' : `Going through ${p.via}.`, 'good');
    return;
  }

  if (p.phase === 'resolving') {
    run.total = p.total || run.total;
    said($('pinSaid'), `Reading ${run.total} config${run.total === 1 ? '' : 's'}…`);
    return;
  }

  if (p.phase === 'forged') {
    // The censor caught in the act, and the whole reason this exists. It
    // belongs on the list, not in a line the next event overwrites.
    pinRow('forged', p.host, p.addresses,
           `${p.host} was answered with ${p.addresses}, which is not a public `
           + 'address. Thrown away.');
    return;
  }

  if (p.phase === 'result') {
    run.done = p.done;
    run.total = p.total || run.total;
    $('pinBar').style.width =
      `${Math.round((run.done / Math.max(1, run.total)) * 100)}%`;
    if (p.outcome === 'skipped') {
      pinRow('skipped', p.source, shortWhy(p.detail),
             `${p.source} — ${p.detail}`);
    } else {
      pinRow(p.outcome, p.name, p.ip,
             p.outcome === 'udp'
               ? `${p.ip}:${p.port} over UDP, which cannot be knocked on: `
                 + 'silence and success look the same.'
               : `${p.ip}:${p.port}`);
    }
    said($('pinSaid'), `${run.done} of ${run.total} read`);
    return;
  }

  if (p.phase === 'finished') {
    state.pinning = null;
    paintWork();
    $('pinGo').dataset.mode = 'idle';
    lockPin(false);
    meter.hidden = true;
    if (state.pinPlan) state.pinPlan.existing = p.inFolder;
    drawPinUse(p.out, p.inFolder);

    if (p.error) {
      said($('pinSaid'), p.error, 'bad');
      $('pinRouteStep').dataset.live = 'off';
    } else if (p.cancelled) {
      said($('pinSaid'),
           `Stopped. ${p.written} file${p.written === 1 ? '' : 's'} were `
           + 'written before it was, and they are as good as any other.');
    } else {
      const dead = p.unreachable
        ? ` ${p.unreachable} address${p.unreachable === 1 ? '' : 'es'} `
          + 'did not answer.' : '';
      const lost = p.skipped
        ? `, ${p.skipped} could not be resolved` : '';
      said($('pinSaid'),
           `Done. ${p.written} file${p.written === 1 ? '' : 's'} from `
           + `${p.read} config${p.read === 1 ? '' : 's'}${lost}.${dead}`,
           p.written ? 'good' : 'bad');
    }
    // The folder it just wrote into is one the sweep could be pointed at, and
    // possibly the one the app already connects through.
    refreshSweep();
    // And it is what a provider was waiting for. The engine has re-read its
    // folders by now, so this is the repaint that turns "none pinned" into a
    // count and lets the box be ticked - without it the pane went on
    // reporting the state from before the run that fixed it.
    refreshPrefs();
  }
}


/* One chip, and it is a verb: a pinned folder is worth nothing until
   something is reading from it. */
function drawPinUse(folder, count) {
  const list = $('pinUse');
  list.replaceChildren();
  list.hidden = !(folder && count);
  if (list.hidden) return;

  // Nothing to offer when the run wrote into one of the folders the app
  // reads anyway: those exits joined the list the moment it finished. The
  // button that was here said "Connect through these" and went through
  // useSiteFolder, which narrows - so pressing it after pinning Windscribe
  // took servers/ out of the list and lost every Surfshark exit with it.
  if (state.pinPlan && state.pinPlan.outIsStandard) {
    const li = document.createElement('li');
    li.className = 'pinuse__said';
    li.textContent = `${count} in the list already — nothing else to do.`;
    list.append(li);
    return;
  }

  const mine = folder === $('folderPath').textContent;
  const li = document.createElement('li');
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'chip' + (mine ? ' is-current' : '');
  b.dataset.folder = folder;
  b.disabled = mine;
  b.title = mine ? `Already connecting through these — ${folder}`
                 : `Connect through these instead — ${folder}`;
  const name = document.createElement('span');
  name.textContent = mine ? 'Connecting through these' : 'Connect through these';
  const n = document.createElement('span');
  n.className = 'chip__count';
  n.textContent = String(count);
  b.append(name, n);
  li.append(b);
  list.append(li);
}

function paintPinPlan(plan) {
  state.pinPlan = plan;
  $('pinFolder').textContent = plan.folder || '—';
  $('pinOut').textContent = plan.out || '—';
  $('pinCount').textContent = plan.total
    ? `${plan.total} waiting` : 'nothing waiting';

  $('pinRoute').dataset.route = plan.route;
  for (const b of $('pinRoute').querySelectorAll('.seg__opt')) {
    b.setAttribute('aria-pressed', String(b.dataset.route === plan.route));
  }
  $('pinPortWrap').hidden = plan.route !== 'proxy';
  $('pinRoute').dataset.route = plan.route;
  paintProxyUse(plan);
  // Never while it is being typed in: the answer to a keystroke arrives after
  // the next one, and a field that rewrites itself under the cursor cannot be
  // typed in at all.
  if (document.activeElement !== $('pinPort')) $('pinPort').value = String(plan.port);
  if (document.activeElement !== $('pinMax')) $('pinMax').value = String(plan.maxIps);
  $('pinTest').setAttribute('aria-checked', String(plan.test !== false));
  drawPinUse(plan.out, plan.existing);

  const blockers = plan.blockers || [];
  const proxyGone = blockers.find((b) => b.kind === 'no-proxy');

  if (plan.route === 'system') {
    $('pinRouteStep').removeAttribute('data-live');
    if (proxyGone) said($('pinRouteSaid'), proxyGone.say, 'bad');
    else said($('pinRouteSaid'), plan.systemProxy
      ? `Through Windows' proxy, ${plan.systemProxy}.`
      : 'Windows has no proxy set, so the lookups go straight out.',
    plan.systemProxy && plan.checked ? 'good' : '');
  } else if (plan.route !== 'proxy') {
    $('pinRouteStep').removeAttribute('data-live');
    said($('pinRouteSaid'), PIN_DIRECT_SAID);
  } else if (!plan.checked) {
    // Nothing was asked, so nothing is claimed. The node goes blank rather
    // than keeping an answer about a port that may have changed since.
    $('pinRouteStep').removeAttribute('data-live');
    said($('pinRouteSaid'), PIN_PROXY_SAID);
  } else if (proxyGone) {
    $('pinRouteStep').dataset.live = 'off';
    said($('pinRouteSaid'), proxyGone.say, 'bad');
  } else {
    $('pinRouteStep').dataset.live = 'on';
    said($('pinRouteSaid'),
         `Something is listening on 127.0.0.1:${plan.port}, so the lookups `
         + 'have somewhere to go.', 'good');
  }

  $('pinGo').disabled = blockers.length > 0;
  const other = blockers.find((b) => b.kind !== 'no-proxy');
  if (other) {
    said($('pinSaid'), other.say, 'bad');
  } else if (proxyGone) {
    said($('pinSaid'), '');            // the line above the button has it
  } else {
    said($('pinSaid'),
         `${plan.total} config${plan.total === 1 ? '' : 's'} · up to `
         + `${plan.most} file${plan.most === 1 ? '' : 's'} out · about `
         + `${plan.minutes} minute${plan.minutes === 1 ? '' : 's'}.`);
  }
}

/* What the proxy above is for, and - on the pinning page, where the choice
   no longer is - which way the lookups go. Direct has nothing to put
   anything through, so the switch goes quiet rather than claiming a route. */
function paintProxyUse(plan) {
  const use = plan.use === 'all' ? 'all' : 'lookups';
  const none = plan.route === 'direct'
    || (plan.route === 'system' && !plan.systemProxy);
  $('proxyUse').dataset.use = use;
  for (const b of $('proxyUse').querySelectorAll('.seg__opt')) {
    b.setAttribute('aria-pressed', String(b.dataset.use === use));
    b.disabled = none;
  }
  $('proxyUseStep').dataset.off = String(none);
  const where = plan.route === 'proxy' ? `127.0.0.1:${plan.port}`
    : plan.systemProxy;
  $('proxyUseNote').textContent = none ? 'no proxy to use'
    : use === 'all' ? 'the servers too' : 'the app’s fetches';
  said($('proxyUseSaid'), none || use !== 'all' ? ''
    : `The VPN servers are reached through ${where} too, from the next `
      + 'connection on.');
  said($('pinVia'), plan.route === 'direct'
    ? 'Names are looked up directly. Change it in Proxy & sharing.'
    : plan.route === 'proxy'
      ? `Names are looked up through 127.0.0.1:${plan.port}. Change it in `
        + 'Proxy & sharing.'
      : plan.systemProxy
        ? `Names are looked up through Windows' proxy, ${plan.systemProxy}. `
          + 'Change it in Proxy & sharing.'
        : 'Windows has no proxy set, so names are looked up directly. '
          + 'Change it in Proxy & sharing.');
}

async function refreshPin(check) {
  if (state.pinning) return;           // it is running; leave the readout alone
  paintPinPlan(await window.pywebview.api.pinPlan(null, null, !check));
}

/* The socket test is the slow half of a plan, so it is kept off the keystroke
   path - and kept from getting out of order with itself. Typing four digits
   would otherwise be four connection attempts whose answers can land in any
   order, and the last one to arrive would be the one believed. */
let pinAsked = 0;
async function checkPinProxy() {
  const mine = ++pinAsked;
  const plan = await window.pywebview.api.pinPlan(null, null, false);
  if (mine === pinAsked && !state.pinning) paintPinPlan(plan);
}

let pinPortTimer = null;
function commitPinPort() {
  clearTimeout(pinPortTimer);
  pinPortTimer = setTimeout(async () => {
    paintPinPlan(await window.pywebview.api.setPinRoute(null, $('pinPort').value));
    checkPinProxy();
  }, 350);
}

/* -------------------------------------------------- timing the servers */

const SWEEP_MINUTES_EACH = 0.25;   // the sweep script's own reckoning

function minutesLeft(done, total, elapsed) {
  // Measured once there is anything to measure from, and the script's flat
  // guess before that. Three servers in, this line is worth more than the
  // guess, because how long a server takes is mostly a property of the line
  // it is being reached over.
  const each = done >= 3 ? (elapsed / done) / 60 : SWEEP_MINUTES_EACH;
  return Math.max(1, Math.ceil((total - done) * each));
}

function drawSweep(p) {
  const meter = $('sweepMeter');
  const tally = $('sweepTally');

  if (p.phase === 'elevating') {
    state.sweep = { started: Date.now() / 1000, total: p.total || 0, done: 0 };
    paintWork();
    tally.replaceChildren();
    tally.hidden = false;
    meter.hidden = false;
    $('sweepBar').style.width = '0%';
    $('sweepGo').dataset.mode = 'running';
    $('sweepPick').disabled = true;
    $('sweepSites').disabled = true;
    $('sweepFirst').disabled = true;
    lockChoices(true);
    $('sweepWhere').hidden = true;
    said($('sweepSaid'), 'Waiting for Windows to allow it…');
    return;
  }

  const run = state.sweep || (state.sweep = { started: Date.now() / 1000, total: 0, done: 0 });

  if (p.phase === 'testing') {
    run.done = p.done;
    run.total = p.total;
    $('sweepBar').style.width = `${Math.round((p.done / Math.max(1, p.total)) * 100)}%`;
    const left = minutesLeft(p.done - 1, p.total, Date.now() / 1000 - run.started);
    said($('sweepSaid'),
         `${p.done} of ${p.total} · about ${left} minute${left === 1 ? '' : 's'} left`);
    return;
  }

  if (p.phase === 'result') {
    // Rows are rewritten as more is learned about the same server - the
    // verdict lands after the handshake time, and each named site after that
    // - so a row is replaced rather than added twice.
    const key = `${run.done}:${p.name}`;
    const li = tally.firstElementChild && tally.firstElementChild.dataset.key === key
      ? tally.firstElementChild : document.createElement('li');
    li.replaceChildren();
    li.dataset.key = key;
    li.dataset.outcome = p.outcome;

    const name = document.createElement('span');
    name.className = 'tally__name';
    name.textContent = p.name || '—';

    const sites = document.createElement('span');
    sites.className = 'tally__sites';
    for (const s of p.sites || []) {
      sites.append(icon(s.served ? '#i-check' : '#i-x',
                        `ico ${s.served ? 'is-served' : 'is-refused'}`,
                        `${s.host} — ${s.served ? 'served' : 'refused'}`));
    }

    const took = document.createElement('span');
    took.className = 'tally__took';
    took.textContent = p.outcome === 'up'
      ? `${p.seconds != null ? p.seconds.toFixed(1) : '?'}s${p.verdict ? ` · ${p.verdict}` : ''}`
      : ({ noconnect: 'would not come up',
           unreachable: 'no answer',
           noroute: 'no route' })[p.outcome] || p.outcome;

    li.append(name, sites, took);
    tallyPrepend(tally, li);
    return;
  }

  if (p.phase === 'finished') {
    state.sweep = null;
    paintWork();
    $('sweepGo').dataset.mode = 'idle';
    $('sweepPick').disabled = false;
    $('sweepSites').disabled = false;
    $('sweepFirst').disabled = false;
    lockChoices(false);
    meter.hidden = true;
    drawSiteFolders(p.siteFolders, $('folderPath').textContent);
    drawWhere(p);
    if (p.error) {
      said($('sweepSaid'), p.error, 'bad');
    } else if (p.cancelled) {
      said($('sweepSaid'),
           `Stopped. ${p.worked} of ${p.tested} tested so far came up.`);
    } else {
      said($('sweepSaid'),
           `Done. ${p.worked} of ${p.tested} came up`
           + (p.quickest != null ? `, quickest in ${p.quickest.toFixed(1)}s.` : '.'),
           'good');
    }
    // The folder it just wrote into is the one the list is read from, so the
    // countries and their times have changed underneath us.
    refreshPrefs();
  }
}

window.onSweep = drawSweep;

/* Where the ones that came up have gone. Said only when something did come
   up: after a run where nothing connected, naming a folder would be naming an
   empty one, and a cancelled run has usually written nothing either. The path
   is the whole point, so it is given in full rather than as a folder name you
   would then have to go looking for. */
function drawWhere(p) {
  const el = $('sweepWhere');
  el.replaceChildren();
  if (p.error || !p.worked || !p.into) { el.hidden = true; return; }

  const kept = document.createElement('span');
  kept.textContent = `Kept in ${p.into}`;
  el.append(kept);

  // Only when this run named sites. The per-site folders hold one copy each
  // of whichever servers served them, which is a different list from the one
  // above and worth pointing at separately.
  //
  // Named against the folder on the line above when it sits beside it, which
  // is the usual case: a second absolute path differing from the first in its
  // last word is a line you have to read twice, and at this width it wrapped
  // through the middle of the word that mattered.
  if (p.siteTestDir) {
    const parent = p.into.replace(/[\\/][^\\/]+[\\/]?$/, '');
    const beside = parent && p.siteTestDir.slice(0, parent.length) === parent
      ? p.siteTestDir.slice(parent.length).replace(/^[\\/]/, '')
      : '';
    const per = document.createElement('span');
    per.textContent = beside
      ? `Per site, in ${beside}\\ beside it`
      : `Per site, in ${p.siteTestDir}`;
    el.append(per);
  }
  el.hidden = false;
}

function drawSiteFolders(folders, current) {
  const list = $('siteFolders');
  list.replaceChildren();
  list.hidden = !(folders && folders.length);
  for (const f of folders || []) {
    const li = document.createElement('li');
    const b = document.createElement('button');
    const mine = f.folder === current;
    b.type = 'button';
    b.className = 'chip' + (mine ? ' is-current' : '');
    b.dataset.folder = f.folder;
    b.disabled = mine;
    b.title = mine
      ? `Already connecting through these — ${f.folder}`
      : `Connect only through the servers that reached this — ${f.folder}`;
    const name = document.createElement('span');
    name.textContent = f.tag;
    const count = document.createElement('span');
    count.className = 'chip__count';
    count.textContent = mine ? `${f.count} · in use` : `${f.count}`;
    b.append(name, count);
    li.append(b);
    list.append(li);
  }
}

// Once it is running the choices are settled, and a control that still looks
// live but changes nothing is worse than one that is plainly out of reach.
function lockChoices(locked) {
  for (const el of document.querySelectorAll('#sweepScope .scope__row, '
                                             + '#sweepRoute .scope__row, '
                                             + '#sweepLords .chip, #lookUpOwners')) {
    el.disabled = locked;
  }
}

/* The routes, and what each would cost in minutes. Minutes rather than a
   count, because the count is the same for two of them and the minutes are
   not - dialling five hundred exits is an afternoon and asking the server
   about them is a quarter of an hour. */
const ROUTE_WHY = {
  'provider': 'Connects to each one for real, writes how long its handshake '
    + 'took on the front of its name, and drops it again. That is the number '
    + 'the list is ordered by, and the only way to know it. Your connection '
    + 'goes down and up once per server, so reckon in minutes.',
};

const ROUTE_SAYS = {
  'provider': 'Times the OpenVPN handshake from here: the honest number for '
    + 'a connection made from this line.',
};

function drawRoute(plan) {
  const now = plan.route || 'provider';
  for (const row of $('sweepRoute').querySelectorAll('.scope__row')) {
    const route = row.dataset.route;
    row.setAttribute('aria-pressed', String(route === now));
    const cell = row.querySelector('.scope__count');
    const mins = (plan.routeMinutes || {})[route];
    const text = mins == null ? '—' : `${mins} min`;
    if (cell.textContent !== text) {
      cell.textContent = text;
      cell.classList.remove('turned');
      void cell.offsetWidth;
      cell.classList.add('turned');
    }
    row.disabled = !!state.sweep;
  }
  $('routeSaid').textContent = ROUTE_SAYS[now] || '';
  if (ROUTE_WHY[now]) $('sweepWhy').textContent = ROUTE_WHY[now];
}

function drawScope(plan) {
  for (const row of $('sweepScope').querySelectorAll('.scope__row')) {
    const scope = row.dataset.scope;
    row.setAttribute('aria-pressed', String(scope === plan.scope));
    // The number is what changed, so the number is what says so.
    const cell = row.querySelector('.scope__count');
    const now = (plan.scopeCounts || {})[scope];
    const text = now == null ? '—' : String(now);
    if (cell.textContent !== text) {
      cell.textContent = text;
      cell.classList.remove('turned');
      void cell.offsetWidth;
      cell.classList.add('turned');
    }
    const n = now;
    // A grouping that comes to nothing is not a choice. Grouping by company
    // on a folder whose addresses have never been looked up is the case that
    // matters: it reads zero, and offering it would be offering a dead end.
    const dead = !state.sweep && n === 0;
    row.disabled = !!state.sweep || dead;
    row.title = dead && scope.startsWith('company')
      ? 'No address here has been looked up, so there are no companies to group by'
      : '';
  }
}

function drawLandlords(plan) {
  const list = $('sweepLords');
  const chosen = new Set(plan.chosen || []);
  list.replaceChildren();

  for (const c of plan.companies || []) {
    const li = document.createElement('li');
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip';
    b.dataset.lord = c.name;
    b.setAttribute('aria-pressed', String(chosen.has(c.name)));
    b.title = c.countries.length
      ? `${c.count} addresses in ${c.countries.slice(0, 6).join(', ')}`
      : `${c.count} addresses`;

    const owner = document.createElement('span');
    owner.textContent = c.owner;
    const asn = document.createElement('span');
    asn.className = 'chip__asn';
    asn.textContent = c.asn || '';
    const count = document.createElement('span');
    count.className = 'chip__count';
    count.textContent = c.count;

    b.append(owner, asn, count);
    li.append(b);
    list.append(li);
  }

  const traced = (plan.companies || []).length;
  const untraced = plan.untraced || 0;
  $('lookUpRow').hidden = !untraced;
  if (!traced && !untraced) {
    said($('lordsSaid'), '');
  } else if (untraced) {
    // Named rather than glossed over: choosing any company at all leaves
    // these out, so a count that quietly shrinks would be the app hiding its
    // own arithmetic.
    said($('lordsSaid'),
         `${traced} compan${traced === 1 ? 'y' : 'ies'} · ${untraced} address`
         + `${untraced === 1 ? '' : 'es'} not looked up yet, and picking any `
         + `company leaves ${untraced === 1 ? 'it' : 'them'} out.`);
  } else {
    said($('lordsSaid'),
         `${traced} compan${traced === 1 ? 'y' : 'ies'}, every address traced.`);
  }
}

function paintSweepPlan(plan) {
  state.plan = plan;
  $('sweepFolder').textContent = plan.folder || '—';
  if (document.activeElement !== $('sweepSites')) {
    $('sweepSites').value = (plan.sites || []).join(', ');
  }
  if (document.activeElement !== $('sweepFirst')) {
    $('sweepFirst').value = plan.first ? String(plan.first) : '';
  }
  drawRoute(plan);
  drawScope(plan);
  drawLandlords(plan);
  drawSiteFolders(plan.siteFolders, plan.into);
  // Last, because it reads what the four above just wrote.
  drawFolds(plan);

  const blocked = (plan.blockers || [])[0];
  $('sweepGo').disabled = !!blocked || !plan.count;
  if (blocked) {
    said($('sweepSaid'), blocked.say, 'bad');
    return;
  }
  // Nothing to test, and never just "0 servers" - the number on its own reads
  // as an empty folder, when the usual cause is a grouping that has nothing to
  // group by yet.
  if (!plan.count) {
    said($('sweepSaid'),
         (plan.companies || []).length
           ? 'Those choices leave no servers to test.'
           : 'Nothing here has been looked up yet, so there are no companies '
             + 'to group by. Look the rest up, or test every address.',
         'bad');
    return;
  }
  const named = (plan.sites || []).length;
  // The folder's own number stays in view whenever the choices have cut it
  // down, because "16 servers" on its own reads like the folder only has 16.
  const of = plan.total && plan.total !== plan.count ? ` of ${plan.total}` : '';
  said($('sweepSaid'),
       `${plan.count}${of} servers · about ${plan.minutes} minute`
       + `${plan.minutes === 1 ? '' : 's'}, and the connection drops for each one.`
       + (named ? ` Each one is also asked for ${named} site${named === 1 ? '' : 's'}.` : ''));
}

async function refreshSweep(folder) {
  if (state.sweep) return;             // it is running; leave the readout alone
  paintSweepPlan(await window.pywebview.api.sweepPlan(folder || null));
}

/* ---------------------------------------------------------------- start */

/* The main screen, which has been waiting behind data-boot (index.html).
   Called once the first run has been settled - either because there is
   nothing of it to do, or because the sheet that does it is already up in
   front. Harmless twice. */
function ready() {
  delete document.documentElement.dataset.boot;
}

async function bootSteps() {
  const info = await window.pywebview.api.boot();
  state.countries = info.countries || [];
  state.picked = info.picked || 'de';
  state.way = info.mode || 'surfshark';
  state.systemProxy = info.systemProxy !== false;
  state.port = info.port || state.port;
  state.fuse = new Fuse(state.countries, {
    keys: ['name', 'code', 'alias'], threshold: 0.4, ignoreLocation: true,
  });
  paintPrefs(info);

  // Nothing to connect with, so the welcome goes up now - before the
  // intro rather than after it. Opened afterwards, it arrived a beat late:
  // the intro takes a moment to fade and the main screen it uncovered was
  // on screen for that moment, Connect button and all.
  const welcome = !info.hasCredentials;
  if (welcome) openWelcome();
  const fresh = !info.introSeen;
  if (fresh) await runIntro();
  ready();
  showUpdateResult();
  showWhatsNew(fresh);

  if (!info.hasCredentials) {
    setStatus('NOT SET UP', 'fail', 'No sign-in details yet', '');
    // Guidance, not a failure: it goes in the notes, not to Windows.
    setHint('Add an account and this can connect.', false);
    render();
    // Nothing to connect with: the welcome above asks how it will
    // connect, rather than opening Settings on a page of options.
    paintUse(info);
    acctRefresh().catch(() => {});
    if (welcome) return;
  }
  if (info.recovered) {
    setHint('The app did not close properly last time. Windows proxy settings have been put back.');
  }

  const s = info.status || {};
  if (s.state === 'on') {
    window.onConnected(s);
  } else {
    state.mode = 'off';
    setStatus(idleWord(), 'off', '', '');
    if (!info.recovered) setHint(`${state.countries.length} countries ready.`);
    render();
  }
  // Signed in, but an account with no servers yet: get them ready now.
  const lacking = providersWithoutServers(info);
  if (lacking.length && s.state !== 'on') prepareServers(lacking[0]);
  // Asked for once the window is already usable: it is a network round trip
  // and nothing on screen depends on it arriving.
  window.pywebview.api.whoami();
  // Off what boot already carried, rather than a second round trip for
  // something that was in the first one.
  if (info.sources) state.sources = info.sources;
  paintSourceHead();
  refreshDead();
  warmFlags(state.countries.map((c) => c.code));
  // Built now, while nothing is waiting for it, rather than in the frame the
  // sheet is animating in. The dialog is closed, so none of this paints - it
  // is the DOM work that is being moved, and the flags are being fetched
  // alongside it by the line above.
  drawList('');
}

/* --------------------------------------------------------------- wiring */

/* Whether anything can see the front of the app right now.

   The sheets are full-screen opaque dialogs, and `document.hidden` does not
   go true for one - so with Settings open the WebGL sphere went on drawing
   at full rate behind it, and the blurred card it sits on went on being
   recomposited with it. sphere.js reads this flag and stops.

   Watched rather than set beside each showModal(): there are six dialogs in
   here, and the seventh would have been the one nobody remembered. */
const covered = new MutationObserver(() => {
  document.body.dataset.covered =
    document.querySelector('dialog.sheet[open]') ? '1' : '0';
});
for (const sheet of document.querySelectorAll('dialog.sheet')) {
  covered.observe(sheet, { attributes: true, attributeFilter: ['open'] });
}

$('act').addEventListener('click', onAct);

/* The orb as a button. A press does what the Connect button does; held for
   600 ms it reconnects - disconnect, then connect to the same pick - which
   is the one thing a stuck connection usually needs, without two presses
   and a wait between them. */
async function reconnect() {
  if (state.mode === 'busy') return;
  if (state.mode === 'on') await onAct();
  await onAct();
}

(function () {
  const orb = $('orb');
  let timer = 0;
  let held = false;
  const lift = () => { clearTimeout(timer); orb.classList.remove('is-pressed'); };
  orb.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || !state.hasCredentials) return;
    held = false;
    orb.classList.add('is-pressed');
    timer = setTimeout(() => { held = true; lift(); reconnect(); }, 600);
  });
  orb.addEventListener('pointerup', lift);
  orb.addEventListener('pointerleave', lift);
  orb.addEventListener('click', () => {
    if (held) { held = false; return; }
    if (state.hasCredentials) onAct();
  });
  orb.addEventListener('keydown', (e) => {
    if ((e.key === 'Enter' || e.key === ' ') && state.hasCredentials) {
      e.preventDefault();
      onAct();
    }
  });
})();

/* Settings, Accounts: a provider's row opens its own page; the last
   row adds one. */
for (const card of document.querySelectorAll('.prov')) {
  const head = card.querySelector('.prov__head');
  head.setAttribute('role', 'button');
  head.tabIndex = 0;
  const go = () => {
    if (state.screen !== card.dataset.provider) showScreen(card.dataset.provider);
  };
  // The whole card opens the page, as it is drawn in the list. The tick, the
  // step button and the refresh are their own controls and do not.
  card.addEventListener('click', (e) => {
    if (state.screen !== 'accounts') return;
    if (e.target.closest('.prov__use, button, a, input')) return;
    go();
  });
  // The switch on the row is its own control: pressing it does not open
  // the page.
  head.addEventListener('click', (e) => { if (!e.target.closest('.prov__use')) go(); });
  head.addEventListener('keydown', (e) => {
    if (e.target.closest('.prov__use')) return;
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); go(); }
  });
}
$('provAdd').addEventListener('click', () => showScreen('addprov'));
for (const b of document.querySelectorAll('#addProv [data-pick]')) {
  b.addEventListener('click', () => {
    showScreen(b.dataset.pick);
    acctSetProvider(b.dataset.pick);
    acctShowForm(true);
  });
}
// Try the next account when the one in use is turned away, per provider.
for (const key of PROVIDER_KEYS) {
  const sw = $('fail' + key[0].toUpperCase() + key.slice(1));
  sw.addEventListener('click', async () => {
    const on = sw.getAttribute('aria-checked') !== 'true';
    sw.setAttribute('aria-checked', String(on));
    const r = await window.pywebview.api.setFailover(key, on);
    if (r && r.failover) paintFailover(r.failover);
  });
}
function paintFailover(f) {
  if (!f) return;
  for (const key of PROVIDER_KEYS) {
    $('fail' + key[0].toUpperCase() + key.slice(1))
      .setAttribute('aria-checked', String(f[key] !== false));
  }
}
$('acctDlgBack').addEventListener('click', () => acctShowForm(false));

/* About: where this copy is, and the way to open each place. */
/* The kill switch and the lock, from what the app read off the machine:
   a lock that did not take is never shown as on. */
function paintSafety(info) {
  $('killSwitch').setAttribute('aria-checked', String(info.killSwitch !== false));
  const lock = info.lock || {};
  $('lockdown').setAttribute('aria-checked', String(!!lock.on));
  // What the lock cannot hold, when it is on and that is not nothing.
  const gaps = [].concat(lock.problems || []).filter(Boolean);
  if (lock.on && lock.leaks) gaps.push(lock.leaks);
  $('lockSub').textContent = lock.on && gaps.length
    ? gaps.join(' ')
    : 'offline whenever Relay is not connected';
  $('lockSub').classList.toggle('is-bad', !!(lock.on && gaps.length));
}

/* Settings -> Connection: WebRTC leak protection and geo spoof (guard.py). */
function paintPrivacy(p) {
  if (!p) return;
  $('webrtcGuard').setAttribute('aria-checked', String(!!p.webrtc));
  $('geoSpoof').setAttribute('aria-checked', String(!!p.geo));
  const place = p.place;
  $('geoNote').textContent = p.geo && place
    ? `now ${place.city || place.country.toUpperCase()} · ${place.zone}`
    : p.geo ? 'applied when connected: time zone and location'
      : 'time zone follows the exit, location off';
}
window.onPrivacy = paintPrivacy;

$('webrtcGuard').addEventListener('click', async () => {
  const sw = $('webrtcGuard');
  const on = sw.getAttribute('aria-checked') !== 'true';
  sw.disabled = true;
  said($('privacySaid'), 'Setting the browsers…', 'work');
  let r;
  try { r = await window.pywebview.api.setWebrtcGuard(on); } finally { sw.disabled = false; }
  if (r && r.privacy) paintPrivacy(r.privacy);
  if (!r || !r.ok) {
    said($('privacySaid'), (r && r.error) || 'Nothing changed.', 'bad');
    return;
  }
  const open = (r.restart || []).join(', ');
  said($('privacySaid'), r.said || (on
    ? 'On. DNS no longer touches your own line. ' +
      (open ? `${open} ${r.restart.length > 1 ? 'are' : 'is'} open and still leaks WebRTC: quit it fully (also from the tray) and start it again. `
            : 'Browsers you start from now on are covered. ') +
      (r.reconnect ? 'Tunnel mode takes it on the next connect.' : '')
    : 'Off. Iranian sites are looked up on your line again; browsers get their own WebRTC settings back after a restart.'),
  r.said ? 'bad' : 'good');
});

$('geoSpoof').addEventListener('click', async () => {
  const sw = $('geoSpoof');
  const on = sw.getAttribute('aria-checked') !== 'true';
  sw.setAttribute('aria-checked', String(on));
  const r = await window.pywebview.api.setGeoSpoof(on);
  if (r && r.privacy) paintPrivacy(r.privacy);
  said($('privacySaid'), on
    ? 'On. While connected, Windows takes the exit’s time zone and keeps your location from programs.'
    : 'Off. Time zone and location go back as they were.', 'good');
});

$('killSwitch').addEventListener('click', async () => {
  const sw = $('killSwitch');
  const on = sw.getAttribute('aria-checked') !== 'true';
  sw.setAttribute('aria-checked', String(on));
  const r = await window.pywebview.api.setKillSwitch(on);
  if (!r || !r.ok) { sw.setAttribute('aria-checked', String(!on)); return; }
  sw.setAttribute('aria-checked', String(r.killSwitch));
  if (r.held) {
    said($('safetySaid'), r.held, 'bad');
  } else if (r.released) {
    state.blocked = false;
    window.onDisconnected(null, r.locked);
    said($('safetySaid'), 'Off, and the block it was holding is lifted.', 'good');
  } else {
    said($('safetySaid'), on ? 'A drop now blocks the internet until you reconnect or disconnect.'
      : 'A drop now falls back to your own line.', 'good');
  }
});

$('lockdown').addEventListener('click', async () => {
  const sw = $('lockdown');
  const on = sw.getAttribute('aria-checked') !== 'true';
  sw.setAttribute('aria-checked', String(on));
  sw.disabled = true;
  said($('safetySaid'), on ? 'Asking Windows for approval to hold everything but Relay…'
    : 'Asking Windows for approval to put the firewall back…', 'work');
  let r;
  try { r = await window.pywebview.api.setLockdown(on); } finally { sw.disabled = false; }
  paintSafety({ killSwitch: $('killSwitch').getAttribute('aria-checked') === 'true',
                lock: (r && r.lock) || {} });
  if (!r || !r.ok) {
    said($('safetySaid'), (r && r.error) || 'Nothing changed.', 'bad');
    return;
  }
  said($('safetySaid'), r.said || (r.lock && r.lock.on
    ? 'On. Whenever Relay is not connected, this PC is offline.'
    : 'Off. The firewall is back as it was.'), r.said ? 'bad' : 'good');
  if (state.mode !== 'on' && !(r.lock && r.lock.on)) {
    setStatus(idleWord(), 'off', '', '');
  }
});

/* Settings → Reset network. Connected, the first click only asks: the
   reset takes the connection down with the hold, and that is said on the
   button before it happens. */
$('netReset').addEventListener('click', async () => {
  const b = $('netReset');
  const wasOn = state.mode === 'on';
  if (wasOn && b.dataset.ask !== 'true') {
    b.dataset.ask = 'true';
    b.textContent = 'Disconnect and reset';
    said($('netResetSaid'), 'Relay is connected. This disconnects it first.', 'work');
    return;
  }
  delete b.dataset.ask;
  b.textContent = 'Reset';
  busy(b, true);
  said($('netResetSaid'), 'Windows will ask for administrator rights…', 'work');
  let r;
  try { r = await window.pywebview.api.resetNetwork(); } catch (e) { r = { ok: false, error: String(e) }; }
  busy(b, false);
  if (r && r.lock) paintSafety({ killSwitch: $('killSwitch').getAttribute('aria-checked') === 'true', lock: r.lock });
  if (wasOn && r && !r.cancelled) window.onDisconnected(null, false);
  if (r && r.ok) {
    said($('netResetSaid'), 'Done. Relay holds nothing now, and every program can go out again.', 'good');
    if (state.mode !== 'on') setStatus(idleWord(), 'off', '', '');
  } else {
    said($('netResetSaid'), (r && r.error) || 'Nothing changed.', r && r.cancelled ? '' : 'bad');
  }
});

/* The title bar's Update button: only when GitHub has a newer release. */
let barUpdate = {};
function paintUpdate(u) {
  barUpdate = u || {};
  const b = $('barUpdate');
  b.hidden = !barUpdate.newer;
  if (!barUpdate.newer) return;
  b.disabled = !!barUpdate.busy;
  b.classList.remove('is-bad');
  $('barUpdateText').textContent = barUpdate.busy ? 'Updating…' : `Update ${barUpdate.latest || ''}`.trim();
  b.title = barUpdate.canInstall
    ? `Relay ${barUpdate.latest} is out. Download it, restart Relay on it.`
    : `Relay ${barUpdate.latest} is out. Opens the release page.`;
}
window.onUpdate = paintUpdate;
window.onUpdateProgress = (p) => {
  const b = $('barUpdate');
  if (p.error) {
    b.disabled = false;
    b.classList.add('is-bad');
    $('barUpdateText').textContent = 'Update failed';
    b.title = p.error;
    return;
  }
  b.disabled = true;
  const said = p.phase === 'restarting' ? 'Restarting…'
    : p.total ? `Downloading ${Math.floor((100 * p.done) / p.total)}%` : 'Downloading…';
  $('barUpdateText').textContent = said;
  // About's own line, when that is where the button was pressed.
  if ($('updateSay')) $('updateSay').textContent = said.toLowerCase();
};
/* Both buttons - the title bar's and About's - do the same thing: replace this
   copy with the newer one and start it, with no zip to find and unpack. Only a
   copy that cannot (one run from source) is sent to the release page. */
async function runUpdate() {
  const b = $('barUpdate');
  b.disabled = true;
  b.classList.remove('is-bad');
  $('barUpdateText').textContent = barUpdate.canInstall ? 'Downloading…' : 'Opening…';
  const r = await window.pywebview.api.installUpdate();
  if (!r || !r.ok) {
    b.disabled = false;
    b.classList.add('is-bad');
    $('barUpdateText').textContent = 'Update failed';
    b.title = (r && r.error) || 'Nothing happened.';
    return r;
  }
  if (!barUpdate.canInstall) paintUpdate(barUpdate);
  return r;
}
$('barUpdate').addEventListener('click', runUpdate);

/* The window shown once after an update: what changed, from whatsnew.json.
   The copy records that it has been shown as it hands it over, so closing it
   any way at all - the button, Escape, the window - does not bring it back. A
   first run is only recorded; there is nothing for it to catch up on. */
async function showWhatsNew(fresh) {
  let got = null;
  try { got = await window.pywebview.api.whatsNew(fresh); } catch (e) { return; }
  const entries = (got && got.entries) || [];
  if (!entries.length) return;
  const body = $('newsBody');
  body.replaceChildren();
  for (const e of entries) {
    const rel = document.createElement('section');
    rel.className = 'news__rel';
    if (entries.length > 1) {
      const head = document.createElement('p');
      head.className = 'news__ver';
      head.textContent = e.version;
      if (e.date) {
        const when = document.createElement('span');
        when.className = 'news__date';
        when.textContent = e.date;
        head.appendChild(when);
      }
      rel.appendChild(head);
    }
    const list = document.createElement('ul');
    list.className = 'news__list';
    for (const item of e.items) {
      const li = document.createElement('li');
      li.textContent = item;
      list.appendChild(li);
    }
    rel.appendChild(list);
    body.appendChild(rel);
  }
  $('newsTitle').textContent = `Relay ${entries[0].version}`;
  $('newsDlg').showModal();
}
$('newsClose').addEventListener('click', () => shut($('newsDlg')));
$('newsOk').addEventListener('click', () => shut($('newsDlg')));

/* How the update that started this copy went. The swap runs after the old
   copy exits and opens the new one - or, when Windows would not let a file be
   replaced, the old one again. Said once, in the title bar, with the reason. */
async function showUpdateResult() {
  let got = null;
  try { got = await window.pywebview.api.updateResult(); } catch (e) { return; }
  const r = got && got.result;
  if (!r || r.ok) return;
  const b = $('barUpdate');
  b.hidden = false;
  b.disabled = false;
  b.classList.add('is-bad');
  $('barUpdateText').textContent = 'Update failed';
  b.title = r.why || 'The update did not finish.';
}

/* About: whether GitHub has a newer copy. Asked only when pressed. */
let updateUrl = '';
$('updateCheck').addEventListener('click', async () => {
  const b = $('updateCheck');
  b.disabled = true;
  $('updateSay').textContent = 'asking GitHub…';
  let r;
  try { r = await window.pywebview.api.checkUpdate(); } catch (e) { r = null; }
  b.disabled = false;
  if (!r || r.ok === false) {
    $('updateSay').textContent = (r && r.error) || 'GitHub did not answer. Try again later.';
    $('updateOpen').hidden = true;
    return;
  }
  if (r.newer) {
    updateUrl = r.url || '';
    $('updateTitle').textContent = `Version ${r.latest || r.tag} is out`;
    $('updateSay').textContent = `this copy is ${r.current || 'older'}`;
    $('updateTag').textContent = r.tag || '';
    // The real update where this copy can do it; the page only where it
    // cannot (run from source).
    barUpdate.canInstall = !!r.canInstall;
    $('updateOpenText').textContent = r.canInstall ? 'Update now' : 'Open the release page';
    $('updateOpen').hidden = false;
  } else {
    $('updateTitle').textContent = 'Check for a newer version';
    $('updateSay').textContent = `up to date${r.latest ? ` · newest is ${r.latest}` : ''}`;
    $('updateOpen').hidden = true;
  }
});
$('updateOpen').addEventListener('click', async () => {
  if (barUpdate.canInstall) {
    $('updateOpen').disabled = true;
    const r = await runUpdate();
    if (!r || !r.ok) {
      $('updateOpen').disabled = false;
      $('updateSay').textContent = (r && r.error) || 'The update did not start.';
    }
    return;
  }
  const r = await window.pywebview.api.openReleases(updateUrl);
  if (r && !r.ok) $('updateSay').textContent = r.error;
});

function paintAbout(info) {
  $('aboutVersion').textContent = `version ${info.version || 'dev'}`;
  $('aboutPort').textContent = `127.0.0.1:${info.port || state.port || ''}`;
  const pl = info.places || {};
  $('aboutApp').textContent = pl.app || '';
  $('aboutData').textContent = pl.data || '';
}
for (const row of document.querySelectorAll('#aboutCard [data-place]')) {
  row.addEventListener('click', async () => {
    const r = await window.pywebview.api.openPlace(row.dataset.place);
    said($('aboutSaid'), r && !r.ok ? r.error : '', r && !r.ok ? 'bad' : '');
  });
}

/* Routing: Programs and Sites are pages of their own, and the Iranian sites
   row opens the whole list - except where the switch on it is pressed. */
for (const row of document.querySelectorAll('#prefSplit [data-open]')) {
  row.addEventListener('click', () => showScreen(row.dataset.open));
}
document.querySelector('#prefSplit .split__iran').addEventListener('click', (e) => {
  if (e.target.closest('.toggle')) return;
  showScreen('iran');
});

const iranPage = (() => {
  const CAP = 300;
  let lists = null;
  let tab = 'domains';
  const list = $('iranList');
  async function load() {
    if (lists) return;
    const r = await window.pywebview.api.splitIranList();
    lists = r && r.ok ? r : { domains: [], ranges: [] };
  }
  function paint() {
    if (!lists) return;
    const off = new Set(splitPane.iranOff());
    const q = $('iranFind').value.trim().toLowerCase();
    const all = lists[tab] || [];
    const hits = q ? all.filter((v) => v.toLowerCase().includes(q)) : all;
    const seg = $('iranTab');
    seg.dataset.tab = tab;
    for (const b of seg.querySelectorAll('.seg__opt')) {
      const n = (lists[b.dataset.tab] || []).length.toLocaleString('en-US');
      b.textContent = `${b.dataset.tab === 'domains' ? 'Domains' : 'Ranges'} · ${n}`;
      b.setAttribute('aria-pressed', String(b.dataset.tab === tab));
    }
    list.textContent = '';
    for (const v of hits.slice(0, CAP)) {
      const li = document.createElement('li');
      li.className = 'srow ilist__row';
      li.dataset.value = v;
      const out = off.has(v);
      li.dataset.off = out ? '1' : '0';
      const copy = document.createElement('span');
      copy.className = 'srow__copy';
      const b = document.createElement('b');
      b.className = 'mono';
      b.textContent = v;
      copy.append(b);
      if (out) {
        const sm = document.createElement('small');
        sm.textContent = 'taken out · goes through Relay';
        copy.append(sm);
      }
      const act = document.createElement('button');
      act.type = 'button';
      if (out) {
        act.className = 'mini';
        act.textContent = 'Put back';
      } else {
        act.className = 'xbtn';
        act.setAttribute('aria-label', `Take ${v} out`);
        act.append(icon('#i-x', 'ico'));
      }
      act.addEventListener('click', () => { splitPane.flipIran(v); paint(); });
      li.append(copy, act);
      list.append(li);
    }
    const n = off.size;
    const more = hits.length > CAP ? `Showing ${CAP} of ${hits.length.toLocaleString('en-US')} - search to narrow. ` : '';
    const none = !hits.length ? 'Nothing matches. ' : '';
    $('iranSaid').textContent = none + more + (n
      ? `${n} taken out · goes through Relay from now on.`
      : '');
  }
  $('iranFind').addEventListener('input', paint);
  $('iranTab').addEventListener('click', (e) => {
    const b = e.target.closest('.seg__opt');
    if (!b) return;
    tab = b.dataset.tab;
    paint();
  });
  return {
    async opened() { await load(); paint(); },
  };
})();

/* Split tunnel: Programs and Sites are rows that open to their lists, and
   say under their names what is in them. */
function paintSplitSubs() {
  const n = (id) => [...$(id).children].filter((li) => li.dataset.value).length;
  const apps = n('splitApps');
  const sites = n('splitSites');
  $('splitAppsSub').textContent = apps
    ? `${apps} program${apps === 1 ? '' : 's'}` : 'none yet · add, or pick from what is running';
  $('splitSitesSub').textContent = sites
    ? `${sites} site${sites === 1 ? '' : 's'}` : 'none yet · digikala.com or 5.160.0.0/16';
}
for (const id of ['splitApps', 'splitSites']) {
  new MutationObserver(paintSplitSubs).observe($(id), { childList: true });
}
paintSplitSubs();

$('pick').addEventListener('click', openPicker);
$('pickerClose').addEventListener('click', () => shut($('picker')));
$('search').addEventListener('input', (e) => {
  state.cursor = 0;
  // The wash over the placeholder is only there to soften a hint. Once there
  // is something to read it would be softening that instead.
  $('searchMain').classList.toggle('is-typed', e.target.value.length > 0);
  drawList(e.target.value);
});
$('realIp').addEventListener('click', (e) => copyIp(e.currentTarget));
$('exitIp').addEventListener('click', (e) => copyIp(e.currentTarget));

$('logOpen').addEventListener('click', () => log.show());
$('logClose').addEventListener('click', () => log.hide());
// Esc closes a <dialog> without going through the button, and a poll left
// running against a sheet nobody is looking at is a request every two
// seconds for the rest of the afternoon.
$('log').addEventListener('close', () => log.hide());
$('logPair').addEventListener('click', (e) => {
  const opt = e.target.closest('.pair__opt');
  if (opt) log.pick(opt.dataset.by);
});

$('more').addEventListener('click', () => {
  const open = $('details').hidden;
  $('details').hidden = !open;
  $('more').setAttribute('aria-expanded', String(open));
});

// One listener on the list rather than one per row, so a re-render cannot
// leave a stale handler behind.
$('list').addEventListener('click', (e) => {
  // The star first, because it lives inside a row that would otherwise take
  // the click and connect somewhere.
  const test = e.target.closest('[data-test]');
  if (test) { e.stopPropagation(); startReach(test.dataset.test); return; }
  const star = e.target.closest('[data-star]');
  if (star) { e.stopPropagation(); toggleFavourite(star.dataset.star); return; }
  const hosts = e.target.closest('[data-exits]');
  if (hosts) {
    e.stopPropagation();
    toggleExits(hosts.dataset.exits, hosts.closest('.row'));
    return;
  }
  const open = e.target.closest('[data-expand]');
  if (open) {
    e.stopPropagation();
    toggleCities(open.dataset.expand);
    return;
  }
  // An exit row picks that one exit; the row that opens them is not a pick
  // at all and is handled where the opening is.
  const exit = e.target.closest('.exit');
  if (exit) { choose(exit.dataset.code); return; }
  const row = e.target.closest('.row');
  if (row) choose(row.dataset.code);
});

$('picker').addEventListener('keydown', (e) => {
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    state.cursor += e.key === 'ArrowDown' ? 1 : -1;
    markCursor();
  } else if (e.key === 'Enter') {
    e.preventDefault();
    const r = rows()[state.cursor];
    if (r) choose(r.dataset.code);
  }
});

// The hint is visible in the search field, so make it real: while the
// location sheet is open, / returns focus to search from anywhere in it.
window.addEventListener('keydown', (e) => {
  if (e.key === '/' && $('picker').open && e.target !== $('search')) {
    e.preventDefault();
    $('search').focus();
  }
});

$('settings').addEventListener('click', async () => {
  await refreshPrefs();
  // Back to the top level, unless something is still going in one of the
  // screens. The sheet used to reopen wherever it was last left, which for
  // anyone who uses the tunnel pane means never seeing the settings menu
  // again after the first visit - a visit that ended is not a place to put
  // somebody back into three levels deep. A sweep or a pin is the exception
  // and the reason the old behaviour existed: those run for minutes, and
  // looking in on one is most of why the sheet gets reopened while it runs.
  if (!state.sweep && !state.pinning) showScreen(null);
  $('prefs').showModal();
  // Once it is on screen and has a size, and once the sheet has finished
  // arriving. A closed dialog is display:none and measures zero, so a field
  // built before showModal would be one column wide however big the window
  // was - and built in the same frame as the open, two hundred spans laid
  // out cost the one frame of the one animation anybody watches. It is
  // built once and never rebuilt, so this is a beat on the first visit and
  // nothing on any after it.
  setTimeout(() => {
    fillFloor();
    $('prefs').dataset.floor = state.screen ? '0' : '1';
  }, 220);
  // After the sheet is up rather than before it. One shells out to PowerShell
  // to ask whether another VPN holds the default route and the other opens a
  // socket to the proxy; waiting on either to show a settings sheet would be
  // a second of nothing.
  refreshSweep();
  refreshPin(true);
});
$('prefsClose').addEventListener('click', () => shut($('prefs')));


/* The ways out, as a list under their button. Choosing one closes it; so
   does a click anywhere else, or Escape. */
function wayMenu(open) {
  $('wayWrap').hidden = !open;
  $('wayChip').setAttribute('aria-expanded', String(open));
  if (open) {
    document.addEventListener('pointerdown', wayOutside, true);
    const on = $('way').querySelector('.seg__opt[aria-pressed="true"]:not([hidden])')
      || $('way').querySelector('.seg__opt:not([hidden])');
    if (on) on.focus({ preventScroll: true });
  } else {
    document.removeEventListener('pointerdown', wayOutside, true);
  }
}
function wayOutside(e) {
  if (!$('wayWrap').contains(e.target) && !$('wayChip').contains(e.target)) wayMenu(false);
}
$('wayChip').addEventListener('click', () => wayMenu($('wayWrap').hidden));
$('wayWrap').addEventListener('keydown', (e) => {
  if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); wayMenu(false); $('wayChip').focus(); }
});
$('way').addEventListener('click', (e) => {
  if (e.target.closest('.seg__opt')) setTimeout(() => wayMenu(false), 120);
});
$('way').addEventListener('click', (e) => {
  const opt = e.target.closest('.seg__opt');
  if (opt && !opt.disabled) chooseWay(opt.dataset.way);
});


/* The picker is a Windows dialog and it is its own feedback while it is up.
   What these are for is the part after it closes - reading a folder of two
   thousand configs is not instant - and stopping a second picker being asked
   for behind the first. */
$('pinPick').addEventListener('click', async () => {
  busy($('pinPick'), true);
  const r = await window.pywebview.api.choosePinFolder();
  busy($('pinPick'), false);
  if (r && r.ok) { paintPinPlan(r); checkPinProxy(); }
  else if (r && r.error) said($('pinSaid'), r.error, 'bad');
});

$('pinOutPick').addEventListener('click', async () => {
  busy($('pinOutPick'), true);
  const r = await window.pywebview.api.choosePinOut();
  busy($('pinOutPick'), false);
  if (r && r.ok) { paintPinPlan(r); checkPinProxy(); }
  else if (r && r.error) said($('pinSaid'), r.error, 'bad');
});

$('pinRoute').addEventListener('click', async (e) => {
  const opt = e.target.closest('.seg__opt');
  if (!opt || state.pinning) return;
  // Moved before the round trip, so the switch answers the click rather than
  // the answer to it.
  $('pinRoute').dataset.route = opt.dataset.route;
  paintPinPlan(await window.pywebview.api.setPinRoute(opt.dataset.route));
  if (opt.dataset.route !== 'direct') checkPinProxy();
});

$('proxyUse').addEventListener('click', async (e) => {
  const opt = e.target.closest('.seg__opt');
  if (!opt || opt.disabled) return;
  $('proxyUse').dataset.use = opt.dataset.use;
  paintPinPlan(await window.pywebview.api.setPinRoute(
    null, null, null, null, opt.dataset.use));
});

$('pinPort').addEventListener('input', commitPinPort);
$('pinPort').addEventListener('change', commitPinPort);
$('pinPort').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('pinPort').blur(); }
});

async function commitPinMax() {
  const n = parseInt($('pinMax').value, 10);
  paintPinPlan(await window.pywebview.api.setPinRoute(
    null, null, Number.isFinite(n) ? n : 12));
}

$('pinMax').addEventListener('change', commitPinMax);

/* Same pair of chevrons as the sweep's, and the same reason for existing.
   Unlike that one there is no "all" here - one address per config is the
   floor, because a config with no address in it is not a config. */
function stepPinMax(by) {
  const field = $('pinMax');
  const now = parseInt(field.value, 10);
  const from = Number.isFinite(now) ? now : 4;
  field.value = String(Math.min(32, Math.max(1, from + by)));
  commitPinMax();
}

$('pinMaxUp').addEventListener('click', () => stepPinMax(1));
$('pinMaxDown').addEventListener('click', () => stepPinMax(-1));

$('pinTest').addEventListener('click', async () => {
  const on = $('pinTest').getAttribute('aria-checked') !== 'true';
  $('pinTest').setAttribute('aria-checked', String(on));
  paintPinPlan(await window.pywebview.api.setPinRoute(null, null, null, on));
});

$('pinUse').addEventListener('click', async (e) => {
  const chip = e.target.closest('.chip');
  if (!chip || chip.disabled) return;
  const r = await window.pywebview.api.usePinnedFolder(chip.dataset.folder);
  if (!r || !r.ok) {
    said($('pinSaid'), (r && r.error) || 'That folder could not be used.', 'bad');
    return;
  }
  await refreshPrefs();
  await refreshSweep();
  drawPinUse(chip.dataset.folder, r.count);
  setHint(`Now connecting through the ${r.count} pinned servers.`);
});

$('pinGo').addEventListener('click', async () => {
  if (state.pinning) {
    said($('pinSaid'), 'Stopping…');
    await window.pywebview.api.cancelPin();
    return;
  }
  proxyAskGone();
  const r = await window.pywebview.api.startPin();
  if (r.ok) return;
  if (r.kind === 'no-proxy') {
    said($('pinSaid'), '');
    proxyAsk($('pinSaid'), r.where, 'Pin',
      async () => {
        const d = await window.pywebview.api.startPin('direct');
        if (!d.ok) said($('pinSaid'), d.error, 'bad');
      },
      () => $('pinGo').click());
    return;
  }
  said($('pinSaid'), r.error, 'bad');
});

$('sweepPick').addEventListener('click', async () => {
  busy($('sweepPick'), true);
  const r = await window.pywebview.api.chooseSweepFolder();
  busy($('sweepPick'), false);
  if (r && r.ok) paintSweepPlan(r);
  else if (r && r.error) said($('sweepSaid'), r.error, 'bad');
});

// Saved on the way out of the field rather than on every keystroke, and read
// back cleaned - the sweep drops anything that is not a hostname without
// saying so, and a site silently never tested is worse than one refused out
// loud.
async function commitSites() {
  const r = await window.pywebview.api.saveSites($('sweepSites').value);
  if (!r || !r.ok) return;
  $('sweepSites').value = r.sites.join(', ');
  await refreshSweep($('sweepFolder').textContent);
  if (r.dropped && r.dropped.length) {
    said($('sweepSaid'),
         `Not a site name, so it will not be tested: ${r.dropped.join(', ')}`,
         'bad');
  }
}

$('sweepScope').addEventListener('click', async (e) => {
  const row = e.target.closest('.scope__row');
  if (!row || state.sweep) return;
  paintSweepPlan(await window.pywebview.api.setSweepScope(row.dataset.scope));
});

$('sweepRoute').addEventListener('click', async (e) => {
  const row = e.target.closest('.scope__row');
  if (!row || state.sweep) return;
  // Marked before the round trip so the click lands at once; the answer
  // brings the minutes and the blockers, which are what actually changed.
  for (const other of $('sweepRoute').querySelectorAll('.scope__row')) {
    other.setAttribute('aria-pressed', String(other === row));
  }
  paintSweepPlan(await window.pywebview.api.setSweepRoute(row.dataset.route));
});

$('sweepLords').addEventListener('click', async (e) => {
  const chip = e.target.closest('.chip');
  if (!chip || state.sweep) return;
  // Read off the chips rather than out of the last answer: the DOM is what
  // the person is looking at, and it is never behind.
  const picked = new Set(Array.from(
    $('sweepLords').querySelectorAll('.chip[aria-pressed="true"]'))
    .map((c) => c.dataset.lord));
  const lord = chip.dataset.lord;
  if (picked.has(lord)) picked.delete(lord); else picked.add(lord);
  // Marked before the round trip, so a click lands the moment it is made and
  // the answer only confirms it.
  chip.setAttribute('aria-pressed', String(picked.has(lord)));
  // Only the companies. The scope is the backend's to remember - resending it
  // from the last answer we were handed put it back to whatever it had been
  // whenever that answer was still in flight, which is exactly the moment
  // somebody clicks a second thing.
  paintSweepPlan(await window.pywebview.api.setSweepScope(
    null, Array.from(picked)));
});

async function commitFirst() {
  const n = parseInt($('sweepFirst').value, 10);
  paintSweepPlan(await window.pywebview.api.setSweepScope(
    null, null, Number.isFinite(n) && n > 0 ? n : 0));
}

$('sweepFirst').addEventListener('change', commitFirst);

/* The two chevrons. Empty means "all of them", so stepping up from empty
   starts at the whole selection rather than at one - nudging a cap you have
   not set should offer you the number you already have, not restart the
   count. Stepping down to zero clears it back to empty for the same reason. */
function stepFirst(by) {
  const field = $('sweepFirst');
  const now = parseInt(field.value, 10);
  const from = Number.isFinite(now) && now > 0
    ? now : ((state.plan && state.plan.count) || 0);
  const next = Math.max(0, from + by);
  field.value = next > 0 ? String(next) : '';
  commitFirst();
}

$('sweepFirstUp').addEventListener('click', () => stepFirst(1));
$('sweepFirstDown').addEventListener('click', () => stepFirst(-1));

$('lookUpOwners').addEventListener('click', async () => {
  const btn = $('lookUpOwners');
  // data-busy was set here and never cleared, so the tower in this button
  // flickered for the rest of the session after the first lookup. busy()
  // owns both ends of it now.
  busy(btn, true);
  said($('lordsSaid'), 'Asking who those addresses are rented from…', 'work');
  const r = await window.pywebview.api.lookUpOwners($('sweepFolder').textContent);
  busy(btn, false);
  if (!r || !r.ok) {
    said($('lordsSaid'), (r && r.error) || 'The lookup did not answer.', 'bad');
    return;
  }
  paintSweepPlan(r.plan);
  if (r.unknown) {
    said($('lordsSaid'),
         `Asked about ${r.asked}. ${r.unknown} still cannot be named — `
         + 'some addresses never resolve, and those are left out of any '
         + 'company you pick.');
  }
});

$('sweepSites').addEventListener('change', commitSites);
$('sweepSites').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('sweepSites').blur(); }
});

$('siteFolders').addEventListener('click', async (e) => {
  const chip = e.target.closest('.chip');
  if (!chip || chip.disabled) return;
  const r = await window.pywebview.api.useSiteFolder(chip.dataset.folder);
  if (!r || !r.ok) {
    said($('sweepSaid'), (r && r.error) || 'That folder could not be used.', 'bad');
    return;
  }
  await refreshPrefs();
  await refreshSweep();
  setHint(`Now connecting only through the ${r.count} servers that reached that site.`);
});

$('sweepGo').addEventListener('click', async () => {
  if (state.sweep) {
    said($('sweepSaid'), 'Stopping, and putting the tunnel back…');
    await window.pywebview.api.cancelSweep();
    return;
  }
  const folder = $('sweepFolder').textContent.trim();
  const r = await window.pywebview.api.startSweep(folder === '—' ? null : folder);
  if (!r.ok) said($('sweepSaid'), r.error, 'bad');
});

/* The switch moves first and Windows catches up, because a switch that waits
   for a registry write and a broadcast to every window on the machine before
   it moves is a switch that feels broken. What it did not do was ever look
   back: it flipped, fired, and believed itself whatever came back.

   So it moves on the press and holds the amber until the machine has
   answered - and if the answer is no, it slides back to where it was and
   says so. Half a second of a switch being optimistic is fine. A switch that
   is still lying a minute later is not. */
$('sysProxy').addEventListener('click', async () => {
  const sw = $('sysProxy');
  if (sw.dataset.busy === '1') return;
  const was = state.systemProxy;
  state.systemProxy = !was;
  sw.setAttribute('aria-checked', String(state.systemProxy));
  paintRouteWith();
  busy(sw, true);
  const r = await window.pywebview.api.setSystemProxy(state.systemProxy);
  busy(sw, false);
  if (r && r.ok === false) {
    state.systemProxy = was;
    sw.setAttribute('aria-checked', String(was));
    setHint(r.error || 'Windows would not take that.', true);
  }
  paintRouteWith();
});

/* change, not input, and not blur either. Every other port box in this sheet
   commits as you type because the worst it costs is a socket test; this one
   restarts a running proxy and re-points Windows, so it waits until you have
   finished saying what you meant. blur alongside change would send the same
   move twice, and the second answer would land on top of what the first
   said. */
$('listenPort').addEventListener('change', commitPort);
$('listenPort').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('listenPort').blur(); }
  if (e.key === 'Escape') { $('listenPort').value = String(state.port); $('listenPort').blur(); }
});

$('chooseFolder').addEventListener('click', async () => {
  busy($('chooseFolder'), true);
  const r = await window.pywebview.api.chooseFolder();
  // Held over refreshPrefs as well as over the picker. Reading a folder of
  // two thousand configs and repainting the sheet off it is most of what
  // this press costs, and it all happens after the dialog has gone.
  if (r && r.ok) await refreshPrefs();
  busy($('chooseFolder'), false);
  if (r && r.ok) setHint(`Now reading servers from ${r.folder}`);
  else if (r && r.error) setHint(r.error, true);
});

$('resetFolder').addEventListener('click', async () => {
  busy($('resetFolder'), true);
  await window.pywebview.api.resetFolder();
  await refreshPrefs();
  busy($('resetFolder'), false);
  setHint('Back to the servers that came with the app.');
});

initConnectionCore();
// Before boot, because it only rearranges markup that is already on the page
// and a settings sheet opened in the first second should already have it.
wireInfoButtons();
wireHelp();
wireFolds();
async function boot() {
  try {
    await bootSteps();
  } finally {
    // Whatever happened - a step that threw, Python not answering - the
    // window is not left as a header over nothing.
    ready();
  }
}

window.addEventListener('pywebviewready', boot);
if (window.pywebview && window.pywebview.api) boot();

/* Read by the automated check, which asserts on real hit-testing rather than
   on handlers existing - an earlier suite called .click() directly, which
   bypasses hit-testing and so passed happily on a window where every control
   was covered by an invisible panel. */
window.__probe = () => ({
  countries: state.countries.length,
  mode: state.mode,
  picked: state.picked,
  pickerOpen: $('picker').open,
  prefsOpen: $('prefs').open,
  systemProxy: state.systemProxy,
  port: state.port,
  hasCredentials: state.hasCredentials,
  sweeping: !!state.sweep,
  sweepScope: state.plan && state.plan.scope,
  sweepChosen: (state.plan && state.plan.chosen) || [],
  sweepCount: state.plan && state.plan.count,
  sweepMinutes: state.plan && state.plan.minutes,
  sweepCompanies: ((state.plan && state.plan.companies) || []).length,
  pinning: !!state.pinning,
  pinRoute: state.pinPlan && state.pinPlan.route,
  pinPort: state.pinPlan && state.pinPlan.port,
  pinTotal: state.pinPlan && state.pinPlan.total,
  pinMaxIps: state.pinPlan && state.pinPlan.maxIps,
  pinBlocked: ((state.pinPlan && state.pinPlan.blockers) || []).map((b) => b.kind),
  fluxLive: flux.live,
  logOpen: $('log').open,
  logBy: log.by,
  logRows: $('logList').querySelectorAll('.lrow').length,
  fluxDown: $('fluxDownSum').textContent,
  fluxUp: $('fluxUpSum').textContent,
  // Asserted on by the automated check: whatever else this page does, a
  // password must never be sitting in the DOM after it has been used. One
  // box now rather than two, which is most of why the panes were merged.
  passwordInDom: $('acctPass').value.length > 0,
});

/* ---------------------------------------------------------- Windscribe */

/* The one provider that cannot be a text box.

   Windscribe hands out a different credential per client type and only the
   browser extension's opens the proxy, so there is nothing to paste from a
   settings page - it has to be logged in for, and the login is behind a
   slider captcha.

   The captcha is drawn here from the two images the API sends. What the API
   wants back is where the piece was let go and the path the pointer took
   getting there, and both come from the actual drag: the trail is the half
   that is really being asked about, since where the slider stopped is easy
   and how a hand got there is not. Nothing in this file generates either. */

const ws = {
  token: null,        // the secure token this puzzle belongs to
  scale: 1,           // drawn width / natural width, to undo on the way out
  span: 0,            // how far the knob can travel, in rail pixels
  left: 0,            // where it is now, in rail pixels
  trailX: [],
  trailY: [],
  solved: false,
  sending: false,     // one submit at a time; the gesture can fire twice
  // Which puzzle is on screen: 'slider', 'ascii', or null when Windscribe
  // asked for none - and then the answer sent is empty, as their own client
  // sends it, rather than the 0 an untouched slider would read.
  kind: null,
  // Windscribe answered that this account has two-factor on. The name and
  // password are still held on the Python side; the next sign-in is a new
  // token with the code in it.
  need2fa: false,
};

const WS_TRAIL_MAX = 50;

function wsHideCaptcha() {
  const dlg = $('wsCapDlg');
  shut(dlg);
  $('wsCapAnswerWrap').hidden = true;
  $('wsCapSend').hidden = true;
  $('wsCapAnswer').value = '';
  $('wsCapTwoWrap').hidden = true;
  said($('wsCapErr'), '');
  ws.token = null;
  ws.kind = null;
  ws.solved = false;
  ws.sending = false;
  ws.trailX = [];
  ws.trailY = [];
}

/* The two-factor code, from wherever it was typed last: the puzzle's own
   field when it is showing - typed there it is seconds old when the piece is
   let go, where one typed before the puzzle may have rolled over - else the
   sign-in form's. Spaces out, because authenticator apps show "123 456". */
function wsTwoCode() {
  const raw = $('wsCapTwoWrap').hidden ? $('acctTwo').value : $('wsCapTwo').value;
  const code = raw.replace(/\s+/g, '');
  $('acctTwo').value = code;
  return code;
}

function wsShowCaptcha(captcha) {
  const ascii = $('wsCapAscii');
  const stage = $('wsCapStage');
  const rail = $('wsCapRail');

  ws.trailX = [];
  ws.trailY = [];
  ws.left = 0;
  ws.span = 0;
  ws.solved = false;
  ws.sending = false;
  ws.kind = captcha.kind === 'ascii' ? 'ascii' : 'slider';
  said($('wsCapErr'), '');
  // The code rides on the same request as the puzzle's answer, so it is
  // asked for here, beside the puzzle, whenever the account wants one.
  const two = ws.need2fa || !!$('acctTwo').value.trim();
  $('wsCapTwoWrap').hidden = !two;
  $('wsCapTwo').value = $('acctTwo').value.trim();

  if (captcha.kind === 'ascii') {
    // No image to place, so no slider either - the answer is read off the
    // drawing and typed, and typing has no moment that means "done". That
    // kind, and only that kind, needs a button.
    ascii.hidden = false;
    ascii.textContent = captcha.art || '';
    stage.hidden = true;
    rail.hidden = true;
    $('wsCapAnswerWrap').hidden = false;
    $('wsCapAnswer').value = '';
    $('wsCapSend').hidden = false;
    said($('wsCapSaid'), 'Type what the drawing says.');
    wsOpenCaptcha();
    $('wsCapAnswer').focus();
    return;
  }

  ascii.hidden = true;
  $('wsCapAnswerWrap').hidden = true;
  $('wsCapSend').hidden = true;
  stage.hidden = false;
  rail.hidden = false;
  said($('wsCapSaid'), two
    ? 'Type the code showing in your authenticator app, then drag the piece into the gap and let go.'
    : 'Drag the piece into the gap, then let go.');

  const bg = $('wsCapBg');
  const pc = $('wsCapPc');
  $('wsCapKnob').style.transform = 'translateX(0px)';
  pc.style.transform = 'translateX(0px)';

  const fit = () => {
    // The solution is measured in the background's own pixels, so the ratio
    // between that and the width it is actually drawn at is the only thing
    // standing between a correct drag and a rejected one. Recomputed rather
    // than assumed, because the dialog animates open.
    const drawn = stage.getBoundingClientRect().width;
    if (!drawn) return;                 // not laid out yet; nothing to measure
    ws.scale = drawn / (bg.naturalWidth || drawn);
    pc.style.top = Math.round((captcha.top || 0) * ws.scale) + 'px';
    if (pc.naturalWidth) {
      const wide = Math.round(pc.naturalWidth * ws.scale);
      pc.style.width = wide + 'px';
      // Held rather than measured again mid-drag. Taken live, this is the
      // one number that can quietly be wrong: before the piece has decoded
      // its width reads 0, and a span measured against the stage alone lets
      // the piece be dragged off the end - while a stage that is not laid
      // out yet reads 0 the other way and pins every drag at zero, which
      // looks exactly like a broken puzzle.
      ws.span = Math.max(0, drawn - wide);
    }
  };
  // Both images matter to the fit and they land in whichever order they
  // decode in - the piece's own width is what the drag is clamped against,
  // so a fit that ran before it arrived would leave the span unset.
  bg.onload = fit;
  pc.onload = fit;
  bg.src = 'data:image/png;base64,' + (captcha.background || '');
  pc.src = 'data:image/png;base64,' + (captcha.slider || '');

  wsOpenCaptcha();
  // The dialog has to be open before the stage has a width, and the images
  // may already have decoded by then - in which case neither onload will
  // fire again and nothing would ever set the span.
  requestAnimationFrame(fit);
}

function wsOpenCaptcha() {
  const dlg = $('wsCapDlg');
  if (!dlg.open) dlg.showModal();
}

/* The piece is the handle, and the rail below only reports where it got to.

   That split is not a style decision - it is what the trail means. The x
   values sent are the *piece's* position, clamped, not wherever the pointer
   happened to be, and the y values are measured from the top of the picture.
   Dragging the rail instead would produce numbers in the rail's coordinates,
   which are a different width and a different origin, and the puzzle would
   be refused with nothing on screen to explain why. */
(function wsDrag() {
  const stage = $('wsCapStage');
  const pc = $('wsCapPc');
  const rail = $('wsCapRail');
  if (!stage || !pc) return;
  let held = false;
  let grabbed = 0;

  const move = (e) => {
    if (!held) return;
    const box = stage.getBoundingClientRect();
    // A stage with no width is one that is not on screen, and every number
    // taken from it would be a lie recorded into the trail.
    if (!box.width) return;
    const span = ws.span || Math.max(0, box.width - pc.offsetWidth);
    ws.left = Math.max(0, Math.min(span, e.clientX - box.left - grabbed));
    pc.style.transform = 'translateX(' + ws.left + 'px)';
    $('wsCapKnob').style.transform = 'translateX(' + ws.left + 'px)';
    // Where the piece is, and how high the hand was holding it - both as
    // whole numbers, both relative to the picture.
    ws.trailX.push(Math.round(ws.left));
    ws.trailY.push(Math.round(e.clientY - box.top));
    // The last fifty are what gets sent, so that a long drag arrives as its
    // ending rather than its beginning.
    if (ws.trailX.length > WS_TRAIL_MAX) { ws.trailX.shift(); ws.trailY.shift(); }
  };

  const up = () => {
    if (!held) return;
    held = false;
    stage.classList.remove('is-held');
    ws.solved = true;
    // Letting go IS the answer. Waiting for a second press on a button
    // somewhere else was the whole of "I dropped it in the gap and nothing
    // happened" - and while it waited, the token quietly went stale.
    wsSubmit();
  };

  /* Either handle starts the same drag.

     The piece is the obvious one. The rail is there because a bar with a
     knob on it reads as draggable whatever the instructions say, and a
     control that looks draggable and is not is a control that appears
     broken. Both write the same ws.left in the same coordinate space, so
     what gets sent does not depend on which one was used - and the rail's
     grab offset is taken against the *stage*, not against the rail, for
     exactly that reason. */
  const begin = (handle) => (e) => {
    if (ws.sending) return;
    const box = stage.getBoundingClientRect();
    grabbed = e.clientX - box.left - ws.left;
    held = true;
    // Cleared here rather than carried over: a second attempt at the same
    // puzzle would otherwise send the first attempt's path in front of it.
    ws.trailX = [];
    ws.trailY = [];
    stage.classList.add('is-held');
    // Captured, so a drag that leaves the handle - which every drag does,
    // the pointer runs ahead of it - keeps arriving. Guarded because it
    // throws for a pointer the browser is not already tracking, and an
    // exception here would end the gesture on its first move.
    try { handle.setPointerCapture(e.pointerId); } catch (_) { /* not fatal */ }
    e.preventDefault();
  };

  for (const handle of [pc, rail]) {
    if (!handle) continue;
    handle.addEventListener('pointerdown', begin(handle));
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', up);
    handle.addEventListener('pointercancel', up);
  }
})();

/* What the API is told the answer is: the piece's travel converted back out
   of drawn pixels into the background's own, which is the space the puzzle
   was cut in. */
function wsSolution() {
  return Math.round(ws.left / (ws.scale || 1));
}

/* -- sending it ---------------------------------------------------------- */

/* The second half of the sign-in, run by the gesture rather than by a click.
   The name and password are not passed from here: they stayed on the Python
   side when the puzzle was fetched, so they cross the bridge once. */
async function wsSubmit() {
  if (ws.sending || !ws.token) return;
  const code = wsTwoCode();
  if (ws.need2fa && !code) {
    // Nothing has been sent, so the token is still good: say what is
    // missing and put the piece back, rather than spend the token on a
    // login Windscribe would refuse for the same reason again.
    const where = $('wsCapDlg').open ? $('wsCapErr') : $('acctNewSaid');
    said(where, 'Type the two-factor code first.', 'bad');
    ws.left = 0;
    $('wsCapPc').style.transform = 'translateX(0px)';
    $('wsCapKnob').style.transform = 'translateX(0px)';
    if ($('wsCapDlg').open) $('wsCapTwo').focus(); else $('acctTwo').focus();
    acctBusy(false);
    busy($('acctSave'), false);
    return;
  }
  ws.sending = true;
  said($('wsCapSaid'), 'Checking...');
  said($('wsCapErr'), '');

  const r = await window.pywebview.api.windscribeFinish(
    ws.token,
    // The drawn puzzle answers with where it was let go; the text one with
    // what was typed; no puzzle at all with nothing.
    ws.kind === 'ascii' ? $('wsCapAnswer').value.trim()
      : ws.kind === 'slider' ? wsSolution() : '',
    ws.trailX, ws.trailY, code);

  if (!r.ok && r.need2fa) {
    // The password was right; two-factor is what Windscribe wants. The
    // sign-in stays open on the Python side, and Continue starts it again
    // with the code - a new token, and a new puzzle if they ask for one.
    wsHideCaptcha();
    acctAsk2fa(r);
    return;
  }

  if (!r.ok) {
    // The token and the puzzle are both spent now, whatever went wrong -
    // reusing either gets a fresh rejection that looks like a wrong password.
    // So the dialog closes and the pane says what happened, with the reason
    // where the rest of the sign-in's answers appear.
    wsHideCaptcha();
    acctNo2fa();
    said($('acctNewSaid'), r.why ? r.error + ' (' + r.why + ')' : r.error, 'bad');
    // Deliberately not retried on its own. note.md records an account
    // blocked after about seventy security alerts, and the way to get there
    // is something that tries again without being asked.
    acctBusy(false);
    busy($('acctSave'), false);
    await acctRefresh();
    return;
  }

  wsHideCaptcha();
  ws.need2fa = false;
  acctBusy(false);
  acctShowForm(false);
  if (r.credentials) {
    // Free or Pro decides which servers it is given, so it is said here:
    // "Free · 1.2 of 10 GB used", and the whole sentence when the month is
    // already used up - signed in is not the same as able to connect.
    said($('acctSaid'), 'Signed in as ' + r.username
      + (r.usage ? ' (' + r.usage + ')' : '') + '. The proxy credential '
      + 'is on file' + (r.remembered ? ' and the password is remembered' : '')
      + '.' + (r.limit ? ' ' + r.limit : ''), r.limit ? 'bad' : 'good');
    if (r.limit) setHint(r.limit, true);
    prepareServers('windscribe');
  } else {
    said($('acctSaid'), 'Signed in as ' + r.username + ', but the proxy '
      + 'credential did not come back: ' + r.error, 'bad');
  }
  await acctRefresh();
  // The roster is not the only thing this changed. Surfshark's half of the
  // sheet has always done both - accountAdd calls acctRefresh and
  // refreshPrefs - and this one only ever did the first, so "Connect
  // through" went on saying "no Windscribe account" underneath a roster that
  // had just signed in to Windscribe.
  await refreshPrefs();
}

$('wsCapSend').addEventListener('click', wsSubmit);

$('wsCapClose').addEventListener('click', () => {
  wsHideCaptcha();
  acctBusy(false);
  said($('acctNewSaid'), 'Sign-in stopped. Nothing was sent.');
});

// Escape closes a <dialog> on its own; this keeps the rest of the state in
// step with that rather than leaving a spent token behind.
$('wsCapDlg').addEventListener('close', () => {
  if (ws.sending) return;
  ws.token = null;
  ws.solved = false;
  acctBusy(false);
});

/* -- signing in ---------------------------------------------------------- */


/* ----------------------------------------------------------- the folds */

/* One open at a time, and shutting the open one is a click on its own cap.

   Not <details>: the four of them have to answer to each other, and the
   answer on a shut one is written by whatever last drew the list inside it -
   both of which are this file's business rather than the element's. */
function wireFolds() {
  const all = document.querySelectorAll('.fold');
  for (const fold of all) {
    const cap = fold.querySelector('.fold__cap');
    if (!cap) continue;
    cap.addEventListener('click', () => {
      const wasOpen = fold.hasAttribute('data-open');
      for (const other of all) {
        other.removeAttribute('data-open');
        const c = other.querySelector('.fold__cap');
        if (c) c.setAttribute('aria-expanded', 'false');
      }
      if (!wasOpen) {
        fold.setAttribute('data-open', '');
        cap.setAttribute('aria-expanded', 'true');
        // The last of the four sits a finger above the bottom of the sheet,
        // and everything it opens opens below itself. Without this, opening
        // the sites fold puts the field you asked for off the screen.
        fold.scrollIntoView({block: 'nearest', behavior: 'smooth'});
      }
    });
  }
}

/* What a shut fold says. `now` is the answer and `side` is the number that
   answer costs - kept apart because they line up in different columns, and a
   sentence with the number inside it would not. */
function foldSays(id, now, side) {
  const a = $(id + 'Now');
  const b = $(id + 'Side');
  if (a) a.textContent = now || '\u2014';
  if (b) b.textContent = side == null ? '' : String(side);
}

/* Read off the list rather than off the plan: the row that is pressed is
   what the person is looking at, and the click handlers mark it before the
   round trip so it is never the one that is behind. */
function foldFromList(id, listId) {
  const row = $(listId).querySelector('.scope__row[aria-pressed="true"]');
  if (!row) return foldSays(id, null, null);
  const count = row.querySelector('.scope__count');
  foldSays(id, row.querySelector('.scope__name').textContent,
           count && count.textContent !== '\u2014' ? count.textContent : null);
}

function drawFolds(plan) {
  foldFromList('route', 'sweepRoute');
  foldFromList('scope', 'sweepScope');

  const companies = plan.companies || [];
  const chosen = plan.chosen || [];
  // None picked is not "none" - it is every one of them, which is a
  // different sentence and the opposite run.
  if (!companies.length) {
    foldSays('lords', 'nothing looked up yet', null);
  } else if (!chosen.length) {
    foldSays('lords', 'every company', companies.length);
  } else if (chosen.length === 1) {
    const one = companies.find((c) => c.name === chosen[0]);
    foldSays('lords', (one && one.owner) || chosen[0], one ? one.count : null);
  } else {
    foldSays('lords', `${chosen.length} companies`,
             companies.filter((c) => chosen.includes(c.name))
               .reduce((n, c) => n + (c.count || 0), 0));
  }

  const sites = plan.sites || [];
  foldSays('sites', sites.length ? sites.join(', ') : 'none, just the exits',
           sites.length || null);
}

/* ------------------------------------------------------------ the whys */

/* Every pane used to open with a paragraph explaining itself. Seven of them
   in a row turned a settings sheet into a page of documentation, where the
   control you came for was three sentences down and the six you did not come
   for were between you and it.

   The paragraphs are not deleted - they are the reason each setting is worth
   having, and losing them would be losing the argument. They move into the
   title, one hover away.

   Only descriptions move. The ones marked --tight are corrections about the
   control beside them ("being blocked is mostly a property of the address"),
   and those belong where they are: read at the moment they apply, not looked
   up. So is a .tip - it is boxed rather than hidden precisely because nobody
   hovers an (i) to find out something they do not know they need. */
/* Every help note in the app lives behind an (i), not on the page. A note
   marked .help goes into the bubble of the (i) beside the element its
   data-help-at names - one (i) per place, however many notes - or, with
   nothing named, behind a small "(i) About this" of its own where it stood.
   Moved, not copied: notes the page rewrites keep their ids. */
function infoButton(label) {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = label ? 'info info--inline' : 'info';
  btn.setAttribute('aria-label', label || 'Why this is here');
  btn.append(icon('#i-info', 'ico'));
  if (label) {
    const word = document.createElement('span');
    word.className = 'info__word';
    word.textContent = label;
    btn.append(word);
  }
  const bubble = document.createElement('span');
  bubble.className = 'info__bubble';
  bubble.setAttribute('role', 'tooltip');
  btn.append(bubble);
  btn.addEventListener('pointerenter', () => {
    btn.classList.remove('info--right');
    const box = bubble.getBoundingClientRect();
    if (box.right > window.innerWidth - 8) btn.classList.add('info--right');
  });
  return { btn, bubble };
}

/* Where a bubble opens: centred on its (i) when it fits, slid along to stay
   inside the window when it does not, and above the (i) near the bottom. */
function placeBubble(btn) {
  const bub = btn.querySelector(':scope > .info__bubble');
  if (!bub) return;
  bub.style.transform = 'none';
  bub.style.right = 'auto';
  bub.style.left = '0px';
  bub.style.top = '';
  bub.style.bottom = '';
  const br = btn.getBoundingClientRect();
  const w = bub.offsetWidth;
  const h = bub.offsetHeight;
  const left = Math.min(Math.max(br.left + br.width / 2 - w / 2, 8), window.innerWidth - 8 - w);
  bub.style.left = `${Math.round(left - br.left)}px`;
  if (br.bottom + 7 + h > window.innerHeight - 8 && br.top - 7 - h > 8) {
    bub.style.top = 'auto';
    bub.style.bottom = 'calc(100% + 7px)';
  }
}
for (const kind of ['pointerover', 'focusin']) {
  document.addEventListener(kind, (e) => {
    const btn = e.target.closest && e.target.closest('.info');
    if (btn) placeBubble(btn);
  });
}

function wireHelp() {
  for (const el of document.querySelectorAll('.help')) {
    const at = el.dataset.helpAt ? $(el.dataset.helpAt) : null;
    let btn = at ? at.querySelector(':scope > .info') : null;
    if (!btn) {
      const made = infoButton(at ? '' : (el.dataset.helpLabel || 'About this'));
      btn = made.btn;
      if (at) at.append(btn);
      else el.before(btn);
    }
    btn.querySelector('.info__bubble').append(el);
  }
}

function wireInfoButtons() {
  const whys = document.querySelectorAll(
    '.pane__why:not(.pane__why--tight)');
  for (const why of whys) {
    // A step inside a pane explains itself the same way a pane does, and the
    // line it belongs on is the step's caption rather than the pane's title
    // three inches above it. Nearest host wins.
    const step = why.closest('.step');
    const host = step || why.closest('.pane');
    const title = host && host.querySelector(step ? '.step__cap' : '.pane__title');
    if (!title) continue;

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'info';
    btn.setAttribute('aria-label', 'Why this is here');
    const icon = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    icon.setAttribute('class', 'ico');
    icon.setAttribute('aria-hidden', 'true');
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#i-info');
    icon.appendChild(use);
    const bubble = document.createElement('span');
    bubble.className = 'info__bubble';
    bubble.setAttribute('role', 'tooltip');
    // The paragraph itself, moved - not its markup, copied.
    //
    // Copying left the original to be deleted, and one of these is written
    // to after the page has booted: #sweepWhy says a different thing for
    // each of the three routes, and drawRoute sets it every time the route
    // changes. Against a deleted element that threw, and the throw was
    // inside drawRoute, so paintSweepPlan gave up halfway down the Servers
    // screen every time - the same shape of failure as the one written up
    // above shut(), and just as invisible.
    //
    // Moving it keeps the id, the markup and anything holding a reference,
    // and there is nothing left behind to go stale.
    bubble.appendChild(why);
    btn.append(icon, bubble);

    /* Inside the title, not after it.
       Two kinds of pane hold these. In one the title is a flex item and a
       button after it lands beside it; in the other the title is a block in
       a column, and a button after a block starts a line of its own - so
       the (i) sat under the heading, 2px left of everything, in every pane
       laid out that way. Inside the heading it is part of the line in both,
       which is what "moved into the title" was supposed to mean. */
    title.append(btn);

    // A bubble centred on a button two pixels from the right edge hangs off
    // the window. Measured on first hover rather than guessed at, because
    // where the button lands depends on how long the title is.
    btn.addEventListener('pointerenter', () => {
      btn.classList.remove('info--right');
      const box = bubble.getBoundingClientRect();
      if (box.right > window.innerWidth - 8) btn.classList.add('info--right');
    }, { once: false });
  }
}

/* ------------------------------------------------------------- accounts */

/* One roster for both providers. They were two panes doing the same job -
   "which account is this app using" - and being two is what made holding
   one of each look like the natural state of things rather than a limit.

   What genuinely differs is only how an account is proved: Surfshark hands
   out a service credential you can paste, Windscribe issues one per client
   and has to be signed in to. So that is the only place the form differs. */

const acct = {
  provider: 'surfshark',   // which one the add-form is currently for
  rows: [],
};

function acctBusy(on) {
  for (const id of ['acctSave', 'acctCancel', 'acctUser',
                    'acctPass', 'acctTwo', 'acctLabel', 'wsRefresh',
                    'useSurfsharkDo', 'useWindscribeDo', 'useNordvpnDo', 'useFirefoxDo']) {
    const el = $(id);
    if (el) el.disabled = on;
  }
  for (const b of document.querySelectorAll('.prov__accts button')) {
    b.disabled = on;
  }
}

function acctPaint() {
  // Each provider's accounts live in that provider's card.
  const lists = {};
  for (const box of document.querySelectorAll('.prov__accts')) {
    box.textContent = '';
    lists[box.dataset.for] = box;
  }

  for (const row of acct.rows) {
    const list = lists[row.provider];
    if (!list) continue;
    const el = document.createElement('div');
    el.className = 'acct__row';
    el.dataset.provider = row.provider;
    el.dataset.active = row.active ? '1' : '0';
    el.dataset.ready = row.signedIn ? '1' : '0';

    // An initial in a circle rather than the provider's name in a pill:
    // the card the row sits in already says which provider it is.
    const tag = document.createElement('span');
    tag.className = 'acct__tag';
    tag.textContent = (row.label || row.username || '?').slice(0, 1).toUpperCase();

    const who = document.createElement('span');
    who.className = 'acct__who';
    const name = document.createElement('span');
    name.className = 'acct__name';
    name.textContent = row.label;
    const sub = document.createElement('span');
    sub.className = 'acct__sub';
    // What is true of it, in the order it matters: whether it is the one in
    // use, then whether it can be used without typing anything again.
    sub.textContent = [
      row.active ? null : 'spare',
      // "Free · 3.2 of 10 GB used" or "Pro": which server list the account
      // gets, and for a free one how much of the month is gone. Ahead of the
      // username, because a narrow row is cut from the end.
      row.provider === 'windscribe' ? (row.usage || null) : null,
      row.username && row.username !== row.label ? row.username : null,
      row.provider === 'windscribe' && row.signedIn && !row.usage ? 'signed in' : null,
      row.provider === 'nordvpn' && row.signedIn ? 'signed in' : null,
      row.provider === 'firefox' && row.signedIn ? 'signed in' : null,
      row.hasPassword ? 'password remembered' : null,
    ].filter(Boolean).join(' · ') || 'not set up';
    who.append(name, sub);
    // Past its allowance is the one thing about a Windscribe account worth
    // a line of its own: every server turns it away, and nothing here says
    // why except Windscribe.
    if (row.limit) {
      const out = document.createElement('span');
      out.className = 'acct__health';
      out.dataset.state = 'refused';
      out.textContent = row.plan && row.plan.premium
        ? 'Pro plan has run out' : row.plan && row.plan.status === 3
          ? 'Disabled by Windscribe' : 'Free data used up for this month';
      out.title = row.limit;
      who.append(out);
    }
    // What the servers last said about it, so a dead account shows here
    // rather than at the next Connect. Only a refusal is worth a line of its
    // own; "worked" goes in the tooltip.
    const health = row.health || {};
    if (health.state) {
      const when = health.at ? whenAgo(health.at) : '';
      // A limit line above already says why, and says it better.
      if (health.state === 'refused' && !row.limit) {
        const bad = document.createElement('span');
        bad.className = 'acct__health';
        bad.dataset.state = 'refused';
        bad.textContent = `Turned away by every server${when ? ` · ${when}` : ''}`;
        bad.title = 'Check the service username and password on the '
          + 'provider’s site; they change when you reset them there.';
        who.append(bad);
      } else if (health.state !== 'refused') {
        el.title = `Worked${when ? ` ${when}` : ''}`;
      }
    }

    const act = document.createElement('span');
    act.className = 'acct__act';
    if (row.active) {
      const inUse = document.createElement('span');
      inUse.className = 'pill acct__inuse';
      inUse.dataset.state = 'on';
      inUse.textContent = 'in use';
      act.appendChild(inUse);
    } else {
      const use = document.createElement('button');
      use.className = 'mini';
      use.type = 'button';
      use.textContent = 'Use';
      use.addEventListener('click', () => acctUse(row.id, use));
      act.appendChild(use);
    }
    // Remove asks once more, in place: the first press arms it, the second
    // removes, and leaving it alone for a few seconds disarms it.
    const drop = document.createElement('button');
    drop.className = 'xbtn acct__drop';
    drop.type = 'button';
    drop.setAttribute('aria-label', `Remove ${row.label}`);
    drop.append(icon('#i-x', 'ico'));
    drop.addEventListener('click', () => {
      if (drop.dataset.sure !== '1') {
        drop.dataset.sure = '1';
        drop.textContent = 'Remove?';
        setTimeout(() => {
          drop.dataset.sure = '0';
          drop.textContent = '';
          drop.append(icon('#i-x', 'ico'));
        }, 3000);
        return;
      }
      acctRemove(row.id, row.label, drop);
    });
    act.appendChild(drop);

    el.append(tag, who, act);
    list.appendChild(el);
  }

  for (const card of document.querySelectorAll('.prov')) {
    const key = card.dataset.provider;
    card.dataset.account = acctTaken(key) ? '1' : '0';
    card.querySelector('.prov__addword').textContent = acctTaken(key)
      ? 'Add another account' : 'Add an account';
    provWho(key);
  }
  if (state.screen === 'addprov') paintAddProv();

  // The pill counts what is usable, not what is listed - a roster entry with
  // nothing behind it is not an account this app can connect with.
  const usable = acct.rows.filter((r) => r.signedIn).length;
  const pill = $('acctPill');
  pill.dataset.state = usable ? 'on' : 'off';
  pill.textContent = usable
    ? `${usable} account${usable === 1 ? '' : 's'}` : 'no accounts';
  paintAcctHero();

  // The refresh icon lives in the Windscribe card now, and only means
  // anything while there is a Windscribe account for it to be about.
  // Surfshark has no counterpart: its credential never expires, so there was
  // never anything to refresh.
  const ws = acct.rows.find((r) => r.provider === 'windscribe' && r.active);
  $('wsRefresh').hidden = !ws;
  $('wsRefreshCard').hidden = !ws;
}

/* The number across the top of Accounts: how many providers have both an
   account and pinned servers, which is what it takes to connect through
   one. Painted from both halves - the roster and the providers' state -
   because either can change without the other. */
function paintAcctHero() {
  const per = state.provState || {};
  const keys = PROVIDER_KEYS;
  const ready = keys.filter((k) => (per[k] || {}).usable).length;
  $('acctReadyN').textContent = String(ready);
  $('acctOfN').textContent = String(keys.length);
  $('acctReadyN').closest('.accthero').dataset.ready = ready ? '1' : '0';
  const say = $('acctHeroSay');
  // The (i) button lives inside the title, so only the words are replaced.
  const words = say.firstChild && say.firstChild.nodeType === Node.TEXT_NODE
    ? say.firstChild : say.insertBefore(document.createTextNode(''), say.firstChild);
  words.textContent = ready ? 'providers ready to connect'
    : acct.rows.length ? 'ready yet - get the servers and pin them'
    : 'ready - add an account to connect';
  const bars = document.querySelectorAll('.accthero__bar i');
  bars.forEach((b, i) => { b.dataset.on = i < ready ? '1' : '0'; });
}

async function acctRefresh() {
  const r = await window.pywebview.api.accountsList();
  acct.rows = (r && r.accounts) || [];
  acctPaint();
  return acct.rows;
}

/* -- adding one -------------------------------------------------------- */

async function paintDemoAccounts() {
  const box = $('acctDemo');
  box.hidden = !state.demo;
  if (!state.demo) return;
  if (!state.demoAccounts) {
    const r = await window.pywebview.api.demoAccounts();
    state.demoAccounts = (r && r.accounts) || [];
  }
  const list = $('acctDemoList');
  list.textContent = '';
  for (const a of state.demoAccounts) {
    const taken = acct.rows.some((r) => r.provider === acct.provider
      && (r.username || '').toLowerCase() === a.user);
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'addacct__demobtn';
    b.disabled = taken;
    const name = document.createElement('b');
    name.textContent = a.label;
    const say = document.createElement('small');
    say.textContent = taken ? 'already added' : a.say;
    b.append(name, say);
    b.addEventListener('click', () => {
      $('acctUser').value = a.user;
      $('acctPass').value = 'demo';
      $('acctLabel').value = a.label;
      $('acctSave').click();
    });
    list.append(b);
  }
}

function acctShowForm(on) {
  const dlg = $('acctDlg');
  // Opened fresh or put away, a sign-in left waiting for its code is over.
  acctNo2fa();
  if (!on) {
    shut(dlg);
    return;
  }
  paintDemoAccounts();
  $('acctUser').value = '';
  $('acctPass').value = '';
  $('acctTwo').value = '';
  $('acctLabel').value = '';
  said($('acctNewSaid'), '');
  acctSetProvider(acct.provider);
  if (!dlg.open) dlg.showModal();
  $('acctUser').focus();
}

/* The account in use, before the provider row's own line. */
function provWho(key) {
  const count = $('use' + key[0].toUpperCase() + key.slice(1) + 'N');
  const says = count.dataset.says || count.textContent;
  const rows = acct.rows.filter((r) => r.provider === key);
  const row = rows.find((r) => r.active) || rows.find((r) => r.signedIn) || rows[0];
  const who = row && (row.label || row.username || '');
  // A dead account in use says so first, on the row people actually see -
  // the per-account line is one page further in.
  const spent = row && row.active && row.limit;
  const dead = spent || (row && row.active && row.health && row.health.state === 'refused');
  const plan = (row && row.plan) || {};
  count.textContent = (spent
    ? (plan.status === 3 ? 'Account disabled · ' : plan.premium ? 'Pro plan ran out · ' : 'Out of free data · ')
    : dead ? 'Account turned away · ' : '')
    + (who ? `${who} · ${says}` : says);
  if (dead) count.dataset.health = 'refused';
  else delete count.dataset.health;
}

function acctTaken(provider) {
  return acct.rows.some((r) => r.provider === provider);
}

const ACCT_HERO = {
  surfshark: {
    mark: '#i-ss',
    say: 'The service login from Surfshark’s manual-setup page, not your email.',
    user: 'Service username', hint: 'from the manual-setup page', go: 'Save account',
  },
  windscribe: {
    mark: '#i-ws',
    say: 'Your Windscribe login. A short puzzle comes next, asked once.',
    user: 'Username', hint: 'your Windscribe username', go: 'Continue to the puzzle',
  },
  // No fields of ours: the email and password go into NordVPN's own page,
  // opened in a window, and only its service credential comes back.
  nordvpn: {
    mark: '#i-nv',
    say: 'Sign in on NordVPN’s own page, in a window that opens next. Your password never passes through Relay.',
    user: 'Link from NordVPN', hint: 'nordvpn://login?…exchange_token=…', go: 'Sign in with NordVPN',
  },
  // Mozilla's own page, in a window: the email, password, captcha and any
  // code are typed there, and only a sign-in token comes back.
  firefox: {
    mark: '#i-ff',
    say: 'Sign in on Mozilla’s own page, in a window that opens next. Your password never passes through Relay. Free accounts get 50 GB a month, on web ports.',
    user: '', hint: '', go: 'Sign in with Firefox',
  },
};

function acctSetProvider(which) {
  acct.provider = which;
  const spec = ACCT_HERO[which];
  const name = PROVIDER_NAMES[which];
  $('acctDlgTitle').textContent = `Add a ${name} account`;
  $('acctHero').dataset.provider = which;
  $('acctHeroMark').setAttribute('href', spec.mark);
  $('acctHeroName').textContent = `Connect ${name}`;
  $('acctNewSay').textContent = spec.say;
  $('acctSafeTo').textContent = name;
  $('acctSave').textContent = spec.go;
  // Surfshark's is a service credential off a web page; Windscribe's is the
  // account you log in with. Saying which is the difference between pasting
  // the right thing and being refused with no idea why.
  $('acctUserCap').textContent = spec.user;
  $('acctUser').placeholder = spec.hint;
  // Two-factor is a login thing, and only one of these is a login.
  $('acctTwoWrap').hidden = which !== 'windscribe';
  // NordVPN takes its login on its own page. The link field comes back only
  // when the window could not be opened and the browser was used instead.
  nv.paste = false;
  // Firefox's has no link to fall back to, so its fields never come back.
  const onTheirPage = which === 'nordvpn' || which === 'firefox';
  $('acctUserWrap').hidden = onTheirPage;
  $('acctPassWrap').hidden = onTheirPage;
  $('acctSafeTo').closest('.addacct__safe').hidden = onTheirPage;
  said($('acctNewSaid'), '');
}

/* -- NordVPN ------------------------------------------------------------ */

const nv = { paste: false };

/* The window does the sign-in; this waits for it. */
async function nvSignIn() {
  const label = $('acctLabel').value.trim();
  if (nv.paste) {
    const link = $('acctUser').value.trim();
    if (!link) { said($('acctNewSaid'), 'Paste the link from NordVPN’s Continue button.', 'bad'); return; }
    busy($('acctSave'), true);
    acctBusy(true);
    said($('acctNewSaid'), 'Finishing…', 'work');
    const r = await window.pywebview.api.nordvpnFromLink(link);
    acctBusy(false);
    busy($('acctSave'), false);
    await nvDone(r);
    return;
  }
  busy($('acctSave'), true);
  acctBusy(true);
  said($('acctNewSaid'), 'Sign in in the NordVPN window. This waits for it.', 'work');
  let r;
  try {
    r = await window.pywebview.api.nordvpnSignIn(label);
  } catch (e) {
    r = { ok: false, error: `${e?.message || e}` };
  }
  acctBusy(false);
  busy($('acctSave'), false);
  if (r && r.paste) {
    // No window: NordVPN opened in the browser, and its Continue button's
    // link is what finishes it.
    nv.paste = true;
    $('acctUserWrap').hidden = false;
    $('acctUser').value = '';
    $('acctUser').focus();
    $('acctSave').textContent = 'Finish';
    said($('acctNewSaid'), r.error, 'bad');
    return;
  }
  await nvDone(r);
}

/* -- Firefox VPN --------------------------------------------------------- */

/* The same shape as Nord's, without the paste fallback: there is nothing to
   paste, so a window that cannot open is an error to read. */
async function ffSignIn() {
  const label = $('acctLabel').value.trim();
  busy($('acctSave'), true);
  acctBusy(true);
  said($('acctNewSaid'), 'Sign in in the Firefox window. This waits for it.', 'work');
  let r;
  try {
    r = await window.pywebview.api.firefoxSignIn(label);
  } catch (e) {
    r = { ok: false, error: `${e?.message || e}` };
  }
  acctBusy(false);
  busy($('acctSave'), false);
  await ffDone(r);
}

async function ffDone(r) {
  if (!r || !r.ok) {
    said($('acctNewSaid'), (r && r.error) || 'The sign-in did not finish.',
      r && r.cancelled ? '' : 'bad');
    return;
  }
  acctShowForm(false);
  said($('acctSaid'), r.spare ? `Added as a spare: ${r.label}.` : `Signed in and in use: ${r.label}.`, 'good');
  await acctRefresh();
  await refreshPrefs();
  prepareServers('firefox');
}

async function nvDone(r) {
  if (!r || !r.ok) {
    said($('acctNewSaid'), (r && r.error) || 'The sign-in did not finish.',
      r && r.cancelled ? '' : 'bad');
    return;
  }
  acctShowForm(false);
  said($('acctSaid'), r.spare ? `Added as a spare: ${r.label}.` : `Signed in and in use: ${r.label}.`, 'good');
  await acctRefresh();
  await refreshPrefs();
  prepareServers('nordvpn');
}


$('acctCancel').addEventListener('click', () => acctShowForm(false));
$('acctDlgClose').addEventListener('click', () => acctShowForm(false));

$('acctSave').addEventListener('click', async () => {
  if (acct.provider === 'nordvpn') {
    await nvSignIn();
    return;
  }
  if (acct.provider === 'firefox') {
    await ffSignIn();
    return;
  }
  // Waiting for a two-factor code: the password has already been sent and
  // cleared, so this is the second half of the same sign-in, not a new one.
  if (acct.provider === 'windscribe' && ws.need2fa) {
    await wsContinue2fa();
    return;
  }
  const user = $('acctUser').value.trim();
  const pass = $('acctPass').value;
  const label = $('acctLabel').value.trim();
  if (!user) { said($('acctNewSaid'), 'Enter the username.', 'bad'); return; }
  if (!pass) { said($('acctNewSaid'), 'Enter the password.', 'bad'); return; }

  busy($('acctSave'), true);
  acctBusy(true);
  if (acct.provider === 'surfshark') {
    said($('acctNewSaid'), 'Saving…', 'work');
    let r;
    try {
      r = await window.pywebview.api.accountAdd('surfshark', label, user, pass);
    } catch (e) {
      said($('acctNewSaid'), `Could not save the account: ${e?.message || e}`, 'bad');
      return;
    } finally {
      acctBusy(false);
      busy($('acctSave'), false);
    }
    if (!r.ok) { said($('acctNewSaid'), r.error, 'bad'); return; }
    $('acctPass').value = '';
    acctShowForm(false);
    said($('acctSaid'), r.spare ? `Added as a spare: ${r.label}.` : `Saved and in use: ${r.label}.`, 'good');
    await acctRefresh();
    await refreshPrefs();
    // An account is not yet something to connect with: get its servers and
    // pin them now, rather than wait for somebody to find the buttons.
    prepareServers('surfshark');
    return;
  }

  // Windscribe: the puzzle stands between here and an account.
  said($('acctNewSaid'), 'Asking Windscribe…', 'work');
  const r = await window.pywebview.api.accountAdd(
    'windscribe', label, user, pass);
  if (!r.ok) {
    acctBusy(false);
    busy($('acctSave'), false);
    said($('acctNewSaid'), r.error, 'bad');
    return;
  }
  $('acctPass').value = '';
  await wsBegun(r);
});

/* Half one has answered: a token, and a puzzle or none. */
async function wsBegun(r) {
  ws.token = r.token;
  if (r.captcha) {
    // The puzzle is the wait now, and it is a picture on the screen in front
    // of the person - so Save stops turning and stops claiming to be the
    // thing being waited on.
    busy($('acctSave'), false);
    wsShowCaptcha(r.captcha);
    said($('acctNewSaid'), 'Solve the puzzle to finish.');
  } else {
    // Windscribe asked for no puzzle this time, which it is allowed to do -
    // its own client goes straight on to the login then, and so does this.
    said($('acctNewSaid'), 'Signing in…', 'work');
    await wsSubmit();
    busy($('acctSave'), false);
  }
}

/* Windscribe said this account has two-factor on, or that the code sent had
   rolled over. The form asks for the code, and Save becomes the way on. */
function acctAsk2fa(r) {
  ws.need2fa = true;
  acctBusy(false);
  busy($('acctSave'), false);
  $('acctTwoWrap').hidden = false;
  $('acctTwo').value = '';
  $('acctSave').textContent = 'Continue with the code';
  said($('acctNewSaid'), r.error, r.bad2fa ? 'bad' : '');
  $('acctTwo').focus();
}

/* Back to an ordinary sign-in, the held one forgotten on both sides. */
function acctNo2fa() {
  if (!ws.need2fa) return;
  ws.need2fa = false;
  $('acctSave').textContent = ACCT_HERO.windscribe.go;
  try { window.pywebview.api.windscribeCancel(); } catch (_) { /* gone */ }
}

/* Continue, with the code typed: a fresh sign-in from the name and password
   still held on the Python side - one press, one attempt. */
async function wsContinue2fa() {
  const code = $('acctTwo').value.replace(/\s+/g, '');
  if (!code) {
    said($('acctNewSaid'), 'Type the code from your authenticator app.', 'bad');
    $('acctTwo').focus();
    return;
  }
  busy($('acctSave'), true);
  acctBusy(true);
  said($('acctNewSaid'), 'Asking Windscribe…', 'work');
  const r = await window.pywebview.api.windscribeRestart();
  if (!r.ok) {
    acctNo2fa();
    acctBusy(false);
    busy($('acctSave'), false);
    said($('acctNewSaid'), r.error, 'bad');
    return;
  }
  await wsBegun(r);
}

/* -- using and dropping ------------------------------------------------ */

async function acctUse(id, btn) {
  busy(btn, true);
  acctBusy(true);
  said($('acctSaid'), 'Switching…', 'work');
  const r = await window.pywebview.api.accountUse(id);
  acctBusy(false);
  busy(btn, false);
  if (!r.ok) { said($('acctSaid'), r.error, 'bad'); return; }
  said($('acctSaid'), `Now using ${r.label}.` + (r.limit ? ` ${r.limit}` : ''),
    r.limit ? 'bad' : 'good');
  await acctRefresh();
  await refreshPrefs();
  // A free account put in use over a Pro one's servers, or the other way
  // round: those servers turn it away, so its own list is fetched and pinned.
  if (r.refetch) prepareServers('windscribe');
}

async function acctRemove(id, label, btn) {
  busy(btn, true);
  acctBusy(true);
  const r = await window.pywebview.api.accountRemove(id);
  acctBusy(false);
  busy(btn, false);
  if (!r.ok) { said($('acctSaid'), r.error, 'bad'); return; }
  said($('acctSaid'), `Removed ${label}.`);
  await acctRefresh();
  await refreshPrefs();
}

/* -- fetching a fleet, per provider ------------------------------------ */

/* Surfshark publishes its cluster list, and every config it hands out is the
   same eighty lines with one name changed - so the folder somebody downloads
   by hand is a list this can ask for. Additive: what is already in the
   folder is left alone, because it may be theirs. */
/* One line each, where there were two paragraphs. What to do next is not
   said in words any more - the card says it, on the button, as the only
   thing there is to press. */
/* What a fetch's quick pin did (app/quickpin.py), after what the fetch did.
   A pin that could not get out is said, with the way round it: Pin servers
   is the PowerShell resolver, which finds its own route. */
function quickPinSaid(fetched, pin) {
  if (!pin) return [fetched, 'good'];
  if (!pin.ok) {
    return [`${fetched} Pinning them here failed: ${pin.error} Pin servers can still do it.`, 'bad'];
  }
  const got = pin.written
    ? `${pin.written} new address${pin.written === 1 ? '' : 'es'} pinned`
    : `every address was already pinned (${pin.kept})`;
  const miss = pin.unresolved && pin.unresolved.length
    ? `; ${pin.unresolved.length} would not resolve` : '';
  return [`${fetched} ${got}${miss}.`, 'good'];
}

async function fetchSurfshark(btn) {
  busy(btn, true);
  acctBusy(true);
  said($('provSaid'), 'Asking Surfshark, then pinning…', 'work');
  const r = await window.pywebview.api.surfsharkServers();
  acctBusy(false);
  busy(btn, false);
  if (!r.ok) { said($('provSaid'), r.error, 'bad'); return; }
  const [text, tone] = quickPinSaid(r.added
    ? `${r.added} new, ${r.total} in all.`
    : `All ${r.total} servers were already here.`, r.pin);
  said($('provSaid'), text, tone);
  await refreshPrefs();
}

/* How many addresses each Surfshark server is pinned to. One DoH answer
   gives two; more come from asking Google on behalf of other countries.
   Saved on change and read by the next Get servers, which adds and never
   takes away. */
const SS_PER_MAX = 10;

function paintSsPer() {
  const num = $('ssPerNum');
  if (!num) return;
  const now = state.ssPer || 2;
  if (document.activeElement !== num) num.value = String(now);
  $('ssPerUp').disabled = now >= SS_PER_MAX;
  $('ssPerDown').disabled = now <= 1;
  $('ssPerSay').textContent = now === 1 ? 'one address per server'
    : now <= 2 ? `${now} per server, from one lookup`
      : `${now} per server, asked from several countries`;
}

async function saveSsPer(want) {
  if (want === state.ssPer) { paintSsPer(); return; }
  let r = null;
  try {
    r = await window.pywebview.api.setSsPerHost(want);
  } catch (err) {
    r = null;
  }
  if (!r || !r.ok) {
    paintSsPer();
    said($('provSaid'), 'That could not be saved.', 'bad');
    return;
  }
  state.ssPer = r.ssPerHost;
  paintSsPer();
  const got = $('useSurfsharkGet');
  const have = got && got.dataset.step === 'update';
  said($('provSaid'), `Saved: ${state.ssPer} per server.`
    + (have ? ' Press Update servers to pin the extra ones.' : ''), 'good');
}

function stepSsPer(by) {
  const now = parseInt($('ssPerNum').value, 10);
  const from = Number.isFinite(now) ? now : (state.ssPer || 2);
  const next = Math.min(SS_PER_MAX, Math.max(1, from + by));
  $('ssPerNum').value = String(next);
  saveSsPer(next);
}

$('ssPerNum').addEventListener('change', () => {
  const n = parseInt($('ssPerNum').value, 10);
  saveSsPer(Number.isFinite(n) && n > 0 ? Math.min(SS_PER_MAX, n) : (state.ssPer || 2));
});
$('ssPerNum').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('ssPerNum').blur(); }
});
$('ssPerUp').addEventListener('click', () => stepSsPer(1));
$('ssPerDown').addEventListener('click', () => stepSsPer(-1));

/* How many of each city's NordVPN servers Get servers keeps. Nord lists about
   five thousand; the app used to keep three a city because timing signed in
   to every one. It no longer does (a TLS handshake each), so the number is
   the person's: any count, or every one. Saved on change; the folder follows
   at the next Update servers, so a stepper pressed ten times is not ten
   downloads. */
const NORD_PER_MAX = 500;

function paintNordPer() {
  const num = $('nordPerNum');
  if (!num) return;
  const now = state.nordPer === undefined ? 10 : state.nordPer;
  const all = now === 0;
  if (document.activeElement !== num) num.value = all ? '' : String(now);
  num.placeholder = all ? 'all' : '';
  num.disabled = all;
  $('nordPerUp').disabled = all;
  $('nordPerDown').disabled = all;
  $('nordPerAll').setAttribute('aria-checked', String(all));
  $('nordPerSay').textContent = all
    ? 'every server NordVPN lists in each city'
    : `the ${now} least loaded in each city`;
}

async function saveNordPer(want) {
  if (want === state.nordPer) { paintNordPer(); return; }
  let r = null;
  try {
    r = await window.pywebview.api.setNordPerCity(want);
  } catch (err) {
    r = null;
  }
  if (!r || !r.ok) {
    paintNordPer();
    said($('provSaid'), 'That could not be saved.', 'bad');
    return;
  }
  state.nordPer = r.nordPerCity;
  paintNordPer();
  const got = $('useNordvpnGet');
  const have = got && got.dataset.step === 'update';
  said($('provSaid'), `Saved: ${state.nordPer === 0 ? 'every server' : `${state.nordPer} per city`}.`
    + (have ? ' Press Update servers to apply it.' : ''), 'good');
}

function commitNordPer() {
  const n = parseInt($('nordPerNum').value, 10);
  saveNordPer(Number.isFinite(n) && n > 0 ? Math.min(NORD_PER_MAX, n) : (state.nordPer || 10));
}

function stepNordPer(by) {
  const now = parseInt($('nordPerNum').value, 10);
  const from = Number.isFinite(now) ? now : (state.nordPer || 10);
  const next = Math.min(NORD_PER_MAX, Math.max(1, from + by));
  $('nordPerNum').value = String(next);
  saveNordPer(next);
}

$('nordPerNum').addEventListener('change', commitNordPer);
$('nordPerNum').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('nordPerNum').blur(); }
});
$('nordPerUp').addEventListener('click', () => stepNordPer(1));
$('nordPerDown').addEventListener('click', () => stepNordPer(-1));
$('nordPerAll').addEventListener('click', () => {
  const all = $('nordPerAll').getAttribute('aria-checked') === 'true';
  // Off again: back to the number it was, or ten.
  saveNordPer(all ? (Number(state.nordPerWas) || 10) : 0);
  if (!all && state.nordPer) state.nordPerWas = state.nordPer;
});

async function fetchNordvpn(btn) {
  busy(btn, true);
  acctBusy(true);
  said($('provSaid'), 'Asking NordVPN…', 'work');
  const r = await window.pywebview.api.nordvpnServers();
  acctBusy(false);
  busy(btn, false);
  if (!r.ok) { said($('provSaid'), r.error, 'bad'); return; }
  // Written pinned: NordVPN's list carries the addresses, so there is no
  // second step after this one.
  said($('provSaid'), `${r.total} servers in ${r.cities} cities, ready to use`
    + (r.removed ? `; ${r.removed} that are not in this list were taken away` : '')
    + '.', 'good');
  await refreshPrefs();
}

async function fetchFirefox(btn) {
  busy(btn, true);
  acctBusy(true);
  said($('provSaid'), 'Asking Mozilla…', 'work');
  const r = await window.pywebview.api.firefoxServers();
  acctBusy(false);
  busy(btn, false);
  if (!r.ok) { said($('provSaid'), r.error, 'bad'); return; }
  // Written pinned, like Nord's: each name has one address, so there is no
  // second step. One server a country, and only the countries a free
  // account may use.
  said($('provSaid'), `${r.total} servers in ${r.countries} countries, ready to use`
    + (r.removed ? `; ${r.removed} that Mozilla no longer lists were taken away` : '')
    + (r.unresolved ? `; ${r.unresolved} whose name did not resolve here were left out` : '')
    + '.', 'good');
  await refreshPrefs();
}

async function fetchWindscribe(btn) {
  busy(btn, true);
  acctBusy(true);
  said($('provSaid'), 'Asking Windscribe, then pinning…', 'work');
  const r = await window.pywebview.api.windscribeServers();
  acctBusy(false);
  busy(btn, false);
  if (!r.ok) { said($('provSaid'), r.error, 'bad'); return; }
  const [text, tone] = quickPinSaid(`${r.written} fetched`
    + (r.tier === 'free' ? ' — the free servers, for a free account' : '')
    + (r.pruned ? `; ${r.pruned} that this account cannot use were taken away` : '')
    + '.', r.pin);
  said($('provSaid'), text, tone);
  // The card is what says what happens next, and it can only say it once it
  // has been told there are three hundred configs waiting to be pinned.
  await refreshPrefs();
  refreshPin(false);
}

/* -- what each card is for ---------------------------------------------- */

/* A provider is in exactly one of four states, and each has exactly one
   thing to do about it. That is the whole of this flow: the card says where
   it is, the button says the next step, and pressing it either does the step
   or puts you where the step is. Nothing else on the pane is required
   reading, which is the point - the paragraphs that used to carry this were
   read by nobody who needed them. */
const PROV_DO = {
  signin: { label: 'Add an account', lead: true },
  fetch: { label: 'Get servers', lead: true },
  pin: { label: 'Pin them', lead: true },
  update: { label: 'Update servers', lead: false },
};

function provStep(has) {
  if (!has.account) return 'signin';
  if (has.servers) return 'update';
  return has.waiting ? 'pin' : 'fetch';
}

function provSays(has) {
  if (!has.account) return 'not signed in';
  if (has.servers) return `${has.servers} exits pinned`;
  if (has.waiting) return `${has.waiting} to pin`;
  return 'no servers yet';
}

/* What the provider page's Pin row says while its run goes. */
function pinRowSays(text) {
  const key = state.pinRow;
  if (!key) return;
  const cap = key[0].toUpperCase() + key.slice(1);
  const say = $('use' + cap + 'PinSay');
  if (say) say.textContent = text;
  const row = $('use' + cap + 'Pin');
  if (row) {
    row.dataset.busy = state.pinning ? '1' : '0';
    row.disabled = false;
  }
}

async function provDo(key, step, btn) {
  if (step === 'signin') {
    acctSetProvider(key);
    acctShowForm(true);
    return;
  }
  if (step === 'fetch' || step === 'update') {
    await (key === 'windscribe' ? fetchWindscribe(btn)
      : key === 'nordvpn' ? fetchNordvpn(btn)
        : key === 'firefox' ? fetchFirefox(btn) : fetchSurfshark(btn));
    return;
  }
  // Pinned from here, with the way it looks names up taken from Settings ›
  // Servers. Pressed again while it runs, it stops.
  if (state.pinning) {
    await window.pywebview.api.cancelPin();
    return;
  }
  const r = await window.pywebview.api.pinForProvider(key);
  if (r && !r.ok) { said($('provSaid'), r.error, 'bad'); return; }
  said($('provSaid'), '');
  state.pinRow = key;
  state.pinDone = null;
  pinRowSays('Starting…');
  proxyAskGone();
  const started = await window.pywebview.api.startPin();
  if (!started || !started.ok) {
    if (started && started.kind === 'no-proxy') {
      pinRowSays('Proxy not reached');
      proxyAsk($('provSaid'), started.where, 'Pin',
        async () => {
          pinRowSays('Starting…');
          const d = await window.pywebview.api.startPin('direct');
          if (!d || !d.ok) {
            state.pinRow = null;
            said($('provSaid'), (d && d.error) || 'Pinning could not start.', 'bad');
            refreshPrefs();
          }
        },
        () => provDo(key, step, btn));
      return;
    }
    state.pinRow = null;
    said($('provSaid'), (started && started.error) || 'Pinning could not start.', 'bad');
    refreshPrefs();
  }
}

$('useOpts').addEventListener('click', (e) => {
  const btn = e.target.closest('.prov__do, .prov__act');
  if (!btn) return;
  provDo(btn.closest('.prov').dataset.provider, btn.dataset.step, btn);
});

$('wsRefresh').addEventListener('click', async (e) => {
  // Inside the card's <label>, same as the step button: without this, asking
  // for a credential would also tick the box behind it.
  e.preventDefault();
  e.stopPropagation();
  const btn = $('wsRefresh');
  busy(btn, true);
  acctBusy(true);
  said($('provSaid'), 'Asking for a fresh credential…', 'work');
  const r = await window.pywebview.api.windscribeRefresh();
  acctBusy(false);
  busy(btn, false);
  if (!r.ok) {
    said($('provSaid'), r.error + ' — sign in again to get a new one.', 'bad');
    return;
  }
  // The credential being good is not the account being able to connect:
  // a used-up free month refreshes perfectly and is refused everywhere.
  if (r.limit) {
    said($('provSaid'), r.limit, 'bad');
    setHint(r.limit, true);
  } else {
    said($('provSaid'), 'Still good' + (r.usage ? ` — ${r.usage}` : '') + '.', 'good');
  }
  await acctRefresh();
  // Gone free or gone Pro since the servers were fetched: the other list's.
  if (r.refetch) prepareServers('windscribe');
});

// The card's own refresh, in the list: the same ask as the one on the page.
$('wsRefreshCard').addEventListener('click', (e) => {
  e.stopPropagation();
  $('wsRefresh').click();
});

$('acctPeek').addEventListener('click', () => {
  const field = $('acctPass');
  const showing = field.type === 'text';
  field.type = showing ? 'password' : 'text';
  $('acctPeek').querySelector('use')
    .setAttribute('href', showing ? '#i-eye' : '#i-eye-off');
  $('acctPeek').setAttribute('aria-pressed', String(!showing));
  $('acctPeek').setAttribute('aria-label',
    showing ? 'Show the password' : 'Hide the password');
});

/* ------------------------------------------------ settings, as a stack */

/* Four screens behind a list, rather than four dropdowns in a scroll.

   The difference is what you are looking at when the sheet opens. Collapsed
   sections still put every heading, every chevron and the top of whichever
   one was left open in front of you at once; a list of four things is four
   things. And going back is a place to go back to, which an accordion never
   has - closing a section leaves you wherever the page had scrolled to.

   The screens are all in the DOM the whole time. They hold live controls
   with state in them - a sweep running, a pin part-done - and rebuilding
   one on the way in would throw that away. */

/* ---------------------------------------------------------------- the floor */

/* The settings menu is four rows and then two thirds of a window with nothing
   in it. There is nothing to put down there - a fifth row invented to fill
   the space would be worse than the space - so it gets a texture instead:
   katakana at the weight of a watermark, faded out long before it reaches the
   row above it, with a character lifting and going back down here and there.

   Sequential rather than random. The alphabet is 71 long and the grid is 13
   or 14 wide, and neither divides the other, so laying it down in order gives
   the diagonals of a sheet of graph paper that has been sheared - which is a
   pattern, and quiet. Random is not quiet: the eye finds the clumps in it
   immediately and reads them as something meaning something.

   Kana specifically, and not this app's own alphabet, because it has to be
   unreadable. Anything in the writing system of somebody using this window
   would be read, and something to read behind a menu is a thing to squint at
   rather than a floor. */
const FLOOR_KANA =
  'アイウエオカキクケコサシスセソタチツテトナニヌネノハヒフヘホマミムメモヤユヨラリルレロワヲン'
  + 'ガギグゲゴザジズゼゾダヂヅデドバビブベボパピプペポ';

const FLOOR_CELL = 26;   // matches grid-auto-rows and the minmax in the CSS

/* Measured, not guessed, and only ever grown. The window is resizable and
   the sheet is the whole of it, so the number of cells that fit is a runtime
   fact - and rebuilding the field on every open would restart every one of
   its animations mid-cycle, which is the one thing that would make it look
   like an effect rather than like a floor. */
function fillFloor() {
  const floor = $('prefsFloor');
  const box = floor.getBoundingClientRect();
  if (!box.width || !box.height) return;
  const cols = Math.max(1, Math.floor((box.width - 12) / FLOOR_CELL));
  const rows = Math.max(1, Math.ceil((box.height - 12) / FLOOR_CELL));
  const want = cols * rows;
  const have = floor.childElementCount;
  if (have >= want) return;

  const more = document.createDocumentFragment();
  for (let i = have; i < want; i++) {
    const cell = document.createElement('span');
    cell.textContent = FLOOR_KANA[i % FLOOR_KANA.length];
    more.appendChild(cell);
  }
  floor.appendChild(more);
}

/* A provider's page is the accounts screen showing that one provider. */
const PROV_PAGES = PROVIDER_KEYS;
function showScreen(slug) {
  const prov = PROV_PAGES.includes(slug) ? slug : null;
  const real = prov ? 'accounts' : slug;
  for (const s of document.querySelectorAll('.screen')) {
    s.hidden = s.dataset.screen !== real;
  }
  const found = document.querySelector(`.screen[data-screen="${real}"]`);
  const accts = document.querySelector('.screen[data-screen="accounts"]');
  if (prov) accts.dataset.prov = prov; else delete accts.dataset.prov;
  $('prefsMenu').hidden = !!found;
  $('prefsBack').hidden = !found;
  // The title says where you are, so that the one piece of chrome that
  // moves is not the only clue.
  const row = document.querySelector(`.menu__row[data-goto="${slug}"]`);
  $('prefsTitle').textContent = prov ? PROVIDER_NAMES[prov]
    : row ? row.querySelector('.menu__name').textContent
    : ((found && found.dataset.title) || 'Settings');
  if (found) found.scrollTop = 0;
  $('prefsBody').scrollTop = 0;
  state.screen = found ? slug : null;
  splitPane.hide();
  lanPane.screen(state.screen);
  exportPane.screen(state.screen);
  multiPane.screen(state.screen);
  if (state.screen === 'iran') iranPage.opened();
  if (state.screen === 'addprov') paintAddProv();
  if (state.screen === 'relay') { relayPaintScreen(); relayRefresh(); }
  // The floor belongs to the top level and nowhere else. Behind a screen
  // full of panes it would be texture under furniture; behind four rows and
  // a lot of nothing it is the reason the nothing has a bottom to it.
  $('prefs').dataset.floor = found ? '0' : '1';
  // The one note in here that is about something you did rather than about
  // something that is so - "pick at least one" - has no state to go stale
  // against, so paintUse cannot take it away. Leaving a screen ends the
  // visit it belonged to; it was still sitting there in red on the way back
  // in, describing a click from ten minutes ago.
  const note = $('useSaid');
  note.dataset.needs = '';
  said(note, '');
  said($('acctSaid'), '');
}

function showSettingsMenu() {
  showScreen(null);
}

/* One level up. A screen reached from inside another goes back to that one
   rather than to the menu: Other devices is opened from Connection. */
const SCREEN_PARENT = { surfshark: 'accounts', windscribe: 'accounts', nordvpn: 'accounts',
  firefox: 'accounts',
  addprov: 'accounts', apps: 'routing', sites: 'routing', iran: 'routing' };
function paintAddProv() {
  for (const key of PROVIDER_KEYS) {
    const n = acct.rows.filter((r) => r.provider === key).length;
    const pill = $('addProv' + key[0].toUpperCase() + key.slice(1));
    pill.textContent = n ? `${n} account${n === 1 ? '' : 's'}` : 'none';
    pill.dataset.state = n ? 'on' : 'off';
  }
}
function backOne() {
  showScreen(SCREEN_PARENT[state.screen] || null);
}


$('prefsMenu').addEventListener('click', (e) => {
  const row = e.target.closest('.menu__row');
  if (row) showScreen(row.dataset.goto);
});

$('prefsBack').addEventListener('click', backOne);

// Escape backs out one level rather than closing the whole sheet from three
// screens deep, which is the behaviour a stack implies.
$('prefs').addEventListener('cancel', (e) => {
  if (state.screen) {
    e.preventDefault();
    backOne();
  }
});

/* Escape puts a sheet away the same way its close button does.

   A <dialog> closes itself on Escape, on the frame, with none of the motion
   the button gets - so the same sheet left two different ways two different
   ways, and the quicker one felt like a mistake.

   Registered after the handler above on purpose. That one takes Escape when
   there is a screen open, to step back to the settings menu instead of
   leaving; defaultPrevented is how this knows to keep its hands off. */
for (const dlg of document.querySelectorAll('dialog.sheet')) {
  dlg.addEventListener('cancel', (e) => {
    if (e.defaultPrevented) return;
    e.preventDefault();
    shut(dlg);
  });
}

/* ------------------------------------------- which providers to use */

/* Separate from the roster on purpose. "Which accounts exist" and "which of
   them am I connecting through today" are different questions, and folding
   them together would mean the only way to stop using a provider was to sign
   out of it - which throws away the session that took a captcha to get. */

const PROVIDER_NAMES = { surfshark: 'Surfshark', windscribe: 'Windscribe', nordvpn: 'NordVPN',
  firefox: 'Firefox VPN' };

/* The mark that stands for each provider wherever one has to be named in the
   space of a character. An initial was doing this job, and an initial is a
   letter you have to have been told the meaning of: S and W beside a city
   name read as a column of letters, not as two companies. The marks are the
   ones already in the sprite, monochrome, so they take the colour the tag is
   already given for how that provider is doing there. */
const PROVIDER_MARK = { surfshark: '#i-ss', windscribe: '#i-ws', nordvpn: '#i-nv', firefox: '#i-ff' };

function providerMark(key, className) {
  const href = PROVIDER_MARK[key];
  if (href) return icon(href, className || 'ico row__mark');
  // Anything this app has not been taught yet keeps the old initial, which
  // is better than a blank box in a column that is meant to line up.
  const el = document.createElement('span');
  el.textContent = (key || '?').slice(0, 1).toUpperCase();
  return el;
}

function paintUse(info) {
  const per = (info && info.providerState) || {};
  const usable = Object.keys(per).filter((k) => per[k].usable);
  const chosen = (info && info.providers) || usable;
  state.providers = chosen;
  state.provState = per;

  for (const key of PROVIDER_KEYS) {
    const cap = key[0].toUpperCase() + key.slice(1);
    const box = $('use' + cap);
    const count = $('use' + cap + 'N');
    const has = per[key]
      || { servers: 0, account: false, waiting: 0, usable: false };
    box.checked = has.usable && chosen.includes(key);
    // A tick that can be put in a box that then refuses is worse than a box
    // that says why it is empty.
    box.disabled = !has.usable;
    const card = box.closest('.prov');
    card.dataset.empty = has.usable ? '0' : '1';
    // The card draws itself off this rather than off the hidden input, so
    // there is one attribute to look at when the two disagree.
    card.dataset.on = box.checked ? '1' : '0';
    // Where it is, in three words. "None pinned" was true of a provider with
    // nothing fetched and of one with three hundred configs waiting to be
    // pinned, which are not the same problem and do not have the same
    // answer - so it said neither.
    count.textContent = provSays(has);
    count.dataset.says = count.textContent;
    provWho(key);

    // And the one thing to do about it. Update is the only step that is not
    // required, so it is the only one drawn quietly; the rest are the reason
    // the provider is not working yet.
    const step = provStep(has);
    const spec = PROV_DO[step];
    const go = $('use' + cap + 'Do');
    go.dataset.step = step;
    go.dataset.lead = spec.lead ? '1' : '0';
    go.textContent = step === 'pin' ? `Pin ${has.waiting}` : spec.label;
    go.hidden = false;

    // Account, servers, pinned - ticked off in the card as each is done.
    const done = {
      account: has.account,
      servers: has.servers > 0 || has.waiting > 0,
      pinned: has.servers > 0,
    };
    for (const li of $('use' + cap + 'Steps').children) {
      li.dataset.done = done[li.dataset.step] ? '1' : '0';
    }

    // The provider's own page: getting its servers and pinning them, each a
    // row of its own with where it stands under it.
    const got = has.servers > 0 || has.waiting > 0;
    const get = $('use' + cap + 'Get');
    get.dataset.step = got ? 'update' : 'fetch';
    get.querySelector('b').textContent = got ? 'Update servers' : 'Get servers';
    get.disabled = !has.account;
    $('use' + cap + 'GetSay').textContent = !has.account ? 'add an account first'
      : got ? 'download the newest list' : 'none downloaded yet';
    const pinRow = $('use' + cap + 'Pin');
    pinRow.disabled = !has.waiting;
    // While its run goes, the row says how far; after, what it did.
    if (state.pinRow !== key) {
      $('use' + cap + 'PinSay').textContent = state.pinDone && state.pinDone.key === key
        ? state.pinDone.text
        // NordVPN's list carries each server's address, so its servers are
        // written already pinned: the row stays, with nothing left for it.
        : (key === 'nordvpn' || key === 'firefox') ? (has.servers ? `all ${has.servers} came pinned`
          : 'they arrive pinned with Get servers')
        // Get servers pins Surfshark's and Windscribe's too now; this row
        // is the PowerShell resolver, for when that could not get out.
        : has.servers ? `${has.servers} pinned · this runs the full resolver`
          : has.waiting ? `${has.waiting} waiting to be pinned` : 'nothing to pin yet';
    }
  }
  paintAcctHero();

  // A refusal that has since been answered. The note under this chooser
  // records which providers it was about, and once they have what they were
  // missing it is describing a state that does not exist - it sat there in
  // red saying "no Surfshark account" under a roster plainly showing the
  // Surfshark account, because adding one repaints the boxes and nothing
  // ever went back for the sentence under them.
  //
  // Only that kind. The refusal for a pick with nothing ticked in it is
  // about what was just done rather than about what is missing, and it is
  // still worth reading beside boxes that have snapped back - so commitUse
  // leaves this empty for that one and it stays until the next answer.
  const note = $('useSaid');
  const about = note.dataset.needs || '';
  if (about && about.split(' ').every((k) => (per[k] || {}).usable)) {
    note.dataset.needs = '';
    said(note, '');
  }
}

async function commitUse() {
  const want = PROVIDER_KEYS
    .filter((k) => $('use' + k[0].toUpperCase() + k.slice(1)).checked);
  said($('useSaid'), 'Applying…');
  const r = await window.pywebview.api.setProviders(want);
  if (!r.ok) {
    // Which providers the complaint is about, so paintUse can take it away
    // when they stop being the problem. Empty for a pick with none of them
    // in it, which is not about a provider and does not go stale.
    $('useSaid').dataset.needs = want.join(' ');
    said($('useSaid'), r.error, 'bad');
    // Put the boxes back to what is really in force, so the screen never
    // shows a choice that was refused.
    await refreshPrefs();
    return;
  }
  $('useSaid').dataset.needs = '';
  // What was accepted, which is not always what was asked for - setProviders
  // drops anything that turned out to be unusable between the click and the
  // call, and a card left showing the ask would be showing a choice nobody
  // is connecting through.
  for (const key of PROVIDER_KEYS) {
    const b = $('use' + key[0].toUpperCase() + key.slice(1));
    b.checked = r.providers.includes(key);
    b.closest('.prov').dataset.on = b.checked ? '1' : '0';
  }
  const names = r.providers.map((p) => PROVIDER_NAMES[p] || p).join(' and ');
  said($('useSaid'), `${r.serverCount} exits from ${names}.`, 'good');
  state.providers = r.providers;
  // A different set of providers is a different list, as much as a
  // different pool is: the servers fetched for an open country belonged to
  // the old set. Kept, they showed Windscribe's servers under a country
  // whose sign said NordVPN, until a search happened to redraw it.
  afterPoolChange({ countries: r.countries || state.countries });

  // A pick naming a provider that has just been switched off would ask for
  // exits the engine has been told not to offer, and come back "no servers
  // in that folder for that country" - which is true, and no help at all.
  // The country is still a good answer, so it falls back to that.
  const [where, via] = String(state.picked || '').split(':');
  if (via && !r.providers.includes(via)) {
    state.picked = where;
    await window.pywebview.api.remember(where);
  }
  render();
}

$('useOpts').addEventListener('change', (e) => {
  // Answered on the click rather than on the round trip. The card draws off
  // data-on, and waiting for setProviders to come back before setting it
  // left a card that had plainly been clicked showing nothing for as long as
  // the engine took to re-count its folders. What comes back then corrects
  // it, in commitUse, so a refusal still ends up showing the truth.
  const box = e.target.closest('.prov__in');
  if (box) box.closest('.prov').dataset.on = box.checked ? '1' : '0';
  commitUse();
});

/* -------------------------------------------- which of them actually answer */

/* An exit that is filtered on this line looks exactly like one that is
   merely slow. The only way to tell them apart is to ask - which the connect
   race does every single time and then throws away, so the answer was always
   "try it and see", spending the same seconds and learning nothing.

   Asking once and keeping the answer turns the list from a list of places
   into a list of places that work, in the order they answered. */

function msSaid(ms) {
  if (ms === null || ms === undefined) return '';
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`;
}

/* What a row says about itself once it has been tested: nothing at all
   before, a time when it answered, and why not when it did not. Kept short -
   this sits after the relay count on one line. */
/* "Blocked here" has to mean everything here was asked and nothing answered.

   Anything less is a guess wearing a fact's clothes: a country with three
   exits where one was measured and refused was being called blocked while
   two of them had never been asked at all. If some are still unasked it says
   how many answered and leaves the rest open. */
function reachSaid(c) {
  if (!c || !c.tested) return '';
  // The ratio has moved to the sign, which is beside the name and coloured
  // by it. Saying it here as well cost the end of the line - "PL - 12
  // relays - 139 ms - ..." with the number that mattered cut off - to
  // repeat what a green letter already said.
  if (!c.ok) return c.tested >= c.count ? ' · blocked' : '';
  return c.ping === null ? '' : ` · ${msSaid(c.ping)}`;
}

/* A time's colour, the phone's thresholds: under 150 ms is good, under 300
   is fair, the rest is slow. */
function pingLevel(ms) {
  return ms >= 300 ? 'high' : ms >= 150 ? 'mid' : 'low';
}

/* Whether the pick is anywhere inside this country: the country itself, a
   city in it, one provider's share of it, or one of its servers. */
function pickIsIn(c) {
  const p = state.picked || '';
  if (!p || p === 'auto') return false;
  if (p.startsWith('file:')) {
    const stem = p.slice(5).replace(/^\d+\.\d+s-/, '').slice(0, 2).toLowerCase();
    return stem === c.code || (stem === 'gb' && c.code === 'uk');
  }
  return p.split(':')[0].split('/')[0] === c.code;
}

function reachState(c) {
  if (!c || !c.tested) return 'untested';
  if (!c.ok) return c.tested >= c.count ? 'blocked' : 'some';
  return c.ok < c.tested ? 'some' : 'ok';
}

/* -- running one ------------------------------------------------------- */

/* One row at a time. Pressing the bolt on a row while another is running
   stops that one rather than queueing behind it - two runs at once would
   measure each other, which is the same reason the engine refuses a second. */
async function startReach(code) {
  if (state.testing) {
    await window.pywebview.api.cancelReach();
    return;
  }
  const r = await window.pywebview.api.testReach(code);
  if (!r.ok) { said($('reachSaid'), r.error, 'bad'); return; }
  state.testing = code;
  paintTesting();
  said($('reachSaid'), `Asking ${r.total} in ${nameOf(code)}…`);
}

/* Testing servers, at the top of Settings > Accounts: every server in the
   list, a handshake each, no account asked - so it can be pressed as often as it is wanted. Only while
   disconnected: through a connection every exit would be timed from the
   connection's far end. */
function quickAgo(at) {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - at) / 60));
  return mins < 1 ? 'just now' : mins < 60 ? `${mins} min ago`
    : mins < 60 * 24 ? `${Math.round(mins / 60)} h ago` : `${Math.round(mins / 1440)} d ago`;
}

function paintQuick() {
  const run = $('quickRun');
  if (!run) return;
  const on = state.testing === 'quick';
  run.dataset.busy = on ? '1' : '0';
  run.disabled = !!state.testing && !on;
  $('quickRunName').textContent = on ? `Testing ${state.quickShort || '…'}`
    : state.quickResult || 'Testing servers';
  run.style.setProperty('--p', String(on || state.quickResult ? state.quickP || 0 : 0));
  run.title = on ? 'Press to stop'
    : state.quickAt ? `Last run ${quickAgo(state.quickAt)}. The list is ordered by it.`
      : 'Never run. Run it once before using the bolt.';
}

/* The end of a run, on the pill: a tick and what it found, for a moment,
   and then it is a button again. A stopped or failed run just goes back. */
function finishQuick(done, text) {
  const run = $('quickRun');
  clearTimeout(state.quickTick);
  state.quickResult = '';
  run.dataset.phase = '';
  if (!done) { paintQuick(); return; }
  state.quickResult = text;
  state.quickP = 1;
  run.dataset.phase = 'done';
  paintQuick();
  state.quickTick = setTimeout(() => {
    run.dataset.phase = '';
    state.quickTick = setTimeout(() => {
      state.quickResult = ''; state.quickP = 0;
      run.dataset.reset = '1'; paintQuick();
      requestAnimationFrame(() => requestAnimationFrame(() => { run.dataset.reset = '0'; }));
    }, 450);
  }, 2400);
}

$('quickRun').addEventListener('click', async () => {
  if (state.testing === 'quick') {
    await window.pywebview.api.cancelReach();
    return;
  }
  if (state.testing) return;
  said($('reachSaid'), '');
  const r = await window.pywebview.api.quickTest();
  if (!r || !r.ok) { said($('reachSaid'), (r && r.error) || 'Could not start.', 'bad'); return; }
  state.testing = 'quick';
  state.landed = [];
  state.freeze = null;
  state.quickShort = '…';
  state.quickP = 0;
  state.quickAgain = 0;
  clearTimeout(state.quickTick);
  state.quickResult = '';
  $('quickRun').dataset.phase = '';
  said($('reachSaid'), r.relay
    ? `Pinging ${r.total.toLocaleString()} servers from your relay…`
    : `Pinging ${r.total.toLocaleString()} servers…`);
  paintTesting();
  paintQuick();
});

/* How many exits of one provider a test asks at once. A test is a TLS
   handshake and signs in to nothing, so this protects the line, not the
   account: a country's test asks this many of one provider at a time. */
function paintReachPer() {
  if (document.activeElement !== $('reachPer')) $('reachPer').value = String(state.reachPer || 12);
}

async function commitReachPer() {
  const n = parseInt($('reachPer').value, 10);
  let r = null;
  try {
    r = await window.pywebview.api.setReachPerProvider(Number.isFinite(n) ? n : 12);
  } catch (err) {
    r = null;
  }
  if (r && r.ok) {
    state.reachPer = r.reachPerProvider;
    $('reachPer').value = String(state.reachPer);
    said($('reachPerSaid'),
         `Saved. The next test asks ${state.reachPer} of each provider at a time.`, 'good');
  } else {
    paintReachPer();
    said($('reachPerSaid'), 'That could not be saved.', 'bad');
  }
}

function stepReachPer(by) {
  const now = parseInt($('reachPer').value, 10);
  const from = Number.isFinite(now) ? now : (state.reachPer || 12);
  $('reachPer').value = String(Math.min(24, Math.max(1, from + by)));
  commitReachPer();
}

$('reachPer').addEventListener('change', commitReachPer);
$('reachPer').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); $('reachPer').blur(); }
});
$('reachPerUp').addEventListener('click', () => stepReachPer(1));
$('reachPerDown').addEventListener('click', () => stepReachPer(-1));

/* The bolt that is running, marked without rebuilding the list under the
   reader. Every other bolt goes quiet with it: a second press would only
   stop the first, and a row that looks pressable while it is not is worse
   than one that plainly waits its turn. */
function paintTesting() {
  for (const el of document.querySelectorAll('[data-test]')) {
    const busy = el.dataset.test === state.testing;
    el.dataset.busy = String(busy);
    el.dataset.idle = String(!!state.testing && !busy);
    el.setAttribute('aria-label', busy ? 'Stop testing this one'
      : 'Test the servers here');
    el.title = busy ? 'Stop' : 'Test these';
  }
}


/* The time an exit took, or a red mark with the reason behind it. One
   builder for the list as drawn and for a row patched while a test runs, so
   the two cannot disagree about what a failure looks like. */
function exitCell(ok, ms, why) {
  const cell = document.createElement('span');
  if (ok !== false) {
    cell.className = 'exit__ping';
    cell.textContent = ok === true ? msSaid(ms) : 'not tested';
    return cell;
  }
  cell.className = 'exit__why';
  cell.tabIndex = 0;
  cell.setAttribute('aria-label', failReason(why));
  cell.append(icon('#i-alert', 'ico'));
  const bubble = document.createElement('span');
  bubble.className = 'info__bubble';
  bubble.setAttribute('role', 'tooltip');
  bubble.textContent = failReason(why);
  cell.append(bubble);
  return cell;
}

/* Each result as it lands, written straight onto the row it belongs to.

   Redrawing the list per result would be 125 rebuilds of ninety rows, and
   would also re-sort under the reader's hands halfway through - so the row's
   own text is patched and the order is left until the run is over. */
function patchRow(file, rec) {
  /* The exit's own row first, if it happens to be open. This is the one the
     eye is on while a test runs - a list of servers reading "not tested"
     while their country's time is being rewritten above them is the app
     disagreeing with itself in public. */
  const ex = document.querySelector(
    `.exit[data-code="file:${(window.CSS && CSS.escape) ? CSS.escape(file) : file}"]`);
  if (ex) {
    ex.dataset.state = rec.ok === true ? 'ok'
      : rec.ok === false ? 'blocked' : 'untested';
    // Swapped for a fresh cell rather than its text patched: a failure is
    // a red mark with the reason behind it, not the word in the time's
    // place, and an exit that answers on a retest has to lose that mark.
    const cell = ex.querySelector('.exit__ping, .exit__why');
    if (cell) cell.replaceWith(exitCell(rec.ok, rec.ms, rec.why));
    const sign = ex.querySelector('.row__tag');
    if (sign) sign.dataset.state = ex.dataset.state;
  }

  // Countries carry no time in the quiet list; their cities and servers
  // say how fast once the run is over.
}

/* A number that has just changed, marked for as long as it takes to notice.

   Twenty results land on one row during a run and only the ones that beat
   the best so far rewrite it - so the text changes three or four times, at
   moments nothing else on screen marks. Without this the row is simply
   different every time the eye comes back to it, and the reader is left to
   work out whether it moved. Restarted rather than queued, because the next
   improvement can land before the last mark has faded. */
function lit(el) {
  el.classList.remove('is-lit');
  void el.offsetWidth;
  el.classList.add('is-lit');
}

/* Testing servers, as it happens: each country that answers comes to the top
   of the list and the ones before it step down, the way the pin log used to
   take each new server in at the head - so a run reads as places arriving,
   not a counter. Only an answer lifts a row; one that says nothing stays
   where it is, and the end of the run sorts everything (finishLanding).

   The DOM is moved rather than rebuilt, and in one batch per frame: answers
   land several to a frame at the start of a run, and a rebuild per answer
   would be ninety lists. Each move is FLIP - measured, moved, then played
   back from where it was - so the rows slide instead of jumping. */
const LIFT_MS = 380;
const LIFT_EASE = 'cubic-bezier(0.2, 0.8, 0.2, 1)';
let liftQueue = [];
let liftFrame = 0;

function groupFor(code) {
  const row = $('list').querySelector(
    `.group > .row[data-code="${(window.CSS && CSS.escape) ? CSS.escape(code) : code}"]`);
  return row ? row.parentElement : null;
}

function liftable() {
  return $('picker').open && !$('search').value.trim() && !inFavourites();
}

/* Where every country card in the list is now, by its code. */
function groupRects() {
  const out = new Map();
  for (const g of $('list').querySelectorAll(':scope > .group')) {
    const row = g.firstElementChild;
    if (row && row.dataset.code) out.set(row.dataset.code, g.getBoundingClientRect());
  }
  return out;
}

/* Play each card back from where it was. A card that came from far off the
   screen comes in from the nearest edge instead of crossing the whole list. */
function flipFrom(before, { stagger = 0, landed = null } = {}) {
  if (reducedMotion()) return;
  const box = $('list').getBoundingClientRect();
  let i = 0;
  for (const g of $('list').querySelectorAll(':scope > .group')) {
    const r = g.getBoundingClientRect();
    if (r.bottom < box.top - 40 || r.top > box.bottom + 40) continue;
    const code = g.firstElementChild && g.firstElementChild.dataset.code;
    const was = before.get(code);
    let dy = was ? was.top - r.top : box.height * 0.25;
    const reach = box.height * 0.9;
    const far = Math.abs(dy) > reach;
    if (far) dy = Math.sign(dy) * reach;
    if (!dy && !(landed && landed.has(code))) { i++; continue; }
    const frames = [
      { transform: `translateY(${dy}px)`, opacity: far || !was ? 0 : 1 },
      { transform: 'none', opacity: 1 },
    ];
    g.animate(frames, { duration: LIFT_MS, easing: LIFT_EASE,
                        delay: Math.min(i, 12) * stagger, fill: 'backwards' });
    if (landed && landed.has(code)) {
      g.classList.remove('is-landed');
      void g.offsetWidth;
      g.classList.add('is-landed');
    }
    i++;
  }
}

/* The time it answered in, at the front of the row's line, for as long as
   the run is going. The rebuild at the end writes the line properly. */
function paintLanded(g, ms) {
  const meta = g.querySelector(':scope > .row .row__meta');
  if (!meta) return;
  let live = meta.querySelector('.row__live');
  if (!live) {
    live = document.createElement('span');
    live.className = 'row__live';
    meta.prepend(live);
  }
  live.dataset.level = pingLevel(ms);
  live.textContent = msSaid(ms);
  // A "Blocked here" from the last run leads a line that has just answered:
  // it goes, and the counts it was hiding in the tooltip come back.
  const lead = meta.querySelector('.row__lead');
  if (lead) {
    lead.remove();
    if (meta.title) { meta.append(meta.title.replace(/ /g, ' ').replace(/ · /g, ' · ')); meta.title = ''; }
  }
  // The last run's time, or its "blocked", at the end of the line would now
  // be a second, older answer beside the new one.
  for (const n of meta.childNodes) {
    if (n.nodeType === 3) {
      n.textContent = n.textContent.replace(/ · (\d+(\.\d)? m?s|blocked)$/, '');
    }
  }
}

function liftCountry(code, ms) {
  if (!state.landed || !code) return;
  const at = state.landed.indexOf(code);
  if (at === 0) {                    // already at the head: just the time
    const g = groupFor(code);
    if (g) paintLanded(g, ms);
    return;
  }
  if (at > 0) state.landed.splice(at, 1);
  state.landed.unshift(code);
  liftQueue.push([code, ms]);
  if (!liftFrame) liftFrame = requestAnimationFrame(flushLifts);
}

function flushLifts() {
  liftFrame = 0;
  const batch = liftQueue;
  liftQueue = [];
  if (!batch.length || !liftable()) return;
  const list = $('list');
  const before = groupRects();
  const landed = new Set();
  // Oldest of the batch first, so the newest ends up on top.
  for (const [code, ms] of batch) {
    const g = groupFor(code);
    if (!g) continue;                // not built yet; the next redraw places it
    list.prepend(g);
    paintLanded(g, ms);
    landed.add(code);
  }
  flipFrom(before, { landed });
}

/* The end of a run: the list as it stands slides into fastest-first. The
   sort is switched to Ping as well, because that is the order the run was
   for - and saying "tap to sort" after a minute of watching times arrive
   was the app knowing the answer and making you ask for it. */
function reorderList(redraw) {
  // From the top: that is where the new order starts, and where a run's
  // landings were happening. Taken before measuring, so the slide is from
  // where the rows are on screen.
  if (liftable()) $('list').scrollTop = 0;
  const before = liftable() ? groupRects() : null;
  redraw();
  if (before) flipFrom(before, { stagger: 14 });
}

function finishLanding(sorted) {
  cancelAnimationFrame(liftFrame);
  liftFrame = 0;
  liftQueue = [];
  state.landed = null;
  if (!sorted) return;
  if (state.sortBy !== 'ping') {
    state.sortBy = 'ping';
    paintSort();
    window.pywebview.api.setSort('ping');
  }
}

window.onReach = (p) => {
  // Eight at a time, so the count moves in steps rather than smoothly. It is
  // still the only honest thing to show: a bar would have to guess at how
  // long the ones still in flight are going to take, and the slow ones are
  // exactly the ones that are about to time out.
  const n = (x) => Number(x || 0).toLocaleString();
  // The second look at the ones that did not answer. Said, because it is
  // seconds of a run that otherwise looks finished, and because an exit that
  // was drawn as blocked a moment ago is about to turn back - which reads as
  // the app changing its mind unless it says it is asking again.
  // Each stage says what it is, because a run of two thousand has three of
  // them and a count that goes back to the start reads as being stuck.
  const stage = p.again ? `Asking ${n(p.again)} that did not answer once more…`
    : p.phase === 'pinging' ? `Pinging ${n(p.done)} of ${n(p.total)}…`
    : p.phase === 'checking' ? `Checking ${n(p.done)} of ${n(p.total)}…`
    // Relay mode: does each exit that took the account carry anything up?
    : p.phase === 'carrying' ? `Testing upload ${n(p.done)} of ${n(p.total)}…`
    : p.login ? `Signing in ${n(p.done)} of ${n(p.total)}…`
    : `Handshake ${n(p.done)} of ${n(p.total)}…`;
  said($('reachSaid'), stage);
  $('reachBar').style.setProperty('--at', `${(p.done / (p.total || 1)) * 100}%`);
  if (p.file && p.result) patchRow(p.file, p.result);
  // A time is an answer: the country it is for comes up to the top.
  if (state.testing === 'quick' && p.phase === 'pinging' && p.country
      && p.result && p.result.ms !== null && p.result.ms !== undefined) {
    liftCountry(p.country, p.result.ms);
  }
  if (state.testing === 'quick') {
    state.quickShort = p.again ? `${n(p.again)} left` : `${n(p.done)}/${n(p.total)}`;
    // The needle: the three stages weighed by what they cost on a real line
    // (about 35% pinging, 10% the second look, 55% handshakes), and never
    // backwards - each stage counts from nothing.
    const part = p.total ? p.done / p.total : 0;
    const at = p.again ? 0.35 + 0.10 * (1 - Math.min(1, p.again / Math.max(1, state.quickAgain || p.again)))
      : p.phase === 'pinging' ? 0.35 * part
      : 0.45 + 0.55 * part;
    if (p.again && !state.quickAgain) state.quickAgain = p.again;
    state.quickP = Math.max(state.quickP || 0, Math.min(1, at));
    paintQuick();
  }
};

window.onReachDone = (r) => {
  const quick = r.code === 'quick';
  // A run that finished sorts the list by what it found, with the rows
  // moving into place. One that was stopped keeps the list as it stands -
  // the order and which rows count as timed are taken now, before the new
  // answers - since half a run's times are not an order.
  const sorted = quick && r.ok && !r.cancelled;
  if (quick) finishLanding(sorted);
  if (quick && r.ok && !sorted && $('picker').open && !$('search').value.trim()) {
    state.freeze = {
      order: rows().map((x) => x.dataset.code)
        .filter((code) => code && code !== 'auto' && !/[/:]/.test(code)),
      tested: new Set((state.countries || []).filter((c) => c.tested).map((c) => c.code)),
    };
  }
  if (quick && r.quickAt) state.quickAt = r.quickAt;
  // A tick over nothing alive would say the opposite of what it found.
  if (quick) finishQuick(!!r.ok && !r.cancelled && Number(r.answered || 0) > 0,
    `${Number(r.answered || 0).toLocaleString()} alive`);
  state.testing = null;
  paintTesting();
  paintQuick();
  $('reachBar').style.setProperty('--at', '0%');
  if (!r.ok) { said($('reachSaid'), r.error || 'Could not test.', 'bad'); return; }
  state.countries = r.countries || state.countries;
  const wasOpen = state.openExits;
  state.exits = {};            // measured again, so the old detail is stale
  // Named, because a run is now about one place and the line under the list
  // is the only thing that says which. "30 of 37 answered" over a list of
  // ninety countries is a sentence about nothing in particular.
  const where = r.code && !quick ? ` in ${nameOf(r.code)}` : '';
  // A run where the exits turned the account away is not a run about the
  // exits, and "0 of 37 answered" reads as thirty-seven broken servers. The
  // same account is at every one of those addresses, so the count is one
  // fact repeated - which is worth saying out loud, because the thing to fix
  // is somewhere else entirely.
  //
  // Measured on this machine: 27 of 37 Surfshark exits refused, every one of
  // them a 407, because the file the proxy reads held an older credential
  // than the account the window was showing as signed in. The app said
  // nothing about credentials for any of it - see the note in main.py about
  // `answered`, which is why this could not fire.
  const answered = r.answered || 0;
  const refused = r.refused || 0;
  // The same test the connect race uses, so the two cannot disagree about
  // whether a run was about the account: enough of them to be evidence, and
  // most of what was asked. A handful of 407s is ordinary.
  const mostRefused = refused >= 3 && refused > r.tested / 2;
  const advice = ' — that is the account, not the servers. The service '
    + "username and password are on the provider's manual-setup page, and "
    + 'are not the email you log in with.';
  said($('reachSaid'),
    r.cancelled
      ? `Stopped after ${r.tested}${where}. ${answered} answered.`
      : mostRefused
        ? `${refused} of ${r.tested}${where} turned these credentials away`
          + advice
        // Some refused and some did not. Worth saying, because it is the
        // difference between an account that is wrong and a fleet where a
        // few exits happen not to run a proxy for it - and the second is
        // ordinary enough that hiding it would make the first look normal.
        : refused
          ? `${answered} of ${r.tested} answered${where}. `
            + `${refused} turned these credentials away.`
          : quick
            ? `${answered} of ${r.tested} servers alive. The bolt on a country gives the real ping.`
            : `${answered} of ${r.tested} answered${where}.`,
    answered ? 'good' : 'bad');
  // The list is rebuilt rather than patched: every row's order can change,
  // because answering ones sort above blocked ones. After a whole run the
  // rows are seen to move there (reorderList).
  const redraw = () => {
    $('list').dataset.key = '';
    drawList($('search').value.trim());
  };
  if (sorted) reorderList(redraw); else redraw();
  // And re-open whatever was open, against the new answers. Clearing the
  // cache only stops the *next* open being stale; the one already on screen
  // stays exactly as it was until it is rebuilt.
  if (wasOpen) {
    state.openExits = null;
    const holder = document.querySelector(`[data-exits="${wasOpen}"]`);
    if (holder) toggleExits(wasOpen, holder.closest('.row'));
  }
  render();
  // A run has just re-judged every exit it asked, which is the one moment
  // the count in the header is certain to be out of date.
  refreshDead();
};

/* No listener here any more: the bolts are in the list, and the list already
   has one listener for every control inside a row - see the [data-test]
   branch there. A second handler bound per row would go stale on the next
   redraw, and the list redraws on every result. */

/* -- the exits behind one row ------------------------------------------ */

/* Countries are what the list is, because ninety-one endpoints is not
   something anybody reads. But once each exit has a measured time, the
   individual ones are worth being able to look at - "why is this country
   slow" and "is this one blocked" are questions about a server. */

/* A server's own number out of its host or filename: ar-008.x.com is #008. */
function serverNumber(host) {
  const m = /[a-z]{2}-(\d{2,4})(?:\.|_|$)/.exec(String(host || '').toLowerCase());
  return m ? `#${m[1]}` : '';
}

/* The engine's word for why an exit failed, said for a person. */
function failReason(why) {
  const w = String(why || '');
  if (!w) return 'It did not answer.';
  if (/timeout|timed out|deadline/i.test(w)) {
    return 'It did not answer in time. It may be down, or blocked on this line.';
  }
  // An exit that answers and carries nothing (engine._carry_pass): the time
  // it showed was real, the connection through it would not be.
  if (/^throttled at your server/i.test(w)) {
    return 'Your server reaches it, but almost nothing gets through it from there - throttled. Pick another.';
  }
  if (/^throttled/i.test(w)) return 'It answers, but almost nothing gets through it - throttled.';
  if (/refused/i.test(w)) return 'It refused the connection.';
  if (/407|auth/i.test(w)) return 'It turned the account away.';
  return w.charAt(0).toUpperCase() + w.slice(1);
}

async function toggleExits(code, after) {
  const open = state.openExits === code;
  state.openExits = open ? null : code;
  for (const el of document.querySelectorAll('.exits')) {
    const group = el.parentElement;
    const gone = () => {
      el.remove();
      // A card shut again when its servers go, unless its cities are open.
      if (group && group.classList.contains('group') && !group.querySelector('.group__in')) {
        group.classList.remove('is-open');
      }
    };
    if (open) slideClose(el, gone);
    else gone();
  }
  for (const b of document.querySelectorAll('[data-exits]')) {
    // The attribute and nothing else. The sign is two paths now and CSS
    // folds one of them away; writing a character in here emptied the svg
    // and left a text glyph in a slot the rest of the list draws.
    b.dataset.on = String(b.dataset.exits === state.openExits);
  }
  if (open) return;

  const [where, via] = code.split(':');
  let list = state.exits[code];
  if (!list) {
    const r = await window.pywebview.api.exitsIn(where, via || null);
    list = (r && r.exits) || [];
    state.exits[code] = list;
  }
  if (state.openExits !== code) return;   // toggled again while it loaded

  const box = document.createElement('div');
  box.className = 'exits';
  // Whether every row here carries the same box name, in which case it
  // tells nobody anything.
  const shared = new Set(list.map(
    (x) => (x.host || x.file).split('.')[0])).size < list.length;
  let at = 0;
  for (const x of list) {
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'exit';
    row.style.setProperty('--i', at++);
    row.dataset.code = `file:${x.file}`;
    row.dataset.state = x.ok === true ? 'ok' : x.ok === false ? 'blocked' : 'untested';

    // Which provider this exit is, first, because "es-006" and "es-mad"
    // are the same kind of nothing until you know one is Windscribe's
    // numbering and the other is Surfshark's.
    const sign = document.createElement('span');
    sign.className = 'row__tag';
    sign.dataset.provider = x.provider;
    sign.dataset.state = x.ok === true ? 'ok'
      : x.ok === false ? 'blocked' : 'untested';
    sign.append(providerMark(x.provider));
    sign.title = PROVIDER_NAMES[x.provider] || x.provider;

    const name = document.createElement('span');
    name.className = 'exit__name';
    // The place, then the provider's own name for the box. Six rows reading
    // "es-mad" told you nothing about which of them you were looking at;
    // "Madrid · es-mad" at least says what the six have in common, and the
    // address beside it is what tells them apart.
    const short = (x.host || x.file).split('.')[0] || x.host;
    // The city alone: nicknames are left out of the quiet list.
    const where = x.cityName;
    // The box's own name only when it distinguishes one row from another.
    // Surfshark pins several addresses to one host, so a column of them read
    // "Jakarta - id-jak" eight times over: the city said eight times, and
    // the address - the only thing that differed - crowded to the edge.
    // The words in a span of their own, so a long place gives way with an
    // ellipsis and the server's number after it is never the part cut off.
    const words = document.createElement('span');
    words.className = 'exit__where';
    words.textContent = (where && shared) ? where
      : where && where !== short ? where : short;
    name.append(words);
    // The server's own number tells two exits in one city apart: ar-008.
    const num = serverNumber(x.host || x.file);
    if (num && where) {
      const n = document.createElement('span');
      n.className = 'exit__num';
      n.textContent = num;
      name.append(n);
    }
    name.title = x.host || '';

    const meta = document.createElement('span');
    meta.className = 'exit__meta';
    meta.textContent = x.ip;

    const said_ = exitCell(x.ok, x.ms, x.why);

    // The address, as the list showed it before the redesign: with several
    // servers in one city it is the one thing that tells them apart.
    row.append(sign, name, meta, said_);
    if (!inFavourites()) row.append(starFor(`file:${x.file}`));
    box.append(row);
  }
  after.insertAdjacentElement('afterend', box);
  const group = after.parentElement && after.parentElement.classList.contains('group')
    ? after.parentElement : null;
  if (group) group.classList.add('is-open');
  slideOpen(box);
}



/* ------------------------------------------------ cities, stars and order */

/* Windscribe's own client groups country -> city, and the city is the level
   worth having: "Paris" is a place somebody means, where
   "fr-030.totallyacdn.com" is an address it happens to be at that week. It
   also carries the things their list carries and ours was throwing away -
   the nickname every group has, how loaded it is, whether the link is 10
   Gbps, whether P2P is allowed - all of which we already download. */

function loadSaid(pc) {
  if (pc === null || pc === undefined) return '';
  return `${pc}%`;
}

/* A star that is not a button, because the row it sits in is one. Clicks on
   it are caught by the list's own listener before the row sees them. */
/* The bolt on a row: ask these exits, and only these.

   It was one button in the header that asked all four hundred. Two things
   were wrong with that. Nobody wants to know about ninety countries - they
   want to know about the one they are about to pick. And a run that long is
   where this line starts dropping connections, so the tail of it measured
   the moment rather than the exits.

   Same weight as the star, and always drawn rather than revealed on hover:
   a control that appears when the pointer arrives is a control somebody who
   does not already know about it never finds. */
function testMark(code) {
  const busy = state.testing === code;
  const el = document.createElement('span');
  el.className = 'rowtest';
  el.dataset.test = code;
  el.dataset.busy = String(busy);
  el.setAttribute('role', 'button');
  el.setAttribute('aria-label', busy ? 'Stop testing this one'
    : 'Test the servers here');
  el.title = busy ? 'Stop' : 'Test these';
  el.append(icon('#i-bolt', 'ico rowtest__ico'));
  return el;
}

function starFor(code) {
  const star = document.createElement('span');
  star.className = 'star';
  star.dataset.star = code;
  star.dataset.on = String(isFavourite(code));
  star.setAttribute('role', 'button');
  star.setAttribute('aria-label', 'Add to favorites');
  // One drawn star that fills, rather than ☆ swapped for ★. The two
  // glyphs are different widths in most faces, so the control jumped a
  // pixel sideways every time it was pressed - and beside three stroked
  // icons a text glyph was the one thing on the row drawn in a different
  // hand.
  star.append(icon('#i-star', 'ico star__ico'));
  return star;
}

/* The sign that says who backs a place, and how that provider is doing there.

   It replaces a row per provider. The row said "Surfshark - 23 relays" and
   nothing else, because nothing about those twenty-three had been measured;
   the sign says the same thing in one letter and says it beside the name,
   where the eye already is. Its colour is that provider's own tally and not
   the country's, which is the distinction that had every Surfshark row
   reading blocked on the strength of Windscribe having been tested. */
function providerTag(key, count, tested, ok, ping) {
  const t = document.createElement('span');
  t.className = 'row__tag';
  t.dataset.provider = key;
  t.dataset.state = !tested ? 'untested'
    : ok ? (ok < tested ? 'some' : 'ok')
      : (tested >= count ? 'blocked' : 'some');
  t.append(providerMark(key));
  const name = PROVIDER_NAMES[key] || key;
  const said_ = !tested ? 'not tested yet'
    : ok ? `${ok} of ${tested} answered`
      + (ping !== undefined && ping !== null ? `, best ${msSaid(ping)}` : '')
      : `none of ${tested} answered`;
  t.title = `${name} · ${count} relay${count === 1 ? '' : 's'} · ${said_}`;
  return t;
}

/* Which providers this list has signs for, in the order they are always
   drawn in. Only the ones that actually back something: a column standing
   empty down the whole list is 18px of nothing on every row. */
function tagColumns() {
  const seen = new Set();
  for (const c of state.countries || []) {
    const by = c.by || {};
    for (const key of Object.keys(by)) if (by[key] > 0) seen.add(key);
  }
  const known = Object.keys(PROVIDER_NAMES).filter((k) => seen.has(k));
  const rest = [...seen].filter((k) => !(k in PROVIDER_NAMES)).sort();
  return known.concat(rest);
}

/* A provider's column, where this country has no such provider. It holds the
   space and says nothing - the row__tag--none rule takes the box away and
   leaves the width. */
function tagGap() {
  const el = document.createElement('span');
  el.className = 'row__tag row__tag--none';
  return el;
}

function isFavourite(code) {
  return (state.favourites || []).includes(code);
}

/* Starred itself, or one of its cities is: either way it goes to the top. */
function starredIn(c) {
  return isFavourite(c.code)
    || (c.cityList || []).some((x) => isFavourite(`${c.code}/${x.code}`));
}

async function toggleFavourite(code) {
  const r = await window.pywebview.api.toggleFavourite(code);
  if (!r.ok) return;
  const added = r.codes.includes(code) && !state.favourites.includes(code);
  state.favourites = r.codes;
  if (r.countries) {
    afterPoolChange(r);
    const got = await window.pywebview.api.sources();
    if (got && got.ok) state.sources = got;
    paintSourceHead();
  } else {
    window.pywebview.api.sources().then((got) => {
      if (got && got.ok) { state.sources = got; paintSourceHead(); }
    }).catch(() => {});
  }
  $('list').dataset.key = '';
  const wasOpen = state.openExits;
  drawList($('search').value.trim());
  if (wasOpen) {
    state.openExits = null;
    const holder = document.querySelector(`[data-exits="${CSS.escape(wasOpen)}"]`);
    if (holder) await toggleExits(wasOpen, holder.closest('.row'));
  }
  // Starring moves the row to the top of the list, which is a redraw - so
  // the row you pressed is gone and a new one is somewhere else. The pop is
  // what carries the eye to it; without it the list simply changes shape and
  // it is not obvious that the thing you did is the reason.
  if (!added) return;
  const star = document.querySelector(`[data-star="${CSS.escape(code)}"]`);
  if (!star) return;
  star.classList.add('just-starred');
  star.addEventListener('animationend',
                        () => star.classList.remove('just-starred'),
                        { once: true });
}

/* The order. Answering-first stays underneath all three, because a blocked
   exit is not a good answer to "sort by name" either - and starred places
   come above everything, which is the whole point of starring one. */
function sortCountries(list) {
  const kind = ['ping', 'load'].includes(state.sortBy) ? state.sortBy : 'name';
  const dead = (c) => (c.tested && !c.ok ? 1 : 0);
  const fav = (c) => (starredIn(c) ? 0 : 1);
  const cmp = {
    name: (a, b) => a.name.localeCompare(b.name),
    // Timed above untimed - an unmeasured place is not a fast one - then
    // quickest first, and the name between two that tie.
    ping: (a, b) => {
      const pa = a.ping ?? null;
      const pb = b.ping ?? null;
      return (pa === null) - (pb === null) || (pa || 0) - (pb || 0)
        || a.name.localeCompare(b.name);
    },
    load: (a, b) => {
      const la = cityLoad(a);
      const lb = cityLoad(b);
      return (la === null) - (lb === null) || (la || 0) - (lb || 0)
        || a.name.localeCompare(b.name);
    },
  }[kind];
  void fav;   // favourites have their own tab now; All keeps one order
  return list.slice().sort((a, b) => dead(a) - dead(b) || cmp(a, b));
}

function cityLoad(c) {
  const loads = (c.cityList || []).map((x) => x.load)
    .filter((x) => x !== null && x !== undefined);
  return loads.length ? Math.min(...loads) : null;
}

/* -- a city row -------------------------------------------------------- */

/* The plus on a row. `kind` is what it opens - the cities inside a country,
   or the hosts behind one place - and the list catches it before the row it
   sits in, which is the only reason a control can live inside a button. */
/* An empty one of the same size. Rows without a plus would otherwise pull
   their star a control's width to the right, and nothing down the right-hand
   edge of the list would line up with anything. */
function slot() {
  const el = document.createElement('span');
  el.className = 'expand expand--empty';
  return el;
}

/* The plus, drawn rather than typed, so it can fold into the minus instead
   of being replaced by it.

   As text it was `+` swapped for `−` - two glyphs of two widths, and the
   swap happened between frames, so what the eye got was one sign vanishing
   and another appearing in roughly the same place. Two lines with the
   upright one collapsing is the same control turning, which is what it is:
   one thing in one place doing one job in two directions. */
function expander(kind, code, on) {
  const NS = 'http://www.w3.org/2000/svg';
  const el = document.createElement('span');
  el.className = 'expand';
  el.dataset[kind === 'expand' ? 'expand' : 'exits'] = code;
  el.dataset.on = String(!!on);
  el.setAttribute('role', 'button');
  el.setAttribute('aria-label', kind === 'expand'
    ? 'Show the cities in this country' : 'Show the servers here');
  const svg = document.createElementNS(NS, 'svg');
  svg.setAttribute('class', 'ico expand__ico');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  // A plus that folds into a minus when the row is open.
  const across = document.createElementNS(NS, 'path');
  across.setAttribute('class', 'expand__h');
  across.setAttribute('d', 'M5 12h14');
  const up = document.createElementNS(NS, 'path');
  up.setAttribute('class', 'expand__v');
  up.setAttribute('d', 'M12 5v14');
  svg.append(across, up);
  el.append(svg);
  return el;
}

/* The three things you can do to a row without leaving the list, in one
   recessed track rather than loose down the right-hand edge.

   Four unrelated glyphs at four sizes, evenly spaced, is what the right of
   every row was: no grouping, nothing saying which of them was the one that
   opens the row, and every one of them under 24px in a window driven with a
   mouse. The track groups them, the provider mark stays outside it because
   it says who rather than offering to do anything, and each control gets a
   real target with its own colour under it. */
/* Looking at the favourites: everything a place does, but no hearts. */
function inFavourites() {
  return (state.sources || {}).source === 'starred';
}

function railFor(code, kind, on, star = true) {
  const rail = document.createElement('span');
  rail.className = 'rail';
  rail.append(testMark(code));
  // Countries, cities and servers all have a heart - except in the
  // favourites, which are already that list.
  if (star && !inFavourites()) rail.append(starFor(code));
  rail.append(kind ? expander(kind, code, on) : slot());
  return rail;
}

function buildCity(c, city, via) {
  const code = `${c.code}/${city.code}` + (via ? `:${via}` : '');
  const row = document.createElement('button');
  row.type = 'button';
  row.className = 'row row--city' + (state.picked === code ? ' is-picked' : '');
  row.dataset.code = code;
  row.dataset.state = !city.tested ? 'untested'
    : city.ok ? (city.ok < city.tested ? 'some' : 'ok')
      : (city.tested >= city.count ? 'blocked' : 'some');

  // A dot where the country has its flag, so the names line up in one
  // column rather than stepping in and out under it.
  const dot = document.createElement('span');
  dot.className = 'flag flag--dot';
  row.append(dot, icon('#i-building', 'ico row__cityico'));

  const copy = document.createElement('span');
  copy.className = 'row__copy';

  const name = document.createElement('span');
  name.className = 'row__name';
  name.textContent = city.name;
  if (via) {
    const who = document.createElement('i');
    who.className = 'row__via';
    who.textContent = PROVIDER_NAMES[via] || via;
    name.append(' ', who);
  }
  // Windscribe names every one of its cities - Paris is Seine, Dallas is
  // Ranch, South Bend is Hawkins - and it is the only part of their list
  // that is theirs rather than a fact about geography. Worth keeping.
  let nick = null;
  if (city.nick) {
    nick = document.createElement('i');
    nick.className = 'row__nick';
    nick.textContent = city.nick;
  }

  const meta = document.createElement('span');
  meta.className = 'row__meta';
  const n = via ? (city.by || {})[via] || 0 : city.count;
  const bits = [`${n} server${n === 1 ? '' : 's'}`];
  // The load down here, the time on the right: the time is what picks a
  // city, so it is the number that stands out.
  if (city.load !== null && city.load !== undefined) bits.push(`${loadSaid(city.load)} load`);
  meta.textContent = bits.join(' · ');
  copy.append(name, meta);

  const marks = document.createElement('span');
  marks.className = 'row__marks';
  // The city's best time where the load bar was, coloured by how good it
  // is - or that nothing there answered.
  const blocked = city.tested && !city.ok && city.tested >= city.count;
  if (blocked || (city.ping !== null && city.ping !== undefined)) {
    const ping = document.createElement('span');
    ping.className = 'row__ping';
    const turned = blocked && (city.refused || 0) >= city.tested;
    ping.textContent = turned ? 'refused' : blocked ? 'blocked' : msSaid(city.ping);
    ping.dataset.level = turned ? 'acct' : blocked ? 'high' : pingLevel(city.ping);
    if (turned) ping.title = 'Every server here turned this account away';
    marks.append(ping);
  }
  // The nickname after the name, where it is the part of the line that can
  // go without anyone missing it.
  void nick;   // the quiet list leaves Windscribe's nicknames out

  // The phone's second line: whose relays, 10G and P2P, then the count and
  // the load - so the name line keeps its room for the name and the time.
  const lead = [];
  for (const key of Object.keys(city.by || {}).filter((k) => city.by[k] > 0).sort()) {
    // A city's own numbers are not split per provider, so the sign says
    // how many are there and leaves the verdict to the country's.
    lead.push(providerTag(key, city.by[key], 0, 0, null));
  }
  const count = document.createElement('span');
  count.className = 'row__count';
  count.textContent = meta.textContent;
  meta.replaceChildren(...lead, count);
  row.append(copy, marks,
             railFor(code, 'exits', state.openExits === code));
  return row;
}

/* -- the controls above the list --------------------------------------- */

function paintSort() {
  for (const b of $('sortBy').querySelectorAll('.pair__opt')) {
    b.setAttribute('aria-selected', String(b.dataset.sort === (state.sortBy || 'name')));
  }
  $('sortWord').textContent = state.sortBy === 'load' ? 'Load'
    : state.sortBy === 'ping' ? 'Ping' : 'A–Z';
  slideSort();
}
$('sortToggle').addEventListener('click', () => {
  const next = { ping: 'load', load: 'name' }[state.sortBy] || 'ping';
  $('sortBy').querySelector(`[data-sort="${next}"]`).click();
});

/* The lit backing, under whichever icon is chosen. Without this the pill
   stayed 0 wide at the left edge and never showed at all, which left three
   icons distinguished only by a shade of grey - a control that answered
   every press by looking exactly as it had before.

   Measured rather than told, because a dialog that has never been opened has
   no layout: offsetWidth is 0 until showModal(), so this is called again on
   the way in rather than only when the choice changes. */
function slideSort() {
  const chosen = $('sortBy').querySelector('[aria-selected="true"]');
  const bar = $('sortBy').querySelector('.pair__slide');
  if (!chosen || !bar || !chosen.offsetWidth) return;
  bar.style.width = `${chosen.offsetWidth}px`;
  bar.style.transform = `translateX(${chosen.offsetLeft - 2}px)`;
}

/* What the chosen sort has to work with, when the answer is nothing.

   Two of the three are properties this list may simply not know. Nothing has
   a time until a test has been run, and how busy a server is is a figure only
   some providers publish - so both comparators fall through to the name, and
   pressing either icon leaves ninety rows in exactly the order they were
   already in. That is the right order to fall back to and a terrible thing to
   do in silence: the control looked broken because the only evidence it had
   done anything was a list that had not moved.

   It only speaks when there is nothing. A sort that worked does not need a
   sentence underneath saying it worked. */
function sortHasNothing(kind) {
  const list = state.countries || [];
  if (!list.length) return '';
  if (kind === 'load' && !list.some((c) => cityLoad(c) !== null)) {
    return 'These servers do not say how busy they are.';
  }
  if (kind === 'ping' && !list.some((c) => c.ping !== null && c.ping !== undefined)) {
    return 'Nothing timed yet. Testing servers puts a time on every country.';
  }
  return '';
}

$('sortBy').addEventListener('click', async (e) => {
  const opt = e.target.closest('.pair__opt');
  if (!opt) return;
  state.sortBy = opt.dataset.sort;
  // The list is laid out afresh, so the line asking for it is done with.
  if (state.freeze) said($('reachSaid'), '');
  state.freeze = null;
  paintSort();
  // Moved rather than swapped, the same as the end of a test run.
  reorderList(() => {
    $('list').dataset.key = '';
    drawList($('search').value.trim());
  });
  // Not over a run in progress: that line is counting exits at the time, and
  // it is saying something about this second rather than about the sort.
  const nothing = sortHasNothing(state.sortBy);
  if (nothing && !state.testing) said($('reachSaid'), nothing);
  await window.pywebview.api.setSort(state.sortBy);
});

/* ========================================================================
   THE ONES THAT STOPPED ANSWERING

   The sweep used to delete these itself, out of every folder that said they
   worked, on any run pointed at its own folder - which is every run this
   window starts. That is gone (see -Prune), and this is what replaced it.

   Three rules, and they are the whole design:

     nothing goes without being shown first. The sheet is opened to find out
     what would go; opening it removes nothing.

     which folder is a question. The same config sits in pinned\ and in
     success\ and they do not mean the same thing - one is a record that it
     connected once, the other is the only copy there is - so the sheet asks
     rather than assuming, and ticks nothing to begin with.

     nothing is destroyed. An exit that failed one thirty-second window will
     often answer perfectly a minute later; the test itself asks twice for
     that reason. A verdict that provisional does not earn a delete, so they
     go to a shelf and there is a button that empties it back.
   ======================================================================== */

const drop = {
  folders: [],
  exits: [],
  shelved: [],
  ticked: new Set(),
  aside: 0,
};

/* The mark in the header. Asked for after anything that could change the
   answer - a test finishing, a set-aside, a put-back - and never on a timer:
   the number only moves when the app itself moved it. */
async function refreshDead() {
  let r;
  try {
    r = await window.pywebview.api.deadExits();
  } catch (e) {
    return;
  }
  if (!r || !r.ok) return;
  drop.folders = r.folders || [];
  drop.exits = r.exits || [];
  drop.shelved = r.shelved || [];
  drop.aside = r.aside || 0;
  drop.dead = r.dead || 0;
  const n = drop.dead;
  const btn = $('dropOpen');
  // Present when there is either something to take out or something to put
  // back. An empty shelf and a clean list mean the button has nothing to say,
  // and a control with nothing to say is furniture.
  btn.hidden = !n && !drop.aside;
  btn.dataset.n = String(n);
  btn.setAttribute('aria-label', n
    ? `${n} exits stopped answering`
    : `${drop.aside} exits set aside`);
}

function openDrop() {
  drop.ticked.clear();
  said($('dropSaid'), '');
  paintDrop();
  $('dropDlg').showModal();
}

function paintDrop() {
  const total = drop.dead || 0;
  const when = drop.exits.reduce(
    (latest, x) => (x.at && x.at > latest ? x.at : latest), 0);
  // The date matters more than the count. A verdict from a week ago is a
  // week-old guess about a fleet that moves, and somebody about to act on it
  // should be told how old it is before they are told how many there are.
  const ago = when ? ` The last test was ${whenAgo(when)}.` : '';
  $('dropLede').innerHTML = total
    ? `<b>${total} exits</b> did not answer when they were last asked.${ago} `
      + 'They are still in the list, at the bottom, marked. An exit can miss '
      + 'one bad thirty seconds on this line and answer perfectly a minute '
      + 'later, so nothing here is deleted &mdash; what you take out is moved '
      + 'to a folder called <b>dropped</b> and can be put back.'
    : 'Everything in the list answered when it was last asked.';

  const chips = $('dropFolders');
  chips.textContent = '';
  for (const f of drop.folders) {
    const li = document.createElement('li');
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip';
    b.dataset.folder = f.path;
    b.setAttribute('aria-pressed', String(drop.ticked.has(f.path)));
    b.title = f.path;
    const name = document.createElement('span');
    name.textContent = f.label;
    const n = document.createElement('span');
    n.className = 'chip__count';
    n.textContent = String(f.count);
    b.append(name, n);
    // pinned holds what a pin run resolved and nothing else does. Taking an
    // exit out of it is not the same act as taking it out of a folder that
    // was only ever a record of what worked, and the chip says so where the
    // decision is being made.
    if (/(^|\/)(pinned|configs|windscribe)$/.test(f.label)) {
      const note = document.createElement('span');
      note.className = 'chip__note';
      note.textContent = 'originals';
      b.append(note);
    }
    li.append(b);
    chips.append(li);
  }

  paintDropList();
  $('dropGo').disabled = !drop.ticked.size;

  const back = $('dropBack');
  back.hidden = !drop.aside;
  if (drop.aside) {
    const where = (drop.shelved || []).map((s) => s.label).join(', ');
    $('dropBackWhy').textContent = `${drop.aside} set aside, ready to go back `
      + `to ${where || 'where they came from'}.`;
  }
}

function paintDropList() {
  const box = $('dropList');
  box.textContent = '';
  const rows = drop.exits.filter((x) => drop.ticked.has(x.folder));
  if (!rows.length) {
    const p = document.createElement('p');
    p.className = 'drop__empty';
    p.textContent = drop.folders.length
      ? 'Tick a folder to see what would come out of it.'
      : 'Nothing to take out.';
    box.append(p);
    return;
  }
  // Worst first is the wrong order here. These are being read to be checked,
  // not ranked, so they go in the order somebody would look for one: by
  // place, with the folder named on the row when more than one is ticked.
  const many = drop.ticked.size > 1;
  rows.sort((a, b) => (a.country || '').localeCompare(b.country || '')
    || (a.city || '').localeCompare(b.city || ''));
  for (const x of rows) {
    const row = document.createElement('div');
    row.className = 'drop__row';

    const where = document.createElement('span');
    where.className = 'drop__where';
    const place = [x.city, x.country ? x.country.toUpperCase() : '']
      .filter(Boolean).join(' · ');
    where.textContent = place || x.file;
    if (many) where.textContent += `  —  ${x.tag}`;

    const ip = document.createElement('span');
    ip.className = 'drop__ip';
    ip.textContent = x.ip || '';

    const why = document.createElement('span');
    why.className = 'drop__why';
    why.textContent = x.why || 'no answer';

    row.append(where, ip, why);
    box.append(row);
  }
}

/* How long ago, in the words a person would use. Not a timestamp: the point
   of the sentence is whether the verdict is fresh enough to act on, and
   "1788752940" answers that for nobody. */
function whenAgo(at) {
  const mins = Math.max(0, Math.round((Date.now() / 1000 - at) / 60));
  if (mins < 2) return 'just now';
  if (mins < 60) return `${mins} minutes ago`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return hours === 1 ? 'an hour ago' : `${hours} hours ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? 'yesterday' : `${days} days ago`;
}

async function dropGo() {
  const btn = $('dropGo');
  busy(btn, true);
  said($('dropSaid'), 'Moving them…', 'work');
  const r = await window.pywebview.api.dropExits([...drop.ticked]);
  busy(btn, false);
  if (!r || !r.ok) {
    said($('dropSaid'), (r && r.error) || 'Could not move them.', 'bad');
    return;
  }
  afterPoolChange(r);
  drop.ticked.clear();
  await refreshDead();
  paintDrop();
  said($('dropSaid'),
    `${r.moved} set aside from ${r.folders.join(', ')}.`
    + (r.failed ? ` ${r.failed} could not be moved.` : ''),
    r.failed ? 'bad' : 'good');
}

async function dropRestore() {
  const btn = $('dropRestore');
  busy(btn, true);
  said($('dropSaid'), 'Putting them back…', 'work');
  const r = await window.pywebview.api.restoreDropped();
  busy(btn, false);
  if (!r || !r.ok) {
    said($('dropSaid'), (r && r.error) || 'Could not put them back.', 'bad');
    return;
  }
  afterPoolChange(r);
  await refreshDead();
  paintDrop();
  said($('dropSaid'), `${r.back} put back.`
    + (r.stuck ? ` ${r.stuck} could not be.` : ''), r.stuck ? 'bad' : 'good');
}

/* The list is a different list now, and everything cached about it is stale.
   drawList memoises on a key that does not mention the server set, so the key
   has to be cleared by hand - otherwise the picker goes on showing exits that
   are not there any more. */
function afterPoolChange(r) {
  // Which list this is, before it is drawn (the favourites draw no hearts).
  if (r.source) state.sources = { ...(state.sources || {}), source: r.source };
  if (r.countries) {
    state.countries = r.countries;
    state.fuse = new Fuse(state.countries, {
      keys: ['name', 'code', 'alias'], threshold: 0.4, ignoreLocation: true,
    });
  }
  state.exits = {};
  // A different pool: whatever server list was open belongs to the old one.
  state.openExits = null;
  $('list').dataset.key = '';
  drawList($('search').value.trim());
  const list = $('list');
  list.classList.remove('is-fresh');
  void list.offsetWidth;
  list.classList.add('is-fresh');
  paintSourceHead();
}

$('dropOpen').addEventListener('click', async () => {
  await refreshDead();
  openDrop();
});
$('dropClose').addEventListener('click', () => shut($('dropDlg')));
$('dropKeep').addEventListener('click', () => shut($('dropDlg')));
$('dropGo').addEventListener('click', dropGo);
$('dropRestore').addEventListener('click', dropRestore);
$('dropFolders').addEventListener('click', (e) => {
  const chip = e.target.closest('.chip[data-folder]');
  if (!chip) return;
  const path = chip.dataset.folder;
  if (drop.ticked.has(path)) drop.ticked.delete(path);
  else drop.ticked.add(path);
  chip.setAttribute('aria-pressed', String(drop.ticked.has(path)));
  paintDropList();
  $('dropGo').disabled = !drop.ticked.size;
  said($('dropSaid'), '');
});

/* ========================================================================
   WHERE THE EXITS COME FROM

   The app reads three folders at once and offers everything in them, which
   is right until you want it not to. There was no way to say "only these":
   the one control that narrowed anything refused to narrow onto a folder the
   app already read, so choosing pinned silently widened back to all of them
   and the count returned to what it was.

   It lives on the line that was already above the list saying how many there
   are. A row of chips under the search box would be permanent furniture for
   a setting most people set once; the count was already there, and a count
   that also says what it counted is one line doing two jobs rather than two
   lines doing one each.
   ======================================================================== */

function paintSourceHead() {
  const s = state.sources || {};
  const row = (s.rows || []).find((r) => r.key === s.source);
  $('sourceName').textContent = row ? row.name : 'All locations';
  // Lit when it is anything but everything. A filter that is on and does not
  // look on is how somebody comes to wonder where three hundred locations
  // went.
  $('sourcePick').dataset.narrow = (s.source && s.source !== 'all') ? '1' : '0';
  const rows = s.rows || [];
  const here = s.source || 'all';
  for (const tab of document.querySelectorAll('#srcTabs [data-source]')) {
    const r = rows.find((x) => x.key === tab.dataset.source);
    tab.querySelector('i').textContent = r ? String(r.count) : '0';
    tab.disabled = !r;
    tab.setAttribute('aria-selected', String(tab.dataset.source === here));
  }
  // The line above the list is the choice again (the look from before the
  // redesign): it names the pool and opens the sheet with every one of them.
  $('sourcePick').hidden = false;
}
$('srcTabs').addEventListener('click', (e) => {
  const tab = e.target.closest('[data-source]');
  if (!tab || tab.disabled || tab.getAttribute('aria-selected') === 'true') return;
  useSource(tab.dataset.source);
});

async function openSource() {
  const r = await window.pywebview.api.sources();
  if (r && r.ok) state.sources = r;
  paintSourceRows();
  said($('srcSaid'), '');
  $('srcDlg').showModal();
}

function paintSourceRows() {
  const box = $('srcRows');
  box.textContent = '';
  const s = state.sources || {};
  for (const r of (s.rows || [])) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'menu__row';
    b.dataset.source = r.key;
    b.setAttribute('aria-current', String(r.key === s.source));

    const copy = document.createElement('span');
    copy.className = 'menu__copy';
    const name = document.createElement('span');
    name.className = 'menu__name';
    name.textContent = r.name;
    const note = document.createElement('span');
    note.className = 'menu__note';
    note.textContent = r.note;
    copy.append(name, note);

    const n = document.createElement('span');
    n.className = 'menu__n';
    n.textContent = String(r.count);
    // The tick is on every row and only visible on one. Appended to the
    // chosen row alone, it took 23px out of that row and left its count
    // sitting to the left of the other four - a column with one number out
    // of line, which is the one fault a screenshot will not show you.
    b.append(copy, n, icon('#i-check',
      r.key === s.source ? 'menu__tick' : 'menu__tick is-off'));
    box.append(b);
  }
}

async function useSource(key) {
  said($('srcSaid'), '');
  const r = await window.pywebview.api.setSource(key);
  if (!r || !r.ok) {
    said($('srcSaid'), (r && r.error) || 'Could not switch to that.', 'bad');
    return;
  }
  // Which list this is, before it is drawn: the favourites draw no hearts.
  state.sources = { ...(state.sources || {}), source: r.source || key };
  afterPoolChange(r);
  const got = await window.pywebview.api.sources();
  if (got && got.ok) state.sources = got;
  paintSourceHead();
  shut($('srcDlg'));
}

$('sourcePick').addEventListener('click', openSource);
$('srcClose').addEventListener('click', () => shut($('srcDlg')));
$('srcRows').addEventListener('click', (e) => {
  const row = e.target.closest('.menu__row[data-source]');
  if (row) useSource(row.dataset.source);
});
$('srcBrowse').addEventListener('click', async (e) => {
  const btn = e.currentTarget;
  busy(btn, true);
  const r = await window.pywebview.api.chooseFolder();
  busy(btn, false);
  if (!r || !r.ok) {
    if (r && r.error) said($('srcSaid'), r.error, 'bad');
    return;
  }
  // chooseFolder only sets the folder. Saying it is now the source is this
  // sheet's job, and going through setSource is what keeps the head of the
  // list and the settings file agreeing about which pool is on.
  await useSource(`folder:${r.folder}`);
});


/* ------------------------------------------------------------ first run */

/* The intro: five slides, the first time this copy opens. Resolves when it
   is finished with, by Skip or Get started, and says so to Python so it is
   never shown again. */
function runIntro() {
  return new Promise((done) => {
    const dlg = $('introDlg');
    const slides = [...dlg.querySelectorAll('.intro__slide')];
    const dots = [...$('introDots').children];
    let at = 0;
    const go = (to) => {
      at = to;
      slides.forEach((s, i) => {
        s.classList.toggle('is-here', i === at);
        s.classList.toggle('is-gone', i < at);
        s.style.setProperty('--tint', s.dataset.tint);
      });
      dots.forEach((d, i) => d.classList.toggle('is-here', i === at));
      $('introNext').textContent = at === slides.length - 1 ? 'Get started' : 'Next';
    };
    const finish = () => {
      window.pywebview.api.markIntroSeen();
      shut(dlg);
      done();
    };
    $('introNext').onclick = () => (at < slides.length - 1 ? go(at + 1) : finish());
    $('introSkip').onclick = finish;
    dlg.addEventListener('cancel', (e) => { e.preventDefault(); finish(); }, { once: true });
    // However it goes away, the rest of boot goes on.
    dlg.addEventListener('close', () => done(), { once: true });
    go(0);
    dlg.showModal();
  });
}

/* The welcome: nothing to connect with, so ask how it will connect. Each
   answer goes straight to the place that sets it up. */
function openWelcome() {
  const dlg = $('welcomeDlg');
  if (!dlg.open) dlg.showModal();
}

// Not dismissed with Escape: behind it is a Connect button with nothing to
// connect through. It goes when there is something - an account, a server.
$('welcomeDlg').addEventListener('cancel', (e) => e.preventDefault());

for (const b of $('welcomeDlg').querySelectorAll('[data-provider]')) {
  b.addEventListener('click', () => {
    acctSetProvider(b.dataset.provider);
    acctShowForm(true);
  });
}


/* The setup: an account's servers fetched and then pinned, with each step
   shown as it happens. What the Android app does on its own after a sign-in
   - and what this app used to leave to two buttons in Settings. */
const setup = { provider: null, finish: null, retry: null };

function setupAt(step, at) {
  const row = $('setupDlg').querySelector(`.steps__row[data-step="${step}"]`);
  row.dataset.at = at;
}

// Which of the two endings the sheet is showing: a failure to try again
// from, or a proxy that is not answering, where the way on is to pin
// directly this once.
function setupEnd(tone) {
  const dlg = $('setupDlg');
  dlg.querySelector('.logo-mark').classList.remove('logo-mark--spin');
  $('setupTitle').textContent = 'Setup did not finish';
  $('setupWhy').dataset.tone = tone;
  $('setupWhy').hidden = false;
  $('setupAgain').hidden = false;
  $('setupAlt').hidden = tone !== 'warn';
  $('setupProxy').hidden = tone !== 'warn';
  setup.finish = null;
}

function setupFail(why) {
  try { window.pywebview.api.logSetup(setup.provider, why || 'no reason given'); } catch (e) { /* no backend */ }
  setupAt('pinning', $('setupDlg').querySelector('[data-step="servers"]').dataset.at === 'done'
    ? 'fail' : 'todo');
  if ($('setupDlg').querySelector('[data-step="servers"]').dataset.at === 'now') setupAt('servers', 'fail');
  $('setupWhyCap').textContent = 'WHAT WENT WRONG';
  $('setupError').textContent = why || 'Something went wrong.';
  $('setupWhyKeep').hidden = true;
  $('setupRetry').textContent = 'Try again';
  setup.retry = () => prepareServers(setup.provider);
  setupEnd('bad');
}

// The proxy pinning is set to look names up through is not answering. Not a
// failure to retry blindly: the question is whether to go round it.
function setupProxyDown(where) {
  setupAt('pinning', 'warn');
  $('setupWhyCap').textContent = 'PROXY NOT REACHED';
  $('setupError').replaceChildren(
    'Nothing answered at ', Object.assign(document.createElement('span'),
      { className: 'mono', textContent: where || 'your proxy' }),
    '. Pin directly instead?');
  $('setupWhyKeep').textContent = 'Just this once. Your proxy setting stays as it is.';
  $('setupWhyKeep').hidden = false;
  $('setupRetry').textContent = 'Pin directly';
  setup.retry = () => setupPin('direct');
  setupEnd('warn');
}

function setupWorking() {
  $('setupTitle').textContent = 'Getting your servers ready';
  $('setupWhy').hidden = true;
  $('setupAgain').hidden = true;
  $('setupDlg').querySelector('.logo-mark').classList.add('logo-mark--spin');
}

async function prepareServers(provider) {
  const dlg = $('setupDlg');
  const name = PROVIDER_NAMES[provider] || 'Surfshark';
  setup.provider = provider;
  setupWorking();
  $('setupSigned').textContent = `Signed in to ${name}`;
  $('setupServers').textContent = `Getting ${name}'s server list`;
  $('setupDetail').textContent = '';
  $('setupBar').style.width = '2%';
  setupAt('servers', 'now');
  setupAt('pinning', 'todo');
  shut($('welcomeDlg'));
  if (!dlg.open) dlg.showModal();

  const got = await (provider === 'windscribe'
    ? window.pywebview.api.windscribeServers()
    : provider === 'nordvpn' ? window.pywebview.api.nordvpnServers()
      : provider === 'firefox' ? window.pywebview.api.firefoxServers()
        : window.pywebview.api.surfsharkServers());
  if (!got || !got.ok) { setupFail(got && got.error); return false; }
  setupAt('servers', 'done');

  // NordVPN's and Firefox's arrive pinned - the list carries the addresses -
  // so the pinning step is already done.
  if (provider === 'nordvpn' || provider === 'firefox') {
    setupAt('pinning', 'done');
    await refreshPrefs();
    $('setupTitle').textContent = 'Ready';
    $('setupDetail').textContent = provider === 'firefox'
      ? `${got.total} servers in ${got.countries} countries`
      : `${got.total} servers in ${got.cities} cities`;
    $('setupBar').style.width = '100%';
    dlg.querySelector('.logo-mark').classList.remove('logo-mark--spin');
    if (state.mode === 'off') {
      setStatus(idleWord(), 'off', '', '');
      setHint(`${state.countries.length} countries ready.`);
    }
    render();
    setTimeout(() => shut(dlg), 1200);
    return true;
  }

  const aimed = await window.pywebview.api.pinForProvider(provider);
  if (!aimed || !aimed.ok) { setupAt('pinning', 'now'); setupFail(aimed && aimed.error); return false; }
  return setupPin(null);
}

// The pinning step on its own, so "Pin directly" can run it again without
// fetching the server list a second time.
async function setupPin(route) {
  const dlg = $('setupDlg');
  setupWorking();
  setupAt('pinning', 'now');
  $('setupDetail').textContent = route === 'direct' ? 'directly, this once' : '';
  $('setupBar').style.width = '2%';
  const finished = new Promise((resolve) => { setup.finish = resolve; });
  const started = await window.pywebview.api.startPin(route);
  if (!started || !started.ok) {
    if (started && started.kind === 'no-proxy' && route !== 'direct') {
      setupProxyDown(started.where);
    } else {
      setupFail(started && started.error);
    }
    return false;
  }
  const p = await finished;

  await refreshPrefs();
  if (p.error) { setupFail(p.error); return false; }
  if (!p.written) { setupFail('No server answered. Try again in a moment.'); return false; }
  setupAt('pinning', 'done');
  $('setupTitle').textContent = 'Ready';
  $('setupDetail').textContent = `${p.written} servers pinned`;
  dlg.querySelector('.logo-mark').classList.remove('logo-mark--spin');
  if (state.mode === 'off') {
    setStatus(idleWord(), 'off', '', '');
    setHint(`${state.countries.length} countries ready.`);
  }
  render();
  setTimeout(() => shut(dlg), 1200);
  return true;
}

/* Pin progress goes where it always went - the Servers screen - and, while
   a setup is waiting on it, to the setup sheet too. */
window.onPin = (p) => {
  drawPin(p);
  if (state.pinRow && p) {
    if (p.phase === 'result' && p.total) pinRowSays(`Pinning ${p.done} of ${p.total} · press to stop`);
    else if (p.phase === 'resolving') pinRowSays(`Reading ${p.total || ''} configs…`);
    else if (p.phase === 'finished') {
      const text = p.error ? p.error : p.cancelled ? `Stopped · ${p.written} written`
        : `Done · ${p.written} pinned`;
      pinRowSays(text);
      state.pinDone = { key: state.pinRow, text };
      state.pinRow = null;
    }
  }
  if (!setup.finish || !p) return;
  if (p.phase === 'result' && p.total) {
    $('setupBar').style.width = `${Math.max(2, Math.round((p.done / p.total) * 100))}%`;
    $('setupDetail').textContent = `${p.done} of ${p.total}`;
  } else if (p.phase === 'finished') {
    const finish = setup.finish;
    setup.finish = null;
    finish(p);
  }
};

$('setupRetry').addEventListener('click', () => (setup.retry || (() => prepareServers(setup.provider)))());
$('setupAlt').addEventListener('click', () => setupPin(null));
$('setupProxy').addEventListener('click', () => { shut($('setupDlg')); openPrefsAt('proxy'); });
$('setupClose').addEventListener('click', () => shut($('setupDlg')));

/* Which signed-in providers have nothing to connect through yet. */
function providersWithoutServers(info) {
  const ps = (info && info.providerState) || {};
  return Object.keys(ps).filter((k) => ps[k].account && !ps[k].servers);
}


/* ---------------------------------------------------------------- themes */

/* The Android app's nine, with the page and card colour each swatch draws. */
const THEMES = [
  ['midnight', 'Midnight', '#000000', '#0f0f0f'],
  ['graphite', 'Graphite', '#111113', '#18191b'],
  ['black', 'Black', '#000000', '#0e0e12'],
  ['ocean', 'Ocean', '#060b16', '#0f1828'],
  ['forest', 'Forest', '#060e0b', '#0f1a16'],
  ['plum', 'Plum', '#0e0812', '#1b1222'],
  ['ember', 'Ember', '#110a08', '#1e1512'],
  ['slate', 'Slate', '#0c0f13', '#161b21'],
  ['white', 'White', '#f4f5f8', '#ffffff'],
];

function applyTheme(key) {
  const theme = THEMES.some((t) => t[0] === key) ? key : 'midnight';
  state.theme = theme;
  if (theme === 'midnight') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  // For the next start, so it opens in this theme rather than changing to it.
  try { localStorage.setItem('relay.theme', theme); } catch (e) { /* private window */ }
  for (const b of document.querySelectorAll('.theme')) {
    b.setAttribute('aria-checked', String(b.dataset.theme === theme));
  }
}

(function () {
  const box = $('themes');
  for (const [key, name, page, card] of THEMES) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'theme';
    b.dataset.theme = key;
    b.setAttribute('role', 'radio');
    b.setAttribute('aria-checked', 'false');
    b.style.setProperty('--page', page);
    b.style.setProperty('--card', card);
    const pic = document.createElement('span');
    pic.className = 'theme__page';
    pic.append(document.createElement('i'), document.createElement('b'));
    const label = document.createElement('span');
    label.textContent = name;
    b.append(pic, label);
    b.addEventListener('click', () => {
      applyTheme(key);
      window.pywebview.api.setTheme(key);
    });
    box.appendChild(b);
  }
})();


/* ------------------------------------------------------- closing the window */

/* The X asks Python what it means now - put away, quit, or ask - so that it
   and Alt+F4 answer the same way. Nothing closes until that is settled. */
async function closeRequest() {
  const r = await window.pywebview.api.closeRequest();
  if (r && r.do === 'exit') return window.pywebview.api.quitApp();
  if (r && r.do === 'tray') return window.pywebview.api.hideWindow();
  return askClose();
}

function askClose() {
  const d = $('askClose');
  $('askRemember').checked = true;
  if (!d.open) d.showModal();
}

/* Alt+F4, or anything else that closed the window from underneath us. */
window.onAskClose = askClose;

async function answerClose(kind) {
  $('askClose').close();
  if ($('askRemember').checked) {
    state.onClose = kind;
    paintOnClose();
    await window.pywebview.api.setOnClose(kind);
  }
  if (kind === 'tray') window.pywebview.api.hideWindow();
  else window.pywebview.api.quitApp();
}

$('askTray').addEventListener('click', () => answerClose('tray'));
$('askQuit').addEventListener('click', () => answerClose('exit'));
// Escape leaves the window as it was, which is the one answer that is not a
// decision - so it is neither remembered nor acted on.
$('askClose').addEventListener('cancel', () => $('askClose').close());

function paintOnClose() {
  const seg = $('onClose');
  seg.dataset.close = state.onClose || '';
  for (const b of seg.querySelectorAll('.seg__opt')) {
    b.setAttribute('aria-pressed', String((b.dataset.close || '') === seg.dataset.close));
  }
}

for (const b of $('onClose').querySelectorAll('.seg__opt')) {
  b.addEventListener('click', async () => {
    state.onClose = b.dataset.close || '';
    paintOnClose();
    await window.pywebview.api.setOnClose(state.onClose);
  });
}


/* ---------------------------------------------------- the upstream relay */

/* Your own server between this line and the exit. The chip on the card
   turns it on and off; with no key yet it asks for one in a sheet from the
   bottom; Settings -> Upstream relay server holds the key and the way to
   make one. The backend is relayInfo / setRelayKey / setRelay / testRelay
   in main.py. */

// var rather than const: render() can run before this part of the file has.
var relay = { info: null };

// Opens Settings straight on one of its screens.
async function openPrefsAt(slug) {
  await refreshPrefs();
  showScreen(slug);
  const prefs = $('prefs');
  if (!prefs.open) prefs.showModal();
  prefs.dataset.floor = '0';
}

// The four hairlines of the switch-on: from each rounded end along the top
// and the bottom edge, meeting in the middle. Drawn to the chip's own size,
// with pathLength 1 so each runs at the same pace round its curve.
function relayTrace(chip) {
  const svg = chip.querySelector('.relay__trace');
  const w = chip.offsetWidth, h = chip.offsetHeight;
  if (!svg || !w || svg.dataset.w === String(w)) return;
  const r = h / 2, m = w / 2, e = 0.6;
  const path = (d) => `<path pathLength="1" d="${d}"/>`;
  svg.setAttribute('viewBox', `0 0 ${w} ${h}`);
  svg.innerHTML =
    path(`M${e},${r} A${r - e},${r - e} 0 0 1 ${r},${e} L${m},${e}`)
    + path(`M${e},${r} A${r - e},${r - e} 0 0 0 ${r},${h - e} L${m},${h - e}`)
    + path(`M${w - e},${r} A${r - e},${r - e} 0 0 0 ${w - r},${e} L${m},${e}`)
    + path(`M${w - e},${r} A${r - e},${r - e} 0 0 1 ${w - r},${h - e} L${m},${h - e}`);
  svg.dataset.w = String(w);
}

function relayPaintChip() {
  const chip = $('relayChip');
  const i = relay && relay.info;
  const st = !i || !i.hasKey ? 'nokey' : i.on ? 'on' : 'off';
  chip.dataset.relay = st;
  chip.setAttribute('aria-pressed', String(st === 'on'));
  chip.setAttribute('aria-label', st === 'nokey' ? 'Upstream relay: add a key'
    : `Upstream relay through ${i.host}: ${st}`);
  chip.title = st === 'nokey' ? 'Connect through a server of your own'
    : st === 'on' ? `Through your relay, ${i.host}` : `Relay off · ${i.host}`;
  chip.disabled = state.mode === 'busy';
  // On, the whole connection runs by your server: the card it sits in and
  // Testing servers (which then dials from the server) wear the same line.
  $('card').dataset.relay = st;
  $('quickRun').dataset.relay = st;
  relayTrace(chip);
  const tag = $('relayTag');
  if (tag) tag.textContent = i && i.hasKey ? (i.on ? i.host : 'off') : '';
}

async function relayRefresh() {
  try {
    relay.info = await window.pywebview.api.relayInfo();
  } catch (e) { return; }
  relayPaintChip();
  if ($('prefs').open && state.screen === 'relay') relayPaintScreen();
}

$('relayChip').addEventListener('click', async () => {
  const chip = $('relayChip');
  const i = relay.info;
  if (!i || !i.hasKey) { relaySheet(true); return; }
  const on = !i.on;
  const r = await window.pywebview.api.setRelay(on);
  if (!r) return;
  if (!r.ok) {
    if (r.error === 'relay-no-key') { relaySheet(true); return; }
    setHint(r.error === 'relay-no-client'
      ? 'gost.exe is missing from this copy of Relay, so the relay cannot be '
        + 'reached. Download Relay again.' : r.error, true);
    return;
  }
  relay.info = r;
  // The switch-on plays once, when it is pressed - not on every repaint.
  if (on && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
    chip.classList.remove('is-switching');
    void chip.offsetWidth;
    chip.classList.add('is-switching');
  }
  relayPaintChip();
  // The times on the list are judged from wherever the exits are reached:
  // the server's with the relay on, this line's with it off.
  refreshPrefs().catch(() => {});
  if (r.reconnect && state.picked) {
    setHint(on ? `Moving the connection onto your relay, ${r.host}.`
      : 'Moving the connection off the relay.');
    choose(state.picked);
  }
});
$('relayChip').addEventListener('animationend', (e) => {
  if (e.target === $('relayChip') || e.animationName === 'relay-fill') {
    $('relayChip').classList.remove('is-switching');
  }
});

/* The sheet: a third of the window, from the bottom. */
function relaySheet(open) {
  const dlg = $('relayDlg');
  if (!open) { shut(dlg); return; }
  $('relayDlgIn').value = '';
  $('relayDlgSave').disabled = true;
  said($('relayDlgSaid'), '');
  if (!dlg.open) dlg.showModal();
  $('relayDlgIn').focus();
}

// One field, a Paste and a Save, in two places: the sheet and the screen.
function relayKeyField(input, paste, save, note, done) {
  const sync = () => { save.disabled = !input.value.trim(); };
  input.addEventListener('input', () => { sync(); said(note, ''); });
  input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !save.disabled) save.click(); });
  paste.addEventListener('click', async () => {
    let text = '';
    try { text = await navigator.clipboard.readText(); } catch (e) {
      try { text = (await window.pywebview.api.paste()) || ''; } catch (e2) { /* nothing */ }
    }
    if (text) { input.value = text.trim(); sync(); }
    input.focus();
  });
  save.addEventListener('click', async () => {
    busy(save, true);
    const r = await window.pywebview.api.setRelayKey(input.value);
    busy(save, false);
    if (!r || !r.ok) { said(note, (r && r.error) || 'That key could not be saved.', 'bad'); return; }
    relay.info = r;
    input.value = '';
    sync();
    relayPaintChip();
    // The list's times are the relay's now (Api._sync_vantage).
    refreshPrefs().catch(() => {});
    done(r);
  });
}

relayKeyField($('relayDlgIn'), $('relayDlgPaste'), $('relayDlgSave'), $('relayDlgSaid'), (r) => {
  relaySheet(false);
  const chip = $('relayChip');
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
    chip.classList.remove('is-switching');
    void chip.offsetWidth;
    chip.classList.add('is-switching');
  }
  setHint(`Relay on: the next connection goes through ${r.host}.`);
  if (state.mode === 'on' && state.picked) choose(state.picked);
});
$('relayDlgSetup').addEventListener('click', () => {
  shut($('relayDlg'));
  openPrefsAt('relay');
});
$('relayDlg').addEventListener('click', (e) => {
  // A press on the dimmed window above the sheet puts it away.
  if (e.target === $('relayDlg')) {
    const b = $('relayDlg').getBoundingClientRect();
    if (e.clientY < b.top) shut($('relayDlg'));
  }
});
$('relayDlg').addEventListener('cancel', (e) => { e.preventDefault(); shut($('relayDlg')); });

/* The settings screen. */
function relayPaintScreen() {
  const i = relay.info || {};
  $('relayEmpty').hidden = !!i.hasKey;
  $('relaySet').hidden = !i.hasKey;
  if (!i.hasKey) return;
  $('relayHost').textContent = i.host;
  $('relaySub').textContent = (i.transport === 'ss'
    ? `Shadowsocks · port ${i.port}` : `WebSocket · port ${i.port}`)
    + (i.on ? ' · on' : ' · off');
  $('relayKeyHead').textContent = `${i.keyHead || 'relay://'}…`;
  $('relayDot').classList.toggle('is-off', !i.on);
}

relayKeyField($('relayKeyIn'), $('relayKeyPaste'), $('relayKeySave'), $('relayKeySaid'), () => {
  relayPaintScreen();
  $('relayTest').click();
});

$('relayTest').addEventListener('click', async () => {
  const btn = $('relayTest');
  busy(btn, true);
  said($('relayTestSaid'), 'Reaching your server…');
  $('relayMs').textContent = '';
  const r = await window.pywebview.api.testRelay();
  busy(btn, false);
  $('relayDot').classList.toggle('is-bad', !(r && (r.ok || r.ip)));
  if (r && r.ip) $('relayMs').textContent = `${r.ms} ms`;
  if (r && r.ok) said($('relayTestSaid'), `Works. Sites see the server as ${r.ip}.`, 'good');
  else said($('relayTestSaid'), (r && r.error) || 'The server did not answer.', 'bad');
});
$('relayReplace').addEventListener('click', () => {
  $('relayEmpty').hidden = false;
  $('relayKeyIn').focus();
});
$('relayForget').addEventListener('click', async () => {
  const r = await window.pywebview.api.forgetRelayKey();
  if (!r || !r.ok) { said($('relayTestSaid'), (r && r.error) || 'Could not remove it.', 'bad'); return; }
  relay.info = r;
  said($('relayTestSaid'), '');
  $('relayMs').textContent = '';
  relayPaintScreen();
  relayPaintChip();
  refreshPrefs().catch(() => {});
});
$('relayDownload').addEventListener('click', () => {
  window.pywebview.api.openReleases((relay.info && relay.info.installUrl) || undefined);
});
$('relayCmdCopy').addEventListener('click', (e) => {
  copyText(e.currentTarget, $('relayCmd').textContent.replace(/^\$\s*/, '').trim());
});

window.addEventListener('pywebviewready', relayRefresh);
if (window.pywebview && window.pywebview.api) relayRefresh();


/* ------------------------------------------- your own proxy, not answering */

/* Said where it happened, with the way round it: "Proxy not reached -
   connect (or pin) directly this time?". Once only; the setting stays. */
function proxyAsk(anchor, where, verb, onDirect, onRetry) {
  proxyAskGone();
  const box = document.createElement('div');
  box.className = 'proxyask';
  box.id = 'proxyAsk';
  box.setAttribute('role', 'alert');
  const t = document.createElement('p');
  t.className = 'proxyask__t';
  t.append('Proxy not reached', where ? ' · ' : '');
  if (where) t.append(Object.assign(document.createElement('span'), { className: 'mono', textContent: where }));
  const say = document.createElement('p');
  say.className = 'proxyask__s';
  say.textContent = `${verb} directly this time? Your proxy setting stays as it is.`;
  const row = document.createElement('div');
  row.className = 'proxyask__row';
  const go = Object.assign(document.createElement('button'),
    { type: 'button', className: 'pillbtn', textContent: `${verb} directly` });
  const again = Object.assign(document.createElement('button'),
    { type: 'button', className: 'linkbtn', textContent: 'Retry' });
  const set = Object.assign(document.createElement('button'),
    { type: 'button', className: 'linkbtn', textContent: 'Proxy settings' });
  go.addEventListener('click', () => { proxyAskGone(); onDirect(); });
  again.addEventListener('click', () => { proxyAskGone(); onRetry(); });
  set.addEventListener('click', () => { proxyAskGone(); openPrefsAt('proxy'); });
  row.append(go, again, set);
  box.append(t, say, row);
  anchor.after(box);
  return box;
}

/* A connection cut on this PC - Windows' own 10053 and 10013, a handshake
   ended halfway - or the relay not reachable to set the exit. Most often
   it is an antivirus and the kill switch's hold fighting over the line, and
   Settings → Reset network is what clears it (it fixed 2026-12-10's). Asked
   where the proxy's question is asked, in the same box, with Retry. */
const LOCAL_CUT = /10053|10013|aborted by the software in your host|forbidden by its access permissions|cut during the secure handshake|UNEXPECTED_EOF|EOF occurred/i;

function wantsReset(err) {
  if (err.blocked || err.kind === 'cancelled' || err.kind === 'relay-blocked') return false;
  return err.kind === 'relay-api' || err.kind === 'relay-down'
    || LOCAL_CUT.test(err.detail || '');
}

function resetAsk(anchor, onRetry) {
  proxyAskGone();
  const box = document.createElement('div');
  box.className = 'proxyask';
  box.id = 'proxyAsk';
  box.setAttribute('role', 'alert');
  const t = document.createElement('p');
  t.className = 'proxyask__t';
  t.textContent = 'Tried resetting the network?';
  const say = document.createElement('p');
  say.className = 'proxyask__s';
  say.textContent = 'An antivirus and the kill switch can leave Relay\'s '
    + 'connections cut on this PC. Reset network clears that; then connect again.';
  const row = document.createElement('div');
  row.className = 'proxyask__row';
  const go = Object.assign(document.createElement('button'),
    { type: 'button', className: 'pillbtn', textContent: 'Reset network' });
  const again = Object.assign(document.createElement('button'),
    { type: 'button', className: 'linkbtn', textContent: 'Retry' });
  go.addEventListener('click', () => { proxyAskGone(); openReset(); });
  again.addEventListener('click', () => { proxyAskGone(); onRetry(); });
  row.append(go, again);
  box.append(t, say, row);
  anchor.after(box);
  return box;
}

/* Settings, at its last row, with the row called out for a moment. */
async function openReset() {
  await openPrefsAt(null);
  setTimeout(() => {
    const group = $('netReset').closest('.setgroup');
    group.scrollIntoView({ block: 'center', behavior: 'smooth' });
    $('netReset').focus({ preventScroll: true });
    group.classList.remove('is-called');
    void group.offsetWidth;
    group.classList.add('is-called');
  }, 120);
}

function proxyAskGone() {
  const old = $('proxyAsk');
  if (old) old.remove();
}

async function connectDirectOnce() {
  state.mode = 'busy';
  render();
  setStatus('CONNECTING', 'busy', 'Looking for a server', 'directly, this once');
  setHint('');
  const r = await window.pywebview.api.connect(state.picked, 'direct');
  if (!r.ok) { state.mode = 'off'; render(); }
}
