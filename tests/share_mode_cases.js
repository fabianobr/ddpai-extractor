const assert = require('assert');
const S = require('../web/share-mode.js');
const SID = 'AbCdEfGhIjKlMnOpQrStUv';   // 22 chars

const cases = {
    hash() {
        assert.deepStrictEqual(S.parseHash('#a-' + SID), {kind: 'open', id: SID});
        assert.deepStrictEqual(S.parseHash('#p-' + SID), {kind: 'private', id: SID});
        assert.deepStrictEqual(S.parseHash('#a-abc'), {kind: 'invalid'});
        assert.deepStrictEqual(S.parseHash('#p-' + SID + 'x'), {kind: 'invalid'});
        for (const h of ['', '#', '#viagem-20260101', '#x-' + SID]) assert.deepStrictEqual(S.parseHash(h), {kind: 'none'});
        assert.strictEqual(S.hashFor({id: SID, visibility: 'open'}), '#a-' + SID);
        assert.strictEqual(S.hashFor({id: SID, visibility: 'private'}), '#p-' + SID);
    },
    urls() {
        assert.strictEqual(S.isShareKey('a/' + SID + '.json'), true);
        assert.strictEqual(S.isShareKey('p/v/' + SID + '_rear.mp4'), true);
        for (const bad of ['../../x', 'https://evil/x', '/etc/passwd', 'a/v/x.mp4', 'a/v/' + SID + '_side.mp4',
                           'b/' + SID + '.json', 'a/' + SID + '.json?x', null, undefined, 42])
            assert.strictEqual(S.isShareKey(bad), false, String(bad));
        assert.strictEqual(S.assetUrl('merged_videos/1_front.mp4', false), '../merged_videos/1_front.mp4');
        assert.strictEqual(S.assetUrl(null, false), null);
        assert.strictEqual(S.assetUrl('a/v/' + SID + '_front.mp4', true), '/a/v/' + SID + '_front.mp4');
        assert.strictEqual(S.assetUrl('../../x', true), null);
        assert.strictEqual(S.loginUrl(SID), '/p/entrar?volta=p-' + SID);
        assert.strictEqual(S.loginUrl(null), '/p/entrar');
        assert.strictEqual(S.loginUrl('../x'), '/p/entrar');
    },
    boot() {
        assert.deepStrictEqual(S.bootPlan(null, '#a-' + SID), {source: 'local', url: '../data/trips.json'});
        assert.deepStrictEqual(S.bootPlan({}, ''), {source: 'local', url: '../data/trips.json'});
        const share = {mode: 'share'};
        assert.deepStrictEqual(S.bootPlan(share, '#a-' + SID), {source: 'open', id: SID, url: '/a/' + SID + '.json'});
        assert.deepStrictEqual(S.bootPlan(share, '#p-' + SID), {source: 'index', id: SID, url: '/p/index.json'});
        assert.deepStrictEqual(S.bootPlan(share, ''), {source: 'index', id: null, url: '/p/index.json'});
        assert.deepStrictEqual(S.bootPlan(share, '#a-bad'), {source: 'missing'});
    },
    outcome() {
        assert.strictEqual(S.fetchOutcome({ok: false, status: 0, type: 'opaqueredirect'}), 'login');
        assert.strictEqual(S.fetchOutcome({ok: false, status: 403, type: 'basic'}), 'login');
        assert.strictEqual(S.fetchOutcome({ok: false, status: 401, type: 'basic'}), 'login');
        assert.strictEqual(S.fetchOutcome({ok: false, status: 404, type: 'basic'}), 'missing');
        assert.strictEqual(S.fetchOutcome({ok: true, status: 200, type: 'basic'}), 'ok');
        assert.strictEqual(S.fetchOutcome({ok: false, status: 500, type: 'basic'}), 'error');
    },
    initial() {
        const a = {id: SID, start_timestamp: '2026-01-01T10:00:00Z'};
        const b = {id: 'ZyXwVuTsRqPoNmLkJiHgFe', start_timestamp: '2026-01-02T10:00:00Z'};
        const c = {id: 'AAAAAAAAAAAAAAAAAAAAAA', start_timestamp: null};
        assert.deepStrictEqual(S.selectInitial([], null), {kind: 'empty'});
        assert.deepStrictEqual(S.selectInitial([a, b, c], null), {kind: 'ok', index: 1});   // mais recente
        assert.deepStrictEqual(S.selectInitial([a, b, c], SID), {kind: 'ok', index: 0});
        assert.deepStrictEqual(S.selectInitial([c], null), {kind: 'ok', index: 0});         // sem data
        assert.deepStrictEqual(S.selectInitial([a, b], 'QQQQQQQQQQQQQQQQQQQQQQ'), {kind: 'missing'});
        assert.deepStrictEqual(S.selectInitial([], SID), {kind: 'missing'});
    },
    escape() {
        assert.strictEqual(S.escapeHtml('<img src=x onerror="a()">&\'b\''), '&lt;img src=x onerror=&quot;a()&quot;&gt;&amp;&#39;b&#39;');
        assert.strictEqual(S.escapeHtml('Serra 1'), 'Serra 1');
        assert.strictEqual(S.escapeHtml(null), '');
        assert.strictEqual(S.escapeHtml(5), '5');
    },
    titles() {
        assert.strictEqual(S.displayTitle({title: '  Serra  '}, 'x'), 'Serra');
        for (const t of [undefined, null, '', '   ', 5]) assert.strictEqual(S.displayTitle({title: t}, 'Fallback'), 'Fallback');
    },
};

const group = process.argv[2];
if (!cases[group]) {
    console.error('Unknown group: ' + group + ' (expected one of: ' + Object.keys(cases).join(', ') + ')');
    process.exit(2);
}
cases[group]();
