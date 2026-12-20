// Filter language for the groups page. Pure functions, no DOM, so node can test it
// (tests/js/groupfilter.test.js).
//
//   us                 2–3 letter country codes match whole labels, with aliases:
//                      "us" matches "US | Sports" and "USA News" but not "Music"
//   sports             anything else matches as plain text
//   us sports          words in one term must all match
//   us, uk             commas mean OR
//   -news              a leading minus excludes (applies to the whole query)
//   hide usa / show sports   command: Enter applies it to what the filter shows
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CoalFilter = api;
})(typeof self !== 'undefined' ? self : this, function () {
  // Countries commonly seen in IPTV group names. The first entry is the key.
  const COUNTRY_ALIASES = [
    ['us', 'usa', 'united states', 'united states of america'],
    ['uk', 'gb', 'gbr', 'united kingdom', 'great britain', 'britain', 'england'],
    ['ca', 'can', 'canada'],
    ['mx', 'mex', 'mexico'],
    ['br', 'bra', 'brazil', 'brasil'],
    ['ar', 'arg', 'argentina'],
    ['co', 'col', 'colombia'],
    ['cl', 'chl', 'chile'],
    ['pe', 'per', 'peru'],
    ['es', 'esp', 'spain', 'espana'],
    ['pt', 'por', 'prt', 'portugal'],
    ['fr', 'fra', 'france'],
    ['de', 'deu', 'ger', 'germany', 'deutschland'],
    ['it', 'ita', 'italy', 'italia'],
    ['nl', 'nld', 'netherlands', 'holland'],
    ['be', 'bel', 'belgium'],
    ['ch', 'che', 'sui', 'switzerland'],
    ['at', 'aut', 'austria'],
    ['se', 'swe', 'sweden'],
    ['no', 'nor', 'norway'],
    ['dk', 'den', 'dnk', 'denmark'],
    ['fi', 'fin', 'finland'],
    ['pl', 'pol', 'poland'],
    ['gr', 'grc', 'greece'],
    ['tr', 'tur', 'turkey', 'turkiye'],
    ['ie', 'irl', 'ireland'],
    ['ru', 'rus', 'russia'],
    ['ua', 'ukr', 'ukraine'],
    ['ro', 'rou', 'romania'],
    ['al', 'alb', 'albania'],
    ['rs', 'srb', 'serbia'],
    ['hr', 'hrv', 'croatia'],
    ['in', 'ind', 'india'],
    ['pk', 'pak', 'pakistan'],
    ['bd', 'bgd', 'bangladesh'],
    ['ph', 'phl', 'phi', 'philippines'],
    ['au', 'aus', 'australia'],
    ['nz', 'nzl', 'new zealand'],
    ['za', 'zaf', 'rsa', 'south africa'],
    ['ng', 'nga', 'nigeria'],
    ['eg', 'egy', 'egypt'],
    ['ma', 'mar', 'morocco'],
    ['sa', 'ksa', 'sau', 'saudi', 'saudi arabia'],
    ['ae', 'uae', 'are', 'emirates', 'united arab emirates'],
    ['il', 'isr', 'israel'],
    ['ir', 'irn', 'iran'],
    ['jp', 'jpn', 'japan'],
    ['kr', 'kor', 'korea', 'south korea'],
    ['cn', 'chn', 'china'],
    ['vn', 'vnm', 'vietnam'],
    ['th', 'tha', 'thailand'],
  ];
  // Every other ISO 3166 two-letter code (plus Kosovo) still matches as a whole word.
  const ISO2 = ('ad af ag ai aq as aw ax az ba bb bf bg bh bi bj bl bm bn bo bq bs bt bv bw by bz cc cd cf cg ci ' +
    'ck cm cr cu cv cw cx cy cz dj dm do dz ec ee eh er et fj fk fm fo ga gd ge gf gg gh gi gl gm gn gp gq gs gt ' +
    'gu gw gy hk hm hn ht hu id im io iq is je jm jo ke kg kh ki km kn kp kw ky kz la lb lc li lk lr ls lt lu lv ' +
    'ly mc md me mf mg mh mk ml mm mn mo mp mq mr ms mt mu mv mw my mz na nc ne nf ni np nr nu om pa pf pg pm pn ' +
    'pr ps pw py qa re rw sb sc sd sg sh si sj sk sl sm sn so sr ss st sv sx sy sz tc td tf tg tj tk tl tm tn to ' +
    'tt tv tw tz ug um uy uz va vc ve vg vi vu wf ws xk ye yt zm zw').split(' ');
  // Short codes that are also English words: not taken as a country when they start
  // a group name without a separator ("IN PLAY"), only with one ("IN | Star").
  const BARE_WORDS = new Set('it in no be at do me my to so is am as by id la al ma pe co'.split(' '));

  const aliasToKey = new Map();
  const keyToAliases = new Map();
  for (const [key, ...rest] of COUNTRY_ALIASES) {
    keyToAliases.set(key, [key, ...rest]);
    for (const a of [key, ...rest]) aliasToKey.set(a, key);
  }
  for (const c of ISO2) {
    if (!aliasToKey.has(c)) { aliasToKey.set(c, c); keyToAliases.set(c, [c]); }
  }
  const MULTI = [...aliasToKey.keys()]
    .filter(a => a.includes(' '))
    .sort((a, b) => b.length - a.length)
    .map(a => [new RegExp(`(^|\\s)(-?)${a}(?=\\s|$)`, 'g'), aliasToKey.get(a)]);
  const NAMES = new Map([...keyToAliases].map(([k, as]) => {
    const name = as.filter(a => a.length > 3).sort((a, b) => b.length - a.length)[0];
    return [k, name ? name.replace(/\b\w/g, c => c.toUpperCase()) : k.toUpperCase()];
  }));

  function fold(s) {
    return String(s ?? '').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  }

  // Precompute once per group name.
  function prepare(name) {
    const text = fold(name);
    const words = text.split(/[^\p{L}\p{N}]+/u).filter(Boolean);
    return {text, padded: ' ' + words.join(' ') + ' '};
  }

  function countryKey(tok) {
    if (tok.startsWith('@')) return tok.slice(1);
    return aliasToKey.get(tok) ?? null;
  }

  function makeMatcher(tok) {
    const key = countryKey(tok);
    if (key) {
      const needles = keyToAliases.get(key).map(a => ` ${a} `);
      // A full name like "canada" also matches as text ("CANADAHD").
      const sub = !tok.startsWith('@') && tok.length >= 4 ? tok : null;
      return L => needles.some(n => L.padded.includes(n)) || (sub !== null && L.text.includes(sub));
    }
    return L => L.text.includes(tok);
  }

  function splitCommand(raw) {
    const m = String(raw ?? '').match(/^\s*(hide|show)\s+(.*\S)\s*$/i);
    return m ? {command: m[1].toLowerCase(), query: m[2]} : {command: null, query: String(raw ?? '').trim()};
  }

  function parse(raw) {
    const {command, query} = splitCommand(raw);
    const terms = [];
    const excludes = [];
    for (let part of fold(query).split(',')) {
      part = part.trim().replace(/\s+/g, ' ');
      for (const [re, key] of MULTI) part = part.replace(re, `$1$2@${key}`);
      const inc = [];
      for (const tok of part.split(' ')) {
        if (!tok || tok === '-') continue;
        if (tok.startsWith('-')) excludes.push(makeMatcher(tok.slice(1)));
        else inc.push(makeMatcher(tok));
      }
      if (inc.length) terms.push(inc);
    }
    return {command, query, terms, excludes, active: terms.length + excludes.length > 0};
  }

  function matches(parsed, label) {
    if (parsed.excludes.some(f => f(label))) return false;
    if (!parsed.terms.length) return true;
    return parsed.terms.some(term => term.every(f => f(label)));
  }

  // Country prefixes like "US|", "UK:", "|AR|", "[DE]", "USA SPORTS".
  const PREFIX = /^\s*[[(|]?\s*(\p{L}{2,3})\s*[\])|:\-–—]/u;
  const BARE = /^\s*(\p{L}{2,3})\s/u;
  const CURATED = new Set(COUNTRY_ALIASES.flat().filter(a => a.length <= 3));

  function detectPrefixes(names, minCount = 2) {
    const found = new Map();
    for (const name of names) {
      const f = fold(name);
      let code = (f.match(PREFIX) || [])[1];
      if (!code || !aliasToKey.has(code)) {
        code = (f.match(BARE) || [])[1];
        if (!code || !CURATED.has(code) || BARE_WORDS.has(code)) continue;
      }
      const key = aliasToKey.get(code);
      const entry = found.get(key) || {key, count: 0, raw: new Map()};
      entry.count++;
      entry.raw.set(code, (entry.raw.get(code) || 0) + 1);
      found.set(key, entry);
    }
    return [...found.values()]
      .filter(e => e.count >= minCount)
      .map(e => ({
        key: e.key,
        count: e.count,
        label: [...e.raw].sort((a, b) => b[1] - a[1])[0][0].toUpperCase(),
        title: NAMES.get(e.key),
      }))
      .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label));
  }

  // Which country each comma term is, if a term is just a country.
  function termKey(term) {
    let t = fold(term).trim().replace(/\s+/g, ' ');
    for (const [re, key] of MULTI) t = t.replace(re, `$1$2@${key}`);
    return /^\S+$/.test(t) && !t.startsWith('-') ? countryKey(t) : null;
  }

  function activeKeys(raw) {
    return new Set(splitCommand(raw).query.split(',').map(termKey).filter(Boolean));
  }

  // Add a country as an OR term, or take it out if it is already there. Keeps a command.
  function toggleTerm(raw, key, label) {
    raw = String(raw ?? '');
    const m = raw.match(/^\s*(hide|show)\s+/i);
    const prefix = m ? m[0] : '';
    const parts = raw.slice(prefix.length).split(',').map(s => s.trim()).filter(Boolean);
    const i = parts.findIndex(p => termKey(p) === key);
    if (i >= 0) parts.splice(i, 1);
    else parts.push(String(label || key).toLowerCase());
    return prefix + parts.join(', ');
  }

  return {parse, prepare, matches, detectPrefixes, activeKeys, toggleTerm, splitCommand};
});
