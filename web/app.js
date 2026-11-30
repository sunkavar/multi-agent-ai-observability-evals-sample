// One userId per person: a QR scan (?src=qr) always gets a new readable one (user-<n>); otherwise the ?u= link, else
// this browser's saved one, else a new random one. Kept in localStorage and the URL.
// One sessionId per page load (AgentCore needs at least 33 characters).
const ID_PATTERN = /^(?:user-[0-9]{1,12}|[A-Za-z0-9-]{8,100})$/; // same rule as chat-api
const params = new URLSearchParams(location.search);
const linked = params.get('u');
const scanned = params.get('src') === 'qr';
// Storage can be blocked (private mode, strict settings): then the ID lives in memory and in ?u= for this page.
function readSaved(key) {
  try { return localStorage.getItem(key) || ''; } catch { return ''; }
}
function save(key, value) {
  try { localStorage.setItem(key, value); } catch { /* keep it in memory (and the URL) only */ }
}
const saveUser = (id) => save('vegaseats-user', id);
const saved = readSaved('vegaseats-user');
// The next user-<n> from chat-api's counter; if that fails, user- and a random suffix so the page still works.
async function newUserId() {
  try {
    const body = '{}';
    const res = await fetch('/api/user', {
      method: 'POST',
      headers: { 'content-type': 'application/json', 'x-amz-content-sha256': await sha256Hex(body) },
      body,
    });
    const data = res.ok ? await res.json() : null;
    if (data && typeof data.userId === 'string' && ID_PATTERN.test(data.userId)) return data.userId;
  } catch { /* the fallback below */ }
  return `user-${crypto.randomUUID().slice(0, 8)}`;
}
let userId = '';
// Where this browser came from (?src=qr), sent with every turn; dropped from the URL so a shared link isn't a scan.
const SOURCE_PATTERN = /^[a-z0-9-]{1,20}$/; // same rule as chat-api
const source = readSaved('vegaseats-source') || (SOURCE_PATTERN.test(params.get('src') || '') && params.get('src')) || '';
if (source) save('vegaseats-source', source);
params.delete('src');
const sessionId = `${crypto.randomUUID()}-${Date.now()}`;
document.getElementById('session-tag').textContent = sessionId.slice(0, 8);

// `label` is what the button says again after the 1.5 s "Copied"/"Selected" feedback.
async function copyText(text, codeEl, button, label = 'Copy') {
  try {
    await navigator.clipboard.writeText(text);
    button.textContent = 'Copied';
  } catch {
    // No Clipboard API (e.g., plain http): show the full ID, selected, so it can be copied by hand.
    codeEl.textContent = text;
    const range = document.createRange();
    range.selectNodeContents(codeEl);
    const selection = getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    button.textContent = 'Selected';
  }
  setTimeout(() => { button.textContent = label; }, 1500);
}

function copyButton(text, codeEl, label) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'copy';
  button.textContent = 'Copy';
  button.setAttribute('aria-label', label);
  button.addEventListener('click', () => copyText(text, codeEl, button));
  return button;
}

// Resolved before the first turn is sent (a scan waits for /api/user).
const userReady = (async () => {
  userId = (!scanned && linked && ID_PATTERN.test(linked) && linked)
    || (!scanned && ID_PATTERN.test(saved) && saved)
    || (scanned ? await newUserId() : crypto.randomUUID());
  saveUser(userId);
  params.set('u', userId);
  history.replaceState(null, '', `${location.pathname}?${params}${location.hash}`);
  const tag = document.getElementById('user-tag');
  tag.textContent = userId.startsWith('user-') && userId.length <= 20 ? userId : userId.slice(0, 8); // readable IDs are shown whole
  document.getElementById('user-copy').replaceWith(copyButton(userId, tag, 'Copy user ID'));
})();
document.getElementById('session-copy').replaceWith(
  copyButton(sessionId, document.getElementById('session-tag'), 'Copy session ID'));
