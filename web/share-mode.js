(function (root) {
    const SHARE_ID = /^[A-Za-z0-9_-]{22}$/;
    const SHARE_KEY = /^[ap]\/(?:v\/[A-Za-z0-9_-]{22}_(?:front|rear)\.mp4|[A-Za-z0-9_-]{22}\.json)$/;

    function parseHash(hash) {
        const h = typeof hash === 'string' ? hash : '';
        const m = /^#([ap])-(.*)$/.exec(h);
        if (m) {
            if (!SHARE_ID.test(m[2])) return {kind: 'invalid'};
            return {kind: m[1] === 'a' ? 'open' : 'private', id: m[2]};
        }
        return {kind: 'none'};
    }

    function isShareKey(key) {
        return typeof key === 'string' && SHARE_KEY.test(key);
    }

    function assetUrl(path, shared) {
        if (!shared) return path ? '../' + path : null;
        return isShareKey(path) ? '/' + path : null;
    }

    function bootPlan(config, hash) {
        if (!config || config.mode !== 'share') return {source: 'local', url: '../data/trips.json'};
        const parsed = parseHash(hash);
        if (parsed.kind === 'open') return {source: 'open', id: parsed.id, url: '/a/' + parsed.id + '.json'};
        if (parsed.kind === 'private') return {source: 'index', id: parsed.id, url: '/p/index.json'};
        if (parsed.kind === 'none') return {source: 'index', id: null, url: '/p/index.json'};
        return {source: 'missing'};
    }

    function fetchOutcome(res) {
        if (res.type === 'opaqueredirect' || res.status === 401 || res.status === 403) return 'login';
        if (res.status === 404 || res.status === 410) return 'missing';
        if (res.ok) return 'ok';
        return 'error';
    }

    function loginUrl(id) {
        return typeof id === 'string' && SHARE_ID.test(id) ? '/p/entrar?volta=p-' + id : '/p/entrar';
    }

    function hashFor(item) {
        return (item.visibility === 'open' ? '#a-' : '#p-') + item.id;
    }

    function displayTitle(trip, fallback) {
        const t = trip && trip.title;
        return typeof t === 'string' && t.trim() !== '' ? t.trim() : fallback;
    }

    // Texto livre do dono (título, rótulo) nunca entra em innerHTML sem passar por aqui.
    function escapeHtml(value) {
        return String(value === null || value === undefined ? '' : value).replace(/[&<>"']/g, ch =>
            ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[ch]));
    }

    // Primeira entrada a mostrar: a do link (id) ou a mais recente. Id pedido e ausente: 'missing'.
    function selectInitial(items, id, startMs) {
        const start = typeof startMs === 'function' ? startMs : (item => Date.parse(item.start_timestamp));
        if (id) {
            const found = items.findIndex(item => item.id === id);
            return found >= 0 ? {kind: 'ok', index: found} : {kind: 'missing'};
        }
        if (!items.length) return {kind: 'empty'};
        let newest = 0;
        items.forEach((item, i) => {
            if ((start(item) || 0) > (start(items[newest]) || 0)) newest = i;
        });
        return {kind: 'ok', index: newest};
    }

    const api = {
        parseHash,
        isShareKey,
        assetUrl,
        bootPlan,
        fetchOutcome,
        loginUrl,
        hashFor,
        displayTitle,
        selectInitial,
        escapeHtml
    };

    if (typeof module !== 'undefined' && module.exports) module.exports = api;
    else root.ShareMode = api;
})(typeof window === 'undefined' ? globalThis : window);
