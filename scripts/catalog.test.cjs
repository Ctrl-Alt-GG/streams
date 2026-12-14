const { test } = require('node:test');
const { createHash } = require('node:crypto');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const vm = require('node:vm');
const { classes, events, requests, settle, timers } = require('./fake-dom.cjs');

const script = readFileSync('src/catalog/static/catalog/js/catalog.js', 'utf8');

function element(dataset = {}) {
  return {
    textContent: '', dataset, classList: classes(), attributes: {},
    setAttribute(name, value) { this.attributes[name] = value; },
  };
}

const stream = (overrides = {}) => ({
  id: 'id', status: 'live', audio_only: false, effective_name: 'Main stage', description: '',
  ...overrides,
});
// What the page shows of a stream: the fields views.WATCHED_FIELDS names.
const fields = ['id', 'status', 'audio_only', 'effective_name', 'description'];
const shown = (item) => Object.fromEntries(fields.map((field) => [field, item[field]]));
const answer = (body) => ({ ok: true, status: 200, json: async () => body });
const detail = (source, item) => answer({ source: { status: source }, result: item });
const digest = (values) => createHash('sha256').update(JSON.stringify(values)).digest('hex');
function gridState(items) {
  const rows = [...items].sort((a, b) => a.id.localeCompare(b.id));
  return {
    membership: digest(rows.map((s) => s.id)),
    cards: digest(rows.map((s) => [s.id, s.effective_name, s.status, s.audio_only, s.tracks])),
  };
}
const list = (source, items) => answer({ source, ...gridState(items) });

// Runs catalog.js on a page showing `streams`. `poll(response)` runs one status check.
function catalogPage({ url, streams, streamPage = false, player = false, title = 'Streams' }) {
  const page = { reloads: 0, title };
  const initial = streamPage ? { url, fields, streams: streams.map(shown) }
    : { url, source: 'fresh', ...gridState(streams) };
  const clock = timers();
  const lifecycle = events();
  const network = requests();
  const warning = element({ staleMessage: 'stale', unavailableMessage: 'unavailable' });
  const names = [element(), element()];
  const label = element({ streamNameLabel: 'Player' });
  const document = {
    hidden: false,
    get title() { return page.title; },
    set title(value) { page.title = value; },
    getElementById(id) {
      return id === 'catalog-watch-state'
        ? { textContent: JSON.stringify(initial) }
        : null;
    },
    querySelector(selector) {
      return {
        '[data-stream-id]': streamPage ? element() : null,
        '[data-hls-player]': player ? element() : null,
        '[data-source-warning]': warning,
      }[selector] ?? null;
    },
    querySelectorAll(selector) {
      return { '[data-stream-name]': names, '[data-stream-name-label]': player ? [label] : [] }[selector] ?? [];
    },
  };
  const window = {
    setTimeout: clock.setTimeout,
    clearTimeout: clock.clearTimeout,
    addEventListener: lifecycle.addEventListener,
    location: { reload() { page.reloads += 1; } },
  };
  vm.runInNewContext(script, {
    document, window, AbortController, AbortSignal, fetch: network.fetch,
  });

  // Starts the next check, and returns a function that answers it.
  const startPoll = () => {
    const running = clock.runNext();
    return async (response) => {
      network.answer(response);
      await running;
      await settle();
    };
  };
  return {
    page, warning, names, label, clock, lifecycle, document, requests: network.made, startPoll,
    async poll(response) { await startPoll()(response); },
  };
}

const streamPage = (item, options = {}) => catalogPage({
  url: '/api/v1/streams/id/', streams: [item], streamPage: true, ...options,
});

test('a live stream keeps playing while the status source is unavailable or stale', async () => {
  const live = stream();
  const { page, warning, poll, requests: made } = streamPage(live, { player: true });
  await poll(detail('unavailable', stream({ status: 'unknown' })));
  assert.equal(page.reloads, 0);
  assert.equal(warning.classList.contains('hidden'), false);
  assert.equal(warning.textContent, 'unavailable');
  await poll(detail('stale', stream({ status: 'offline' })));
  assert.equal(page.reloads, 0);
  assert.equal(warning.textContent, 'stale');
  await poll(detail('fresh', live));
  assert.equal(page.reloads, 0);
  assert.equal(warning.classList.contains('hidden'), true);
  await poll(detail('fresh', stream({ status: 'offline' })));
  assert.equal(page.reloads, 1);
  assert.deepEqual(made, Array(4).fill('/api/v1/streams/id/'));
});