// The mark goes back to the opening screen.
const toStart = () => location.reload();
document.getElementById('home').addEventListener('click', toStart);
document.getElementById('new-chat')?.addEventListener('click', toStart);


// Share: a QR code with ?src=qr and never this browser's user ID, so each phone starts its own chat.
const shareUrl = `${location.origin}/?src=qr`;
const sharePanel = document.getElementById('share-panel');
document.getElementById('share').addEventListener('click', () => {
  const img = document.getElementById('share-qr');
  if (!img.src && typeof qrcode === 'function') {
    const qr = qrcode(0, 'M'); // smallest version that fits; M survives some glare on a projected code
    qr.addData(shareUrl);
    qr.make();
    img.src = qr.createDataURL(8, 2); // a GIF data: URL, which the page's CSP allows (img-src data:)
  }
  document.getElementById('share-url').textContent = shareUrl;
  sharePanel.showModal();
});
document.getElementById('share-close').addEventListener('click', () => sharePanel.close());
sharePanel.addEventListener('click', (e) => { if (e.target === sharePanel) sharePanel.close(); }); // click outside
const shareCopy = document.getElementById('share-copy');
shareCopy.addEventListener('click', () => copyText(shareUrl, document.getElementById('share-url'), shareCopy, 'Copy link'));

const infoToggle = document.getElementById('info-toggle');
infoToggle.addEventListener('click', () => {
  const info = document.getElementById('info');
  info.hidden = !info.hidden;
  infoToggle.setAttribute('aria-expanded', String(!info.hidden));
});

const chat = document.getElementById('chat');
const scroller = chat.parentElement; // <main> is what scrolls; the stream is the column inside it
const form = document.getElementById('ask');
const input = document.getElementById('prompt');
const send = form.querySelector('button[type=submit]');
const calmly = matchMedia('(prefers-reduced-motion: reduce)');

// The agents behind each turn, in order, as the Concierge's progress events name them.
const AGENTS = { concierge: 'Concierge', finder: 'Finder', dietary: 'Dietary', recommender: 'Recommender', menu: 'Menu' };
// One card per cuisine in data/restaurants.json; each picture is a crop of one of its dish photos (data/dish-images.zip).
const FOOD_CARDS = [
  { ask: 'American food near the Strip', name: 'American', note: 'Burgers & more',
    art: 'cuisines/american.jpg', tint: '#2b2017' },
  { ask: 'Italian near the Strip under $40', name: 'Italian', note: 'Pizza & pasta',
    art: 'cuisines/italian.jpg', tint: '#2b1a14' },
  { ask: 'Mexican near the Strip under $30', name: 'Mexican', note: 'Tacos & bold',
    art: 'cuisines/mexican.jpg', tint: '#2b2412' },
  { ask: 'Indian food near the Strip', name: 'Indian', note: 'Curry & tandoor',
    art: 'cuisines/indian.jpg', tint: '#2c1f0f' },
  { ask: 'Sushi near the Strip', name: 'Sushi', note: 'Rolls & nigiri', art: 'cuisines/sushi.jpg' },
  { ask: 'Thai food near the Strip', name: 'Thai', note: 'Noodles & curry', art: 'cuisines/thai.jpg' },
  { ask: 'Ramen near the Strip', name: 'Ramen', note: 'Rich broth', art: 'cuisines/ramen.jpg' },
  { ask: 'Steakhouse near the Strip', name: 'Steakhouse', note: 'Prime cuts',
    art: 'cuisines/steakhouse.jpg' },
  { ask: 'Korean food near the Strip', name: 'Korean', note: 'BBQ & rice', art: 'cuisines/korean.jpg' },
  { ask: 'Sichuan food near the Strip', name: 'Sichuan', note: 'Chili heat',
    art: 'cuisines/sichuan.jpg' },
  { ask: 'Vietnamese food near the Strip', name: 'Vietnamese', note: 'Pho & banh mi',
    art: 'cuisines/vietnamese.jpg' },
  { ask: 'Mediterranean food near the Strip', name: 'Mediterranean', note: 'Mezze & grill',
    art: 'cuisines/mediterranean.jpg' },
  { ask: 'French food near the Strip', name: 'French', note: 'Bistro classics', art: 'cuisines/french.jpg' },
  { ask: 'Seafood near the Strip', name: 'Seafood', note: 'Fresh catch', art: 'cuisines/seafood.jpg' },
  { ask: 'Vegan dinner near the Strip', name: 'Vegan', note: 'All plants', art: 'cuisines/vegan.jpg' },
];
// The rail above the chat bar: more asks than the cards carry, scrolled sideways.
const EXAMPLES = [
  'spicy Thai near the Bellagio under $40',
  'vegan dinner near the Strip',
  'sushi near Caesars, nut allergy',
  'open late near Fremont Street',
  'best ramen near the Venetian',
  'cheap tacos near the Strip',
  'something sweet near Caesars',
];
// The hour in Las Vegas, not this browser's, so the greeting agrees with the Concierge's "open now".
function greetingLead() {
  const hour = Number(new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Los_Angeles', hour: 'numeric', hourCycle: 'h23',
  }).format(new Date()));
  if (hour < 5) return 'Up late?';          // the small hours fall first, or they read as afternoon
  if (hour < 12) return 'Good morning.';
  if (hour < 17) return 'Good afternoon.';
  if (hour < 22) return 'Good evening.';
  return 'Up late?';
}
const GREETING_ASK = 'What are you craving?';
const GREETING_SUB = 'Tell me the cuisine, roughly where you are, and any budget or allergies.';

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function show(node) {
  chat.appendChild(node);
  node.scrollIntoView({ behavior: calmly.matches ? 'auto' : 'smooth', block: 'end' });
  return node;
}

