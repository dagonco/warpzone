// Runs the library UI's scripts against a minimal fake DOM and prints what the game page shows
// for achievements as JSON (tests/test_ui_achievements.py reads it). Usage: node harness.js <ui dir>
'use strict';
const fs = require('fs');
const path = require('path');
const vm = require('vm');

class Text {
  constructor(data) { this.nodeType = 3; this.data = data; }
  get textContent() { return this.data; }
}

class El {
  constructor(tag) {
    this.nodeType = 1; this.tagName = tag; this.className = ''; this.attrs = {}; this.children = [];
    this.dataset = {}; this.listeners = {};
    this.style = { setProperty() {} };
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return k in this.attrs ? this.attrs[k] : null; }
  addEventListener(name, fn) { this.listeners[name] = fn; }
  append(...kids) { this.children.push(...kids); }
  replaceChildren(...kids) { this.children = kids; }
  remove() {}
  get textContent() { return this.children.map((c) => c.textContent).join(''); }
  find(cls) {
    const out = [];
    const walk = (n) => {
      if (n.nodeType !== 1) return;
      if (n.className.split(/\s+/).includes(cls)) out.push(n);
      n.children.forEach(walk);
    };
    walk(this);
    return out;
  }
}

const document = {
  createElement: (tag) => new El(tag),
  createElementNS: (ns, tag) => new El(tag),
  createTextNode: (s) => new Text(s),
  getElementById: () => null,
};
const win = { matchMedia: () => ({ matches: true }), addEventListener() {} };
const context = vm.createContext({ window: win, document, CSS: { escape: (s) => s }, console });
win.WZ = {};
const load = (name) => vm.runInContext(fs.readFileSync(path.join(process.argv[2], name), 'utf8'), context, { filename: name });
load('api.js');
load('kit.js');
win.WZ.store = { S: { byId: new Map(), queueById: new Map(), devices: [], lists: new Map(), systems: [] } };
load('components.js');
load('views.js');
const { ui, views } = win.WZ;

const text = (el) => (el ? el.textContent : null);
const result = {};

result.raBadges = {};
for (const state of ['supported', 'linked', 'not-linked', 'no-hash', 'no-list']) {
  result.raBadges[state] = text(ui.raBadge({ state, achievements: 40, points: 400, url: 'https://example.invalid/game/1' }));
}

// The mark of a game in a list (a tile, the home hero, a search row): what it shows, whether a
// game of the list (`has_achievements`) or a game's detail (`ra`, `trophies`) has one.
const markOf = (el) => (el ? { cls: el.className, text: el.textContent, title: el.getAttribute('title') } : null);
const listGame = (extra) => Object.assign({ id: 'l1', name: 'Example Game (Europe)', size: 0, flags: [], devices: {} }, extra);
const tileMarks = (g) => {
  const el = ui.tile(g, 'ps3');
  return el.find('b-ach').map(markOf).concat(el.find('b-ra').map(markOf));
};
result.tiles = {
  withAchievements: tileMarks(listGame({ has_achievements: true, ra: 'no-list' })),
  raOnlyField: tileMarks(listGame({ ra: 'supported' })),
  none: tileMarks(listGame({ has_achievements: false, ra: 'linked' })),
};
result.has = {
  listYes: ui.hasAchievements(listGame({ has_achievements: true })),
  listNo: ui.hasAchievements(listGame({ has_achievements: false, ra: 'supported' })),
  detailRa: ui.hasAchievements({ ra: { state: 'supported' }, trophies: [] }),
  detailTrophies: ui.hasAchievements({ ra: { state: 'no-list' }, trophies: [{ npcommid: 'NPWR00000_00' }] }),
  detailNone: ui.hasAchievements({ ra: { state: 'linked' }, trophies: [] }),
};
result.marks = {
  hero: markOf(ui.achievementMark({ ra: { state: 'no-list' }, trophies: [{ npcommid: 'NPWR00000_00' }] }, 'badge ach-badge')),
  heroRa: markOf(ui.achievementMark({ ra: { state: 'supported' }, trophies: [] }, 'badge ach-badge')),
  heroNone: markOf(ui.achievementMark({ ra: { state: 'linked' }, trophies: [] }, 'badge ach-badge')),
  row: markOf(ui.achievementMark(listGame({ has_achievements: true }))),
};

const sets = [
  { system: 'ps3', npcommid: 'NPWR00000_00', title: 'Example Game', count: 44, earned: 1, last: 1796054231, grades: {}, list: [
    { id: 0, grade: 'gold', hidden: false, name: 'First', detail: 'Do it.', unlocked: true, time: 1796054231 },
    { id: 1, grade: 'bronze', hidden: false, name: 'Second', detail: 'Do more.', unlocked: false, time: null }] },
  { system: 'ps3', npcommid: 'NPWR00001_00', title: 'Example DLC', count: 2, earned: 0, grades: {}, list: [] },
];
const ach = {
  available: true, players: 100, totals: { count: 2, points: 15, unlocked: 1, unlocked_hardcore: 0, points_unlocked: 10 },
  progress: { user: 'ExampleUser', profile: null, dates: true, award: null },
  list: [
    { id: 1, title: 'Win', description: 'Win once.', points: 10, badge: '1', unlocked: { softcore: '2026-09-30T20:00:00+00:00', hardcore: null }, rarity: { percent: 50, hardcore_percent: 10 } },
    { id: 2, title: 'Win twice', description: 'Win twice.', points: 5, badge: '2', unlocked: null },
  ],
};
const game = (extra) => Object.assign({ id: 'g1', region: [], languages: [], size: 0, play: null }, extra);
const t = win.WZ.parseTitle('Example Game (Europe)');
const labels = (d) => views.gameBadges(d, 'ps3', t, false).find('badge').map((b) => b.textContent);
const achBadges = (d) => views.gameBadges(d, 'ps3', t, false).find('ach-badge').map((b) => ({ tag: b.tagName, text: b.textContent, href: b.getAttribute('href') }));

result.badges = {
  raSupported: labels(game({ ra: { state: 'supported', achievements: 40, points: 400, url: 'https://example.invalid/game/1' } })),
  raLinked: labels(game({ ra: { state: 'linked' } })),
  raNoHash: labels(game({ ra: { state: 'no-hash' } })),
  trophies: labels(game({ ra: { state: 'no-list' }, trophies: sets })),
  none: labels(game({ ra: null, trophies: [] })),
};
result.achBadges = {
  ra: achBadges(game({ ra: { state: 'supported', achievements: 40, points: 400, url: 'https://example.invalid/game/1' } })),
  raProgress: achBadges(game({ ra: { state: 'supported', achievements: 2, points: 15, url: 'https://example.invalid/game/1' }, achievements: ach })),
  trophies: achBadges(game({ ra: { state: 'no-list' }, trophies: sets })),
};

const walls = { ra: { filter: 'all', limit: 48 }, trophies: new Map() };
const panels = views.achievementPanels(game({ ra: { state: 'supported', url: 'https://example.invalid/game/1' }, achievements: ach, trophies: sets }), walls, () => {});
result.panels = panels.map((p) => ({
  id: p.getAttribute('id'),
  heading: text(p.children[0]),
  summary: text(p.find('ach-sum')[0]),
  tabs: p.find('tog').map(text),
  statuses: p.find('astat').map(text),
}));
const single = views.achievementPanels(game({ trophies: [sets[0]] }), { ra: { filter: 'all', limit: 48 }, trophies: new Map() }, () => {});
result.singleSet = single.map((p) => text(p.children[0]));
console.log(JSON.stringify(result));