test('a stream page whose status was unknown reloads once a fresh source confirms it', async () => {
  const { page, poll } = streamPage(stream({ status: 'unknown' }));
  await poll(detail('unavailable', stream({ status: 'unknown' })));
  assert.equal(page.reloads, 0);
  await poll(detail('fresh', stream()));
  assert.equal(page.reloads, 1);
});

test('a renamed stream keeps playing under its new name', async () => {
  const { page, names, label, poll } = streamPage(stream(), {
    player: true, title: 'Main stage | Streams',
  });
  await poll(detail('fresh', stream({ effective_name: 'Grand final', description: 'Best of five' })));
  assert.equal(page.reloads, 0);
  assert.equal(page.title, 'Grand final | Streams');
  assert.deepEqual(names.map((name) => name.textContent), ['Grand final', 'Grand final']);
  assert.equal(label.attributes['aria-label'], 'Player: Grand final');
});

test('a stream page without a player reloads for a new description', async () => {
  const offline = stream({ status: 'offline' });
  const { page, poll } = streamPage(offline);
  await poll(detail('fresh', { ...offline, description: 'Back at 18:00' }));
  assert.equal(page.reloads, 1);
});

test('a stream page reloads when the stream is hidden or deleted', async () => {
  const { page, poll, clock } = streamPage(stream(), { player: true });
  await poll({ ok: false, status: 404, json: async () => ({}) });
  assert.equal(page.reloads, 1);
  assert.equal(clock.pending.length, 0);
});

test('the home page reloads for channels that come or go, and for fresh changes', async () => {
  const first = stream({ id: 'a' });
  const second = stream({ id: 'b', status: 'offline' });
  const home = () => catalogPage({ url: '/catalog-state/', streams: [first, second] });
  let { page, poll } = home();
  await poll(list('unavailable', [{ ...first, status: 'unknown' }, { ...second, status: 'unknown' }]));
  assert.equal(page.reloads, 0);
  await poll(list('fresh', [first, { ...second, status: 'live' }]));
  assert.equal(page.reloads, 1);
  ({ page, poll } = home());
  await poll(list('stale', [first]));
  assert.equal(page.reloads, 1);
  let made;
  ({ page, poll, requests: made } = home());
  await poll(list('stale', [first, second, stream({ id: 'c' })]));
  assert.equal(page.reloads, 1);
  assert.deepEqual(made, ['/catalog-state/']);
});

test('polling backs off while the API fails, and returns to its pace after an answer', async () => {
  const { page, poll, clock } = streamPage(stream(), { player: true });
  await poll({ ok: false, status: 503 });
  assert.equal(clock.pending.at(-1).delay, 20000);
  await poll({ ok: false, status: 503 });
  assert.equal(clock.pending.at(-1).delay, 40000);
  await poll(detail('fresh', stream()));
  assert.equal(clock.pending.at(-1).delay, 10000);
  assert.equal(page.reloads, 0);
});

test('an answer that is not the API\'s is waited out like an outage', async () => {
  const { page, poll, clock } = catalogPage({ url: '/catalog-state/', streams: [stream()] });
  await poll(answer({ detail: 'Service unavailable' }));
  assert.equal(page.reloads, 0);
  assert.equal(clock.pending.at(-1).delay, 20000);
});

test('an answer that arrives after the page was left changes nothing', async () => {
  const { page, clock, lifecycle, startPoll, names } = streamPage(stream(), { player: true });
  const answerLate = startPoll();
  lifecycle.dispatch('pagehide');
  await answerLate(detail('fresh', stream({ status: 'offline', effective_name: 'Other' })));
  assert.equal(page.reloads, 0);
  assert.equal(names[0].textContent, '');
  assert.equal(clock.pending.length, 0);
});

test('an answer that is read after the page was left changes nothing', async () => {
  const { page, clock, lifecycle, startPoll } = streamPage(stream(), { player: true });
  let readBody;
  const body = new Promise((resolve) => { readBody = resolve; });
  const answerNow = startPoll();
  const answered = answerNow({ ok: true, status: 200, json: () => body });
  await settle();
  lifecycle.dispatch('pagehide');
  readBody({ source: { status: 'fresh' }, result: stream({ status: 'offline' }) });
  await answered;
  assert.equal(page.reloads, 0);
  assert.equal(clock.pending.length, 0);
});