const stamp = () => new Date().toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

// The diner's own words.
function userSays(text) {
  const node = el('div', 'msg user', text);
  node.appendChild(el('div', 'time', stamp()));
  return show(node);
}

// The Concierge: a quiet label, then the reply as plain text on the open ground (no bubble).
function replyBlock(text, extraClass) {
  const node = el('div', `reply${extraClass ? ` ${extraClass}` : ''}`);
  node.appendChild(el('p', 'label', 'Concierge'));
  const body = el('div', 'body');
  node.appendChild(body);
  node.appendChild(el('div', 'time', stamp()));
  const shown = show(node);
  paragraphs(body, text); // an empty reply leaves one text node, which is what the stream grows
  return shown;
}

// The finished reply: one paragraph per blank-line-separated block.
function paragraphs(body, text) {
  const blocks = String(text || '').split(/\n{2,}/).map((b) => b.replace(/\n+/g, ' ').trim()).filter(Boolean);
  body.textContent = '';
  if (blocks.length < 2) {
    body.classList.remove('blocks');
    body.appendChild(document.createTextNode(blocks[0] || ''));
    return;
  }
  body.classList.add('blocks');
  for (const block of blocks) body.appendChild(el('p', '', block));
}

// A chip's intent from its wording (the phrasings of `follow_ups` in app/concierge/answer.py); unknown is neutral.
function chipKind(text) {
  const t = String(text).toLowerCase();
  if (t.includes('cheaper')) return 'price';
  if (t.includes('closer')) return 'closer';
  if (t.startsWith('any cuisine')) return 'any';
  if (t.startsWith('what about')) return 'cuisine';
  if (t.startsWith('near ')) return 'area';
  return '';
}

// Chips send their text as the next message, then disappear (they belong to the turn they answer).
function chips(texts) {
  if (!texts || !texts.length) return null;
  const row = el('div', 'chips');
  for (const text of texts) {
    const kind = chipKind(text);
    const button = el('button', `chip${kind ? ` ${kind}` : ''}`, text);
    button.type = 'button';
    button.addEventListener('click', () => { input.value = text; send.click(); }); // click() also works where requestSubmit doesn't (Safari < 16)
    row.appendChild(button);
  }
  return show(row);
}

