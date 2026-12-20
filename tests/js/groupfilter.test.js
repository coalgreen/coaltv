// Run with: node --test tests/js/
const test = require('node:test');
const assert = require('node:assert/strict');
const F = require('../../app/static/groupfilter.js');

const NAMES = [
  'US | Sports', 'USA News', 'Music', 'US: Entertainment', 'UK: Sports', 'UK| News', 'GB Movies',
  '|AR| Arabic', '|AR| Movies', 'Arabic Kids', 'Canada Sports', 'CA| Sports', 'DE: Bundesliga',
  'PPV EVENTS', 'USA SPORTS', 'United States Locals', 'IN PLAY', 'IN PLAY 2', 'NBA - Pass', 'NBA - League',
  'España Deportes', 'ES| Movistar',
];

function run(q) {
  const p = F.parse(q);
  return NAMES.filter(n => F.matches(p, F.prepare(n)));
}

test('2–3 letter country codes match whole labels, with aliases', () => {
  assert.deepEqual(run('us'),
    ['US | Sports', 'USA News', 'US: Entertainment', 'USA SPORTS', 'United States Locals']);
  assert.ok(!run('us').includes('Music'));
  assert.deepEqual(run('usa'), run('us'));
  assert.deepEqual(run('united states'), run('us'));
  assert.deepEqual(run('uk'), ['UK: Sports', 'UK| News', 'GB Movies']);
  assert.deepEqual(run('gb'), run('uk'));
  assert.deepEqual(run('ar'), ['|AR| Arabic', '|AR| Movies']);
  assert.deepEqual(run('spain'), ['España Deportes', 'ES| Movistar']);
});

test('full country names also match as text', () => {
  assert.deepEqual(run('canada'), ['Canada Sports', 'CA| Sports']);
});

test('other words match as text', () => {
  assert.deepEqual(run('arab'), ['|AR| Arabic', 'Arabic Kids']);
  assert.deepEqual(run('nba'), ['NBA - Pass', 'NBA - League']);
});

test('words in a term are ANDed, commas OR, minus excludes everywhere', () => {
  assert.deepEqual(run('us sports'), ['US | Sports', 'USA SPORTS']);
  assert.deepEqual(run('us, uk'), [...run('us'), ...run('uk')].sort((a, b) => NAMES.indexOf(a) - NAMES.indexOf(b)));
  assert.deepEqual(run('us, uk -news -sports'), ['US: Entertainment', 'GB Movies', 'United States Locals']);
  assert.deepEqual(run('-us').length, NAMES.length - run('us').length);
  assert.ok(!run('sports -united states').includes('USA SPORTS'));
});

test('empty query matches everything', () => {
  assert.equal(run('').length, NAMES.length);
  assert.equal(F.parse('  ').active, false);
});

test('commands', () => {
  assert.deepEqual(F.splitCommand('hide usa'), {command: 'hide', query: 'usa'});
  assert.deepEqual(F.splitCommand('Show sports, -uk '), {command: 'show', query: 'sports, -uk'});
  assert.equal(F.splitCommand('hide').command, null);
  assert.equal(F.splitCommand('hide ').command, null);
  const p = F.parse('hide usa');
  assert.equal(p.command, 'hide');
  assert.ok(F.matches(p, F.prepare('US | Sports')));
  assert.ok(!F.matches(p, F.prepare('Music')));
});

test('prefix chips', () => {
  const chips = F.detectPrefixes(NAMES);
  const byKey = Object.fromEntries(chips.map(c => [c.key, c]));
  assert.equal(byKey.us.count, 4);           // US |, USA News, US:, USA SPORTS
  assert.equal(byKey.uk.count, 3);
  assert.equal(byKey.ar.count, 2);
  assert.equal(byKey.uk.title, 'United Kingdom');
  assert.ok(!byKey.in, 'IN PLAY is not India');
  assert.ok(!byKey.de, 'a single DE: group is not a chip');
  assert.ok(!chips.some(c => c.label === 'NBA'));
});

test('chip toggling', () => {
  assert.equal(F.toggleTerm('', 'us', 'US'), 'us');
  assert.equal(F.toggleTerm('us', 'uk', 'UK'), 'us, uk');
  assert.equal(F.toggleTerm('usa, uk', 'us', 'US'), 'uk');
  assert.equal(F.toggleTerm('hide uk', 'us', 'US'), 'hide uk, us');
  assert.deepEqual([...F.activeKeys('hide united states, gb, sports')].sort(), ['uk', 'us']);
});