test('coming back from the back/forward cache runs exactly one polling loop', async () => {
  const { page, clock, lifecycle, startPoll, requests: made } = streamPage(stream(), { player: true });
  const answerBeforeLeaving = startPoll();
  lifecycle.dispatch('pagehide');
  lifecycle.dispatch('pageshow', { persisted: true });
  assert.equal(clock.pending.length, 1);
  assert.equal(clock.pending[0].delay, 0);
  const answerRestored = startPoll();
  await answerBeforeLeaving(detail('fresh', stream({ status: 'offline' })));
  assert.equal(page.reloads, 0);
  await answerRestored(detail('fresh', stream()));
  assert.equal(page.reloads, 0);
  assert.equal(clock.pending.length, 1);
  assert.equal(clock.pending[0].delay, 10000);
  assert.equal(made.length, 2);
});

test('replacement tokens in a new title are literal while a stream plays', async () => {
  const { page, names, label, poll } = streamPage(stream(), {
    player: true, title: 'Main stage | Streams',
  });
  const name = '$& $$ $` $\'';
  await poll(detail('fresh', stream({ effective_name: name })));
  assert.equal(page.title, name + ' | Streams');
  assert.equal(page.reloads, 0);
  assert.equal(label.attributes['aria-label'], 'Player: ' + name);
  assert.equal(names[0].textContent, name);
});

test('description and observation age never refresh the grid', async () => {
  const { page, poll } = catalogPage({ url: '/catalog-state/', streams: [stream()] });
  await poll(list('fresh', [stream({ description: 'new', observed_at: 'later' })]));
  assert.equal(page.reloads, 0);
});

test('a change of resolution refreshes the grid when fresh again', async () => {
  const hd = stream({ tracks: [['H264', 1280, 720]] });
  const full = stream({ tracks: [['H264', 1920, 1080]] });
  const { page, poll, warning } = catalogPage({ url: '/catalog-state/', streams: [hd] });
  await poll(list('stale', [full]));
  assert.equal(page.reloads, 0);
  assert.equal(warning.textContent, 'stale');
  await poll(list('fresh', [full]));
  assert.equal(page.reloads, 1);
});

test('malformed grid checks change neither warning nor cards', async () => {
  const { page, poll, warning, clock } = catalogPage({ url: '/catalog-state/', streams: [stream()] });
  const state = { source: 'stale', ...gridState([]) };
  await poll(answer({ ...state, membership: 'short' }));
  await poll(answer({ ...state, cards: null }));
  await poll(answer({ ...state, source: 'unknown' }));
  await poll({ ok: true, json: async () => JSON.parse('<html>') });
  assert.equal(page.reloads, 0);
  assert.equal(warning.textContent, '');
  assert.equal(clock.pending[0].delay, 60000);
  await poll(list('unavailable', []));
  assert.equal(page.reloads, 1);
});

test('hidden grids skip requests and restart once after restoration', async () => {
  const grid = catalogPage({ url: '/catalog-state/', streams: [stream()] });
  grid.document.hidden = true;
  await grid.clock.runNext();
  assert.equal(grid.requests.length, 0);
  grid.document.hidden = false;
  const late = grid.startPoll();
  grid.lifecycle.dispatch('pagehide');
  grid.lifecycle.dispatch('pageshow', { persisted: true });
  assert.equal(grid.clock.pending.length, 1);
  assert.equal(grid.clock.pending[0].delay, 0);
  await late(list('fresh', []));
  await grid.poll(list('fresh', [stream()]));
  assert.equal(grid.page.reloads, 0);
  assert.equal(grid.clock.pending.length, 1);
  assert.equal(grid.clock.pending[0].delay, 10000);
});

test('a fresh change from audio to video replaces the player', async () => {
  const { page, poll } = streamPage(stream({ audio_only: true }), { player: true });
  await poll(detail('stale', stream()));
  assert.equal(page.reloads, 0);
  await poll(detail('fresh', stream()));
  assert.equal(page.reloads, 1);
});