const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);
const seconds = (ms) => `${(ms / 1000).toFixed(1)} s`;
// Feet under a tenth of a mile, else miles; the same wording as the pick markdown (answer._distance).
const METRES_PER_MILE = 1609.344;
const METRES_PER_FOOT = 0.3048;
const distance = (m) => (m < METRES_PER_MILE / 10
  ? `${Math.round(m / METRES_PER_FOOT / 10) * 10} ft`
  : `${(m / METRES_PER_MILE).toFixed(1)} mi`);

// A dish photo's URL, only from this site's /images/ (the CSP allows no other image origin anyway).
function photoUrl(url) {
  try {
    const u = new URL(String(url || ''), window.location.href);
    return u.origin === window.location.origin && u.pathname.startsWith('/images/') ? u.href : '';
  } catch {
    return '';
  }
}

function card(pick) {
  const box = el('div', 'card');
  const dish = pick.dish && typeof pick.dish === 'object' && typeof pick.dish.name === 'string' ? pick.dish : null;
  const src = dish ? photoUrl(dish.image_url) : '';
  if (src) {
    const frame = el('div', 'photo-frame');
    const img = el('img', 'dish-photo');
    img.alt = dish.name;
    img.loading = 'lazy';
    img.addEventListener('error', () => frame.remove()); // a photo not uploaded (yet): no broken image on the card
    img.src = src;
    frame.appendChild(img);
    box.appendChild(frame);
  }
  const body = el('div', 'card-body');
  const top = pick.rank === 1 && !pick.listed;  // a list ("all restaurants") has no top pick
  body.appendChild(el('div', `rank${top ? ' top' : ''}`, top ? '01 · Top pick' : String(pick.rank).padStart(2, '0')));
  body.appendChild(el('h3', '', pick.name));
  const where = [[].concat(pick.cuisine || []).map(cap).join(', '), pick.neighborhood].filter(Boolean).join(' · ');
  const facts = [
    typeof pick.rating === 'number' ? `★ ${pick.rating.toFixed(1)}` : '',
    typeof pick.avg_check_usd === 'number' ? `~$${pick.avg_check_usd}` : '',
    typeof pick.distance_m === 'number' ? distance(pick.distance_m) : '',
  ].filter(Boolean).join(' · ');
  if (where) body.appendChild(el('div', 'where', where));
  if (facts) body.appendChild(el('div', 'facts', facts));
  if (pick.open_now) body.appendChild(el('span', 'tag', 'Open now'));
  else if (pick.open_now === false) body.appendChild(el('span', 'tag warn', 'Closed now'));
  if (dish) {
    const line = el('div', 'dish');
    line.append(`Try ${dish.name}${typeof dish.price_usd === 'number' ? ` · $${dish.price_usd}` : ''}`);
    if (typeof dish.why === 'string' && dish.why) line.appendChild(el('div', 'why', dish.why));
    body.appendChild(line);
  }
  box.appendChild(body);
  return box;
}

// One agent's line on the rail; `key` (concierge, finder, ...) names it.
function stepRow(state, key, text, ms) {
  const row = el('div', `step ${state}${AGENTS[key] ? ` ${key}` : ''}`);
  row.appendChild(el('span', 'dot'));
  const what = el('span');
  if (AGENTS[key]) { what.appendChild(el('span', 'who-agent', AGENTS[key])); what.append(' '); }
  what.append(text);
  row.appendChild(what);
  if (typeof ms === 'number') row.appendChild(el('span', 'ms', seconds(ms)));
  return row;
}

