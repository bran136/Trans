/* Run the translation page's actual network handlers against synthetic responses. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
function part(start, end, file = 'app.js') {
  const source = fs.readFileSync(path.join(__dirname, '../static', file), 'utf8');
  const from = source.indexOf(start), to = source.indexOf(end, from);
  assert(from >= 0 && to > from);
  return source.slice(from, to);
}

test('an authorization or input rejection cannot send the text to Google again', async () => {
  let fallback = 0;
  const context = vm.createContext({ CSRF_TOKEN: 'fixture',
    translateGoogleFromClient: async () => { fallback++; return { text: 'ok' }; } });
  vm.runInContext(part('async function api(', 'function renderLanguages(') +
    part('async function translateGoogle(', 'async function translateDeepSeek('), context);
  for (const status of [400, 401, 403, 413, 429, 503]) {
    context.fetch = async () => ({ ok: false, status, json: async () => null });
    await assert.rejects(context.translateGoogle('Hello', 'en', 'zh'), { status });
  }
  assert.equal(fallback, 0);
  context.fetch = async () => ({ ok: false, status: 502, json: async () => ({error:'upstream'}) });
  assert.equal((await context.translateGoogle('Hello', 'en', 'zh')).text, 'ok');
  assert.equal(fallback, 1);
});

test('PDF service credentials can only be cleared after an explicit confirmation', async () => {
  const config = {endpoint:'http://127.0.0.1:4000'};
  const body = {endpoint:'http://127.0.0.1:5000'};
  let accepted = false;
  const requests = [];
  const context = vm.createContext({ config, $:() => ({open:true}),
    confirmAction:async () => accepted,
    api:async (_, options) => {
      const payload = JSON.parse(options.body);
      requests.push(payload);
      if (!payload.clear_service_token) throw Object.assign(Error(), {code:'service_token_change'});
      return {config:body};
    },
  });
  vm.runInContext(part('async function savePdfSettings(', "$('settingsForm').addEventListener", 'pdf-translation.js'), context);
  const guarded = {...body, previous_endpoint:config.endpoint};
  assert.equal(await context.savePdfSettings(body), null);
  assert.deepEqual(requests, [guarded]);
  accepted = true;
  await context.savePdfSettings(body);
  assert.deepEqual(requests, [guarded, guarded, {...guarded, clear_service_token:true}]);
});

test('balance follows current settings, tab visibility and the remaining server cache lifetime', async () => {
  const timers = new Map(), pending = [];
  const state = {config:{ deepseek:{ enabled:true, api_key_configured:false } }};
  const context = vm.createContext({ state, document: {hidden:false}, renderDeepSeekBalance() {},
    window:{clearTimeout:id => timers.delete(id), setTimeout:(fn, ms) => { timers.set(fn,ms); return fn; }},
    api: () => new Promise(resolve => pending.push(resolve)) });
  vm.runInContext(part('async function loadDeepSeekBalance(', 'function renderResults('), context);
  context.startBalanceRefresh();
  state.config.deepseek = {enabled:false, api_key_configured:true};
  context.startBalanceRefresh();
  state.config.deepseek = {enabled:true, api_key_configured:true};
  context.document.hidden = true;
  context.startBalanceRefresh();
  assert.equal(pending.length, 0);
  context.document.hidden = false;
  context.refreshBalanceWhenVisible();
  context.refreshBalanceWhenVisible();
  assert.equal(pending.length, 1);
  state.config.deepseek = {...state.config.deepseek};
  const newer = context.loadDeepSeekBalance();
  pending[1]({balance:{total_balance:'2'}, refresh_after:150});
  await newer;
  pending[0]({balance:{total_balance:'8'}, refresh_after:600});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(state.deepseekBalance.total_balance, '2');
  assert.deepEqual([...timers.values()], [150000]);
});