// While the turn runs: one line per agent, waiting, running (`step`) or done (`progress`).
function working() {
  const box = el('div', 'rail working');
  const head = el('div', 'rail-head');
  head.appendChild(el('span', '', 'Working'));
  const elapsed = el('span', 'elapsed', '0.0 s');
  head.appendChild(elapsed);
  box.appendChild(head);
  const rows = {};
  for (const key of Object.keys(AGENTS)) rows[key] = box.appendChild(stepRow('todo', key, ''));
  const started = performance.now();
  const timer = setInterval(() => { elapsed.textContent = seconds(performance.now() - started); }, 100);
  show(box);
  return {
    update(e) {
      if (!rows[e.agent]) return;
      const row = stepRow(e.type === 'progress' ? 'done' : 'run', e.agent, e.label || '', e.ms);
      rows[e.agent].replaceWith(row);
      rows[e.agent] = row;
    },
    stop() { clearInterval(timer); box.remove(); },
    elapsed: () => performance.now() - started,
  };
}

// The reply as it streams: deltas arrive in uneven bursts, so a frame loop drains a buffer to keep the text flowing.
// A new part starts the text over; the `cards` part is for text-only readers.
function liveReply() {
  let node = null;
  let body = null;
  let text = null;
  let caret = null;
  let part = null;
  let pending = '';
  let frame = null;

  const atBottom = () => scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 80;

  function follow() {
    // Never smooth: pieces land many times a second. Only follow if the diner is at the bottom, not reading above.
    if (atBottom()) node.scrollIntoView({ block: 'end' });
  }

  function pump() {
    frame = null;
    if (!pending) return;
    // Drain in about a dozen frames: far behind catches up fast, nearly caught up moves a character at a time.
    const take = Math.max(1, Math.ceil(pending.length / 12));
    text.data += pending.slice(0, take);
    pending = pending.slice(take);
    follow();
    if (pending) frame = requestAnimationFrame(pump);
  }

  function flush() {
    if (frame) { cancelAnimationFrame(frame); frame = null; }
    if (pending) { text.data += pending; pending = ''; }
  }

  return {
    add(e) {
      if (typeof e.text !== 'string' || e.part === 'cards') return;
      if (!node) {
        node = replyBlock('');
        node.setAttribute('aria-busy', 'true'); // screen readers read the reply once it's done, not every piece
        body = node.querySelector('.body');
        text = body.firstChild;
        caret = body.appendChild(el('span', 'caret'));
      }
      if (e.part !== part) {
        flush();
        text.data = '';
        part = e.part;
      }
      pending += e.text;
      // Reduced motion gets the text at once: the smoothing is motion.
      if (calmly.matches) { flush(); follow(); return; }
      if (!frame) frame = requestAnimationFrame(pump);
    },
    text: () => {
      flush();
      return text ? text.data : '';
    },
    finish(finalText) {
      if (node) {
        flush();
        if (caret) { caret.remove(); caret = null; }
        paragraphs(body, finalText); // the streamed block becomes one paragraph per block
        node.removeAttribute('aria-busy');
      }
      return node;
    },
    discard() { // a turn that failed: no half answer left on the page
      flush();
      if (!node) return;
      node.remove();
      node = null;
    },
  };
}

// chat-api's server-sent events, returned as the JSON answer's shape ({events, traceId}).
async function readStream(res, wait, live) {
  const data = { events: [], traceId: null };
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffered = '';
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffered += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');
    let end;
    while ((end = buffered.indexOf('\n\n')) >= 0) {
      const block = buffered.slice(0, end);
      buffered = buffered.slice(end + 2);
      const text = block.split('\n').filter((l) => l.startsWith('data:')).map((l) => l.slice(5).trimStart()).join('\n');
      if (!text) continue;
      const e = JSON.parse(text);
      if (e.type === 'turn') data.traceId = e.traceId;
      else if (e.type === 'error') throw new Error(e.error || 'Something went wrong. Please try again.');
      else if (e.type === 'step') wait.update(e);
      else if (e.type === 'delta') live.add(e);
      else {
        if (e.type === 'progress') wait.update(e);
        data.events.push(e);
      }
    }
  }
  return data;
}

// After the turn: the same rail, folded away under one line.
function stepsSummary(progress, totalMs) {
  if (!progress.length) return;
  const box = el('details', 'rail');
  const agents = new Set(progress.map((e) => e.agent).filter(Boolean));
  const parts = [agents.size ? `${agents.size} agent${agents.size === 1 ? '' : 's'}` : '', seconds(totalMs)];
  box.appendChild(el('summary', '', `How my team found these · ${parts.filter(Boolean).join(' · ')}`));
  for (const e of progress) box.appendChild(stepRow('done', e.agent, e.label || '', e.ms));
  show(box);
}

function traceLine(traceId) {
  if (!/^[0-9a-f]{32}$/.test(traceId || '')) return;
  const line = el('div', 'trace');
  const code = el('code', '', traceId.slice(0, 8));
  line.append('trace ', code, ' ', copyButton(traceId, code, 'Copy trace ID'));
  show(line);
}

let openChips = null; // the chips under the latest answer, removed when the diner sends the next message

function answer(data, totalMs, live) {
  const events = Array.isArray(data.events) ? data.events.filter((e) => e && typeof e === 'object') : [];
  const final = events.find((e) => e.type === 'final');
  // A final event without an answer keeps what streamed; a stream that ended without one (the turn didn't finish) doesn't.
  const fallback = final && live && live.text() ? live.text() : 'Sorry, I didn’t get an answer that time. Could you try again?';
  const text = final && final.answer ? final.answer : fallback;
  const reply = (live && live.finish(text)) || replyBlock(text);
  const picks = (final && Array.isArray(final.picks) ? final.picks : []).filter((p) => p && p.name);
  if (picks.length) {
    const row = el('div', 'cards');
    picks.forEach((p, i) => row.appendChild(card({ ...p, rank: p.rank || i + 1 })));
    const unchecked = final && Array.isArray(final.unchecked) ? final.unchecked : [];
    const first = row.firstChild.querySelector('.card-body');
    for (const item of unchecked) first.appendChild(el('span', 'tag warn', `Couldn't check ${item}`));
    show(row);
  }
  openChips = chips(final && Array.isArray(final.suggestions) ? final.suggestions.filter((s) => typeof s === 'string') : []);
  stepsSummary(events.filter((e) => e.type === 'progress'), totalMs);
  traceLine(data.traceId);
  reply.scrollIntoView({ behavior: calmly.matches ? 'auto' : 'smooth', block: 'start' }); // read from the top of the answer
}

async function sha256Hex(text) {
  // CloudFront Origin Access Control signs requests to the Lambda URL; POST bodies need their hash.
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

// HTTP/2 has no status text, and Lambda's own throttling (429) has no error body, so say something by status.
function statusMessage(status) {
  if (status === 429) return 'Lots of people are asking right now, try again in a few seconds.';
  if (status === 502 || status === 503 || status === 504) return 'The concierge is unavailable right now. Please try again.';
  return `Sorry, something went wrong on our side (HTTP ${status}). Please try again.`;
}

// The food cards under the greeting, in a sideways scroller. Tapping one sends its ask.
// It drifts on its own in a loop (a second, hidden copy of the cards makes the seam), and stops while hovered,
// focused or touched, or while the tab is hidden. Reduced motion gets a still row; swipe and the arrows work either way.
const DRIFT_PX_PER_S = 35;
const TOUCH_RESUME_MS = 2000;

function foodCards(items) {
  const rail = el('div', 'food-rail');
  const row = el('div', 'food');
  row.setAttribute('role', 'group');
  row.setAttribute('aria-label', 'Cuisines');
  const looping = !calmly.matches;
  const cardSet = (hidden) => {
    const set = el('div', 'food-set');
    if (hidden) set.setAttribute('aria-hidden', 'true');
    for (const item of items) {
      const card = el('button', 'food-card');
      card.type = 'button';
      if (hidden) card.tabIndex = -1;
      if (item.tint) card.style.setProperty('--tint', item.tint);
      const img = el('img', 'food-art');
      img.src = item.art;
      img.alt = '';
      const words = el('span', 'food-words');
      words.appendChild(el('span', 'food-name', item.name));
      words.appendChild(el('span', 'food-note', item.note));
      card.append(img, words);
      card.addEventListener('click', () => { input.value = item.ask; send.click(); });
      set.appendChild(card);
    }
    return row.appendChild(set);
  };
  const first = cardSet(false);
  const copy = looping ? cardSet(true) : null;
  if (looping) rail.classList.add('looping');
  // How far the copy sits from the original: scrolling that far looks like not moving at all.
  const loopWidth = () => (copy ? copy.offsetLeft - first.offsetLeft : 0);
  const wrap = (x) => {
    const w = loopWidth();
    if (!w) return x;
    if (x >= w) return x - w;
    if (x < 0) return x + w;
    return x;
  };

  const arrow = (dir, label) => {
    const button = el('button', `food-arrow ${dir}`, dir === 'prev' ? '\u2039' : '\u203a');
    button.type = 'button';
    button.setAttribute('aria-label', label);
    button.addEventListener('click', () => {
      const step = row.clientWidth * 0.8 * (dir === 'prev' ? -1 : 1);
      // Looping: jump to the matching spot in the other copy first, so there is always room to scroll.
      if (looping) row.scrollLeft = dir === 'prev' && row.scrollLeft < -step ? row.scrollLeft + loopWidth() : wrap(row.scrollLeft);
      row.scrollBy({ left: step, behavior: calmly.matches ? 'auto' : 'smooth' });
    });
    return button;
  };
  const prev = arrow('prev', 'More cuisines, back');
  const next = arrow('next', 'More cuisines, forward');
  // The arrows and edge fades show which way there is more to see (a loop has more both ways).
  const ends = () => {
    const start = !looping && row.scrollLeft <= 1;
    const end = !looping && row.scrollLeft + row.clientWidth >= row.scrollWidth - 1;
    prev.disabled = start;
    next.disabled = end;
    rail.classList.toggle('at-start', start);
    rail.classList.toggle('at-end', end);
  };
  row.addEventListener('scroll', ends, { passive: true });
  addEventListener('resize', ends);
  requestAnimationFrame(ends);
  // Left and right arrow keys move between the visible cards; focus scrolls the card into view.
  row.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    const to = e.key === 'ArrowLeft' ? document.activeElement.previousElementSibling : document.activeElement.nextElementSibling;
    if (to) { e.preventDefault(); to.focus(); }
  });
  rail.append(prev, row, next);
  if (!looping) return rail;

  // The drift: a float position (scrollLeft may round), picked up from wherever a swipe or arrow left the row.
  const holds = new Set();
  let pos = 0;
  let last = 0;
  let touchTimer = null;
  let shown = false;
  const hold = (why, on) => {
    if (on) holds.add(why); else holds.delete(why);
    if (!on && !holds.size) { pos = row.scrollLeft; last = 0; }
  };
  rail.addEventListener('mouseenter', () => hold('hover', true));
  rail.addEventListener('mouseleave', () => hold('hover', false));
  // Keyboard focus only: a mouse click on an arrow also focuses it, and hover covers that case.
  rail.addEventListener('focusin', (e) => { if (e.target.matches(':focus-visible')) hold('focus', true); });
  rail.addEventListener('focusout', (e) => { if (!rail.contains(e.relatedTarget)) hold('focus', false); });
  row.addEventListener('touchstart', () => { clearTimeout(touchTimer); hold('touch', true); }, { passive: true });
  row.addEventListener('touchend', () => {
    clearTimeout(touchTimer);
    touchTimer = setTimeout(() => hold('touch', false), TOUCH_RESUME_MS);
  }, { passive: true });
  document.addEventListener('visibilitychange', () => hold('hidden', document.hidden));
  const tick = (now) => {
    if (rail.isConnected) shown = true;
    else if (shown) return; // the opening screen is gone
    if (!holds.size) {
      if (last) {
        pos = wrap(pos + (DRIFT_PX_PER_S * Math.min(now - last, 100)) / 1000);
        row.scrollLeft = pos;
      }
      last = now;
    }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
  return rail;
}

// The field types example asks until the first focus, keystroke or send; reduced motion shows the first ask only.
const RESTING_PLACEHOLDER = 'Ask VegasEats\u2026';

function typedPlaceholder(asks) {
  if (calmly.matches) { input.placeholder = asks[0]; return () => {}; }
  let timer = null;
  let stopped = false;
  const later = (ms, next) => { timer = setTimeout(next, ms); };
  function cycle(i) {
    if (stopped) return;
    const ask = asks[i % asks.length];
    let shown = 0;
    const type = () => {
      if (stopped) return;
      input.placeholder = ask.slice(0, ++shown);
      if (shown < ask.length) return later(45, type);
      later(1900, erase);
    };
    const erase = () => {
      if (stopped) return;
      input.placeholder = ask.slice(0, --shown);
      if (shown > 0) return later(22, erase);
      later(350, () => cycle(i + 1));
    };
    type();
  }
  const stop = () => {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    input.placeholder = RESTING_PLACEHOLDER;
  };
  input.addEventListener('focus', stop, { once: true });
  input.addEventListener('input', stop, { once: true });
  later(700, () => cycle(0));
  return stop;
}

// The opening screen: greeting at the top, the food cards under it.
const opening = el('div', 'opening');
const greeting = el('h2', 'greeting');
greeting.appendChild(el('span', 'warm', greetingLead()));
greeting.appendChild(el('span', 'ask', GREETING_ASK));
opening.appendChild(greeting);
opening.appendChild(el('p', 'greeting-sub', GREETING_SUB));
opening.appendChild(foodCards(FOOD_CARDS));
chat.appendChild(opening);

const stopTyping = typedPlaceholder(EXAMPLES);

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (send.disabled) return; // a reply is still pending
  const prompt = input.value.trim();
  if (!prompt) return;
  input.value = '';
  input.disabled = send.disabled = true;
  stopTyping();
  opening.remove();
  if (openChips) { openChips.remove(); openChips = null; }
  userSays(prompt);
  const wait = working();
  const live = liveReply();
  await userReady;
  const body = JSON.stringify(source ? { prompt, userId, sessionId, source } : { prompt, userId, sessionId });
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: {
        'content-type': 'application/json',
        accept: 'text/event-stream, application/json', // live steps and reply text when chat-api streams
        'x-amz-content-sha256': await sha256Hex(body),
      },
      body,
    });
    let data;
    if (res.ok && /text\/event-stream/.test(res.headers.get('content-type') || '')) {
      try {
        data = await readStream(res, wait, live);
      } catch (err) {
        throw err instanceof SyntaxError || err instanceof TypeError
          ? new Error('The connection to the concierge dropped, please try again.') : err;
      }
    } else {
      try {
        data = await res.json();
      } catch {
        throw new Error(res.ok ? 'The concierge is taking too long, please try again.' : statusMessage(res.status));
      }
      if (!res.ok) throw new Error((data && data.error) || statusMessage(res.status));
    }
    const totalMs = wait.elapsed();
    wait.stop();
    answer(data || {}, totalMs, live);
  } catch (err) {
    wait.stop();
    live.discard();
    replyBlock(err instanceof TypeError ? "Sorry, I couldn't reach the concierge. Please check your connection and try again." : err.message, 'error');
  } finally {
    input.disabled = send.disabled = false;
    input.placeholder = 'Ask a follow-up…';
    input.focus();
  }
});
