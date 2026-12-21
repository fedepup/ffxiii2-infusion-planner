/* FFXIII-2 Infusion Planner: the page.
   Game data comes from data/game.json (tools/build_web.py); the planner itself runs in Python inside worker.js. */
"use strict";

// =============================================================================================== helpers
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const norm = (s) => String(s).toLowerCase().replace(/[^a-z0-9+%]/g, ""); // as the Python side: case and punctuation ignored
const pad2 = (n) => String(n).padStart(2, "0");
const round1 = (x) => Math.round(x * 10) / 10;
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
const RED = 2, YELLOW = 1;
const STORE = { prefs: "ffxiii2.prefs.v1", target: "ffxiii2.target.v1" };
const finePointer = window.matchMedia("(pointer: fine)").matches;

let toastTimer = null;
function toast(text, ms = 3800) {
  const t = $("#toast");
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { t.hidden = true; }, ms);
}

function storageGet(key) {
  try { return localStorage.getItem(key); } catch { return null; }
}
function storageSet(key, value) {
  try { localStorage.setItem(key, value); } catch { /* private mode: nothing is kept */ }
}

// =============================================================================================== game data
const G = {
  M: new Map(), // monster id -> monster
  A: new Map(), // ability id -> ability
  mByName: new Map(), // normalized name -> monster
  byType: new Map(), // type -> abilities of that type, lowest tier first
  sources: new Map(), // ability id -> [{m, lv, until}] (monsters that hand it over, from level lv to until - 1)
  redOn: new Map(), // ability id -> [{m, lv}] (monsters that hold it red-locked)
};

async function loadGame() {
  const r = await fetch("data/game.json", { cache: "no-cache" });
  if (!r.ok) throw new Error(`data/game.json: HTTP ${r.status}`);
  Object.assign(G, await r.json());
  for (const a of G.abilities) {
    G.A.set(a.id, a);
    if (!G.byType.has(a.type)) G.byType.set(a.type, []);
    G.byType.get(a.type).push(a);
  }
  for (const list of G.byType.values()) list.sort((x, y) => x.cmp - y.cmp);
  for (const m of G.monsters) {
    G.M.set(m.id, m);
    G.mByName.set(norm(m.name), m);
    m.passives.forEach(([lv, aid, red], i) => {
      if (red) {
        if (!G.redOn.has(aid)) G.redOn.set(aid, []);
        G.redOn.get(aid).push({ m, lv });
        return;
      }
      const t = G.A.get(aid).type;
      const next = m.passives.slice(i + 1).find(([, b]) => G.A.get(b).type === t);
      if (!G.sources.has(aid)) G.sources.set(aid, []);
      G.sources.get(aid).push({ m, lv, until: next ? next[0] : null });
    });
  }
}

const ab = (id) => G.A.get(id);
const typeOf = (id) => G.A.get(id).type;

/** The monster's passive list at a level: [[ability id, lock], ...] in the game's order. */
function slotsAt(m, level) {
  let out = [];
  for (const [lv, slots] of m.windows) {
    if (lv <= level) out = slots;
    else break;
  }
  return out;
}

function initials(name) {
  const w = name.replace(/[^A-Za-z0-9 ]/g, "").split(/\s+/).filter(Boolean);
  return (w.length > 1 ? w[0][0] + w[1][0] : (w[0] || "?").slice(0, 2)).toUpperCase();
}

/** Picture slot of a monster: its picture when game.json has one, its initials until then. */
function mimg(m, cls = "", level = null) {
  if (!m) return `<span class="mimg empty ${cls}" aria-hidden="true"></span>`;
  const inner = m.image ? `<img src="${esc(m.image)}" alt="" loading="lazy">` : esc(initials(m.name));
  const lv = level ? ` data-level="${level}"` : "";
  return `<button type="button" class="mimg ${cls}" data-role="${m.role}" style="--role-color: var(--role-${m.role})"
    data-info-monster="${m.id}"${lv} aria-label="${esc(m.name)}: details">${inner}</button>`;
}

function badge(aid, lock) {
  const a = ab(aid);
  if (lock === RED) return `<span class="badge rl" title="red-locked">RL</span>`;
  if (lock === YELLOW) return `<span class="badge yl" title="yellow-locked (counts as rank ${a.yrank ?? "?"})">YL</span>`;
  return `<span class="badge rk" title="rank">${a.rank ?? "–"}</span>`;
}

const abilityLink = (aid) => `<button type="button" class="linklike" data-info-ability="${aid}">${esc(ab(aid).name)}</button>`;
const monsterLink = (m, level = null, text = null) =>
  `<button type="button" class="linklike" data-info-monster="${m.id}"${level ? ` data-level="${level}"` : ""}>${esc(text ?? m.name)}</button>`;

// =============================================================================================== preferences
let P = null; // preferences, as preferences.toml keys

function loadPrefs() {
  P = structuredClone(G.default_prefs);
  const saved = storageGet(STORE.prefs);
  if (!saved) return;
  try {
    P = checkPrefs(JSON.parse(saved), G.default_prefs);
  } catch (e) { // a broken or tampered entry: back to the defaults
    toast(`Saved preferences ignored (${e.message}): defaults restored`);
    storageSet(STORE.prefs, JSON.stringify(P));
  }
}

function savePrefs() {
  storageSet(STORE.prefs, JSON.stringify(P));
  renderPrefsSummary();
  renderTargetIssues();
}

const inList = (list, m) => list.some((x) => norm(x) === norm(m.name));

function isHome(m) {
  const areas = P.home_areas.map((a) => a.toLowerCase());
  return m.locations.some((loc) => areas.some((a) => loc.toLowerCase().startsWith(a)));
}
/** Where to catch a monster: its home area if it lives there, else the first area the guide gives. */
const placeOf = (m) => m.locations.find((loc) => P.home_areas.some((a) => loc.toLowerCase().startsWith(a.toLowerCase())))
  ?? m.locations[0] ?? "";
const travelEffort = (m) => (!P.home_areas.length || isHome(m) ? 0 : P.travel_cost);
const levelEffort = (lv) => (lv <= 1 ? 0 : 2 + (lv / 10) ** 2);
const catchEffort = (m) => (P.valfodr_dlc ? m.catch_dlc : m.catch);
const effortOf = (m, lv) => round1(catchEffort(m) + travelEffort(m) + levelEffort(lv));

/** Why the soft filters avoid a monster at a level (empty = fine), as the planner decides. */
function avoidReasons(m, lv) {
  if (inList(P.allow, m) || inList(P.carriers, m)) return [];
  const out = [];
  if (P.max_level && lv > P.max_level) out.push(`above Lv. ${P.max_level}`);
  if (P.min_tame_rate && m.tame != null && m.tame < P.min_tame_rate) out.push(`tame rate ${m.tame}%`);
  if (P.avoid_time_gated && m.gated) out.push("time-gated");
  return out;
}

/** Why the planner never uses a monster (null = it may). */
function unusable(m) {
  if (inList(P.exclude, m)) return "excluded";
  if (m.dlc && !P.allow_dlc) return "DLC";
  if (m.unique && !P.allow_unique) return "one of a kind";
  return null;
}

// =============================================================================================== target
// A row: null (any ability) or {aid, red, native, base}: red = red lock of the monster (base = the ability it had
// before an upgrade the user asked for); native = the monster has it before the plan (see startSlots).
// start: null (the monster holds what it learns by levelling) or the custom starting list of a monster that was
// infused before: 10 rows in the game's order, each null or {aid, lock}.
const T = { mid: null, level: 1, rows: Array(10).fill(null), cleared: new Set(), start: null };

function padRows(rows) {
  const out = rows.slice(0, 10);
  while (out.length < 10) out.push(null);
  return out;
}

/** The target's passive list before the plan: [[ability id, lock], ...] in the game's order. */
function startSlots() {
  return T.start ? T.start.filter(Boolean).map((r) => [r.aid, r.lock]) : slotsAt(G.M.get(T.mid), T.level);
}

function nativeRows() {
  return startSlots()
    .filter(([aid]) => !T.cleared.has(aid))
    .map(([aid, lock]) => ({ aid, red: lock === RED, native: true }));
}

/** Rank used to order a list (as rules.py): yellow locks count as rank + 9. */
const sortRank = (aid, lock) => (lock === YELLOW ? ab(aid).yrank ?? ab(aid).cmp + 9 : ab(aid).rank ?? ab(aid).cmp);

/** A starting list the target can hold at its level, in the game's order: the level's red locks (upgraded where
    `rows` has a higher red tier), then the other rows, one per type, as many as fit. Ties keep their order (the
    game's order between equal ranks matters). {rows, lost: ability ids that did not fit} */
function fitStart(rows) {
  const ups = new Map(rows.filter((r) => r && r.lock === RED && G.A.has(r.aid)).map((r) => [typeOf(r.aid), r.aid]));
  const reds = slotsAt(G.M.get(T.mid), T.level).filter(([, l]) => l === RED).map(([aid]) => {
    const up = ups.get(typeOf(aid));
    return { aid: up != null && ab(up).cmp > ab(aid).cmp ? up : aid, lock: RED };
  });
  const seen = new Set(reds.map((r) => typeOf(r.aid)));
  const rest = [], lost = [];
  for (const r of rows) {
    if (!r || r.lock === RED || !G.A.has(r.aid) || !ab(r.aid).infusable) continue;
    if (seen.has(typeOf(r.aid)) || reds.length + rest.length >= 10) { lost.push(r.aid); continue; }
    seen.add(typeOf(r.aid));
    rest.push({ aid: r.aid, lock: r.lock === YELLOW ? YELLOW : 0 });
  }
  rest.sort((x, y) => sortRank(y.aid, y.lock) - sortRank(x.aid, x.lock)); // stable: equal ranks keep their order
  return { rows: padRows([...reds, ...rest]), lost };
}

function setTarget(mid, level = null) {
  const m = G.M.get(mid);
  if (!m) return;
  T.mid = mid;
  T.level = Math.min(Math.max(level ?? m.max_level, 1), m.max_level);
  T.start = null;
  resetRows();
}

/** The final table back to what the target has before the plan. */
function resetRows() {
  T.cleared = new Set();
  T.rows = padRows(nativeRows());
  targetChanged();
}

/** Red locks and natives follow the starting list (new level or new list); the abilities the user chose stay.
    Returns the chosen abilities that no longer fit. */
function refreshNatives() {
  const slots = startSlots();
  const held = new Set(slots.filter(([, l]) => l !== RED).map(([aid]) => aid));
  const upgrades = new Map(T.rows.filter((r) => r && r.red && !r.native).map((r) => [typeOf(r.aid), r.aid]));
  const reds = slots.filter(([, l]) => l === RED).map(([aid]) => {
    const up = upgrades.get(typeOf(aid));
    return up && ab(up).cmp > ab(aid).cmp ? { aid: up, red: true, native: false, base: aid } : { aid, red: true, native: true };
  });
  const redTypes = new Set(reds.map((r) => typeOf(r.aid)));
  const users = T.rows.filter((r) => r && !r.red && !r.native);
  const kept = users.filter((r) => !redTypes.has(typeOf(r.aid))).slice(0, 10 - reds.length)
    .map((r) => ({ ...r, native: held.has(r.aid) }));
  const lost = users.filter((r) => !kept.some((k) => k.aid === r.aid));
  const userTypes = new Set(kept.map((r) => typeOf(r.aid)));
  const natives = slots
    .filter(([aid, l]) => l !== RED && !userTypes.has(typeOf(aid)) && !T.cleared.has(aid))
    .map(([aid]) => ({ aid, red: false, native: true }));
  T.rows = padRows([...reds, ...kept, ...natives]);
  return lost.map((r) => r.aid);
}

/** New level: red locks and natives follow it (a custom starting list keeps what still fits); the abilities the
    user chose stay. */
function setLevel(level) {
  const m = G.M.get(T.mid);
  level = Math.min(Math.max(Math.round(level) || 1, 1), m.max_level);
  if (level === T.level) return;
  T.level = level;
  let lost = [];
  if (T.start) ({ rows: T.start, lost } = fitStart(T.start));
  lost = [...lost, ...refreshNatives()];
  if (lost.length) toast(`Removed at Lv. ${level}: ${lost.map((x) => ab(x).name).join(", ")} (red locks take the room)`);
  targetChanged();
}

function sortRows() {
  const reds = T.rows.filter((r) => r && r.red);
  const rest = T.rows.filter((r) => r && !r.red)
    .sort((x, y) => ab(y.aid).cmp - ab(x.aid).cmp || ab(x.aid).name.localeCompare(ab(y.aid).name));
  T.rows = padRows([...reds, ...rest]);
}

function wantedIds() {
  return T.rows.filter(Boolean).map((r) => r.aid);
}

function chooseAbility(i, aid) {
  const row = T.rows[i];
  if (row && row.red) {
    T.rows[i] = aid === (row.base ?? row.aid) ? { aid, red: true, native: true }
      : { aid, red: true, native: false, base: row.base ?? row.aid };
  } else {
    const j = T.rows.findIndex((r, k) => k !== i && r && !r.red && typeOf(r.aid) === typeOf(aid));
    if (j >= 0) {
      toast(`${ab(T.rows[j].aid).name} (row ${j + 1}) replaced: one ability of each type`);
      if (T.rows[j].native) T.cleared.add(T.rows[j].aid);
      T.rows[j] = null;
    }
    if (row && row.native) T.cleared.add(row.aid);
    const native = startSlots().some(([x, l]) => x === aid && l !== RED);
    if (native) T.cleared.delete(aid);
    T.rows[i] = { aid, red: false, native };
  }
  targetChanged();
}

function clearRow(i) {
  const row = T.rows[i];
  if (!row) return;
  if (row.red) {
    if (!row.native) T.rows[i] = { aid: row.base, red: true, native: true };
  } else {
    if (row.native) T.cleared.add(row.aid);
    T.rows[i] = null;
  }
  targetChanged();
}

/** Higher tiers a red-locked ability can be upgraded to (an infusion of a higher-ranked same-type ability). */
function redUpgrades(row) {
  const base = ab(row.base ?? row.aid);
  return (G.byType.get(base.type) || []).filter((a) => a.cmp > base.cmp && a.infusable);
}

/** Problems that make the planner refuse, and notes. */
function targetIssues() {
  const out = [];
  if (!T.mid) return out;
  const seen = new Map();
  T.rows.forEach((r, i) => {
    if (!r) return;
    const a = ab(r.aid);
    if (seen.has(a.type)) out.push({ err: true, row: i, text: `${a.name} and ${ab(seen.get(a.type)).name} are the same type: only one can be held` });
    seen.set(a.type, r.aid);
    if (r.native) return;
    const usable = (G.sources.get(r.aid) || []).filter(({ m }) => !unusable(m));
    if (!usable.length) {
      out.push({ err: true, row: i, text: `${a.name}: no usable monster hands it over (see the excluded, DLC and one-of-a-kind preferences)` });
      return;
    }
    // a donor that also carries a higher tier of another wanted ability is no use: it would replace that one
    const wantedRow = new Map();
    T.rows.forEach((x, k) => { if (x && !(x.red && x.native)) wantedRow.set(typeOf(x.aid), k); });
    const clean = [];
    let blocker = null;
    for (const m of new Set(usable.map((s) => s.m))) {
      for (const [lv, slots] of m.windows) {
        const pay = slots.filter(([, l]) => l !== RED).map(([x]) => x);
        if (!pay.includes(r.aid)) continue;
        const hi = pay.find((b) => wantedRow.has(typeOf(b)) && ab(b).cmp > ab(T.rows[wantedRow.get(typeOf(b))].aid).cmp);
        if (hi == null) clean.push({ m, lv });
        else blocker = blocker || { m, lv, hi, k: wantedRow.get(typeOf(hi)) };
      }
    }
    if (!clean.length && blocker) {
      const kept = ab(T.rows[blocker.k].aid).name;
      out.push({ err: true, row: blocker.k, text: `${a.name}: every donor also hands over a higher tier of ${kept} (row ${blocker.k + 1}), which would replace it (e.g. Lv. ${blocker.lv} ${blocker.m.name} brings ${ab(blocker.hi).name}): choose ${ab(blocker.hi).name} for row ${blocker.k + 1} or empty it` });
      return;
    }
    if (clean.every(({ m, lv }) => avoidReasons(m, lv).length)) {
      const best = clean.slice().sort((x, y) => effortOf(x.m, x.lv) - effortOf(y.m, y.lv))[0];
      out.push({ err: false, row: i, text: `${a.name}: every donor is outside the filters; the planner will use one anyway (e.g. Lv. ${best.lv} ${best.m.name}: ${avoidReasons(best.m, best.lv).join(", ")})` });
    }
  });
  return out;
}

// ------------------------------------------------------------------------------------- target: saving and links
function encodeTarget() {
  if (!T.mid) return "";
  const rows = T.rows.map((r) => (r ? `${r.aid}${r.red ? (r.native ? "r" : "u") : r.native ? "n" : ""}` : "")).join("_");
  const cleared = [...T.cleared].join("_");
  const start = T.start ? T.start.filter(Boolean).map((r) => `${r.aid}${r.lock === YELLOW ? "y" : r.lock === RED ? "r" : ""}`).join("_") : null;
  return `t=${T.mid}&l=${T.level}` + (start !== null ? `&s=${start}` : "") + `&r=${rows}` + (cleared ? `&c=${cleared}` : "");
}

function decodeTarget(text) {
  const q = new URLSearchParams(text.replace(/^#/, ""));
  const m = G.M.get(Number(q.get("t")));
  if (!m) return false;
  const level = Math.min(Math.max(Number(q.get("l")) || m.max_level, 1), m.max_level);
  T.mid = m.id;
  T.level = level;
  T.cleared = new Set((q.get("c") || "").split("_").map(Number).filter((x) => G.A.has(x)));
  T.start = null;
  if (q.has("s")) { // a custom starting list, checked like the one typed in the dialog
    T.start = fitStart(q.get("s").split("_").slice(0, 10).map((tok) => {
      const mm = /^(\d+)([yr]?)$/.exec(tok);
      return mm ? { aid: Number(mm[1]), lock: mm[2] === "y" ? YELLOW : mm[2] === "r" ? RED : 0 } : null;
    })).rows;
  }
  if (!q.has("r")) { // a link with just the monster (and level): its natives
    T.rows = padRows(nativeRows());
    return true;
  }
  const natives = startSlots();
  const reds = natives.filter(([, l]) => l === RED).map(([aid]) => aid);
  const rows = (q.get("r") || "").split("_").slice(0, 10).map((tok) => {
    const mm = /^(\d+)([nru]?)$/.exec(tok);
    if (!mm || !G.A.has(Number(mm[1]))) return null;
    const aid = Number(mm[1]);
    if (mm[2] === "r") return reds.includes(aid) ? { aid, red: true, native: true } : null;
    if (mm[2] === "u") {
      const base = reds.find((x) => typeOf(x) === typeOf(aid));
      return base != null && ab(aid).cmp > ab(base).cmp ? { aid, red: true, native: false, base } : null;
    }
    return { aid, red: false, native: natives.some(([x, l]) => x === aid && l !== RED) };
  });
  // the red locks are the level's, whatever the link says
  const have = new Set(rows.filter((r) => r && r.red).map((r) => typeOf(r.aid)));
  const missingReds = reds.filter((aid) => !have.has(typeOf(aid))).map((aid) => ({ aid, red: true, native: true }));
  const redTypes = new Set(reds.map(typeOf));
  const body = rows.filter((r) => !r || r.red || !redTypes.has(typeOf(r.aid)));
  T.rows = padRows([...missingReds, ...body.filter((r) => r && r.red), ...body.filter((r) => !(r && r.red))]);
  return true;
}

function targetChanged() {
  const code = encodeTarget();
  storageSet(STORE.target, code);
  history.replaceState(null, "", code ? `#${code}` : location.pathname + location.search);
  renderTarget();
}

// ------------------------------------------------------------------------------------- target: rendering
function renderTarget() {
  const m = G.M.get(T.mid);
  const img = $("#target-img");
  const name = $("#target-name");
  $("#generate").disabled = !m;
  for (const id of ["level-box", "start-box", "target-head", "target-actions", "target-hint"]) $(`#${id}`).hidden = !m;
  if (!m) {
    img.outerHTML = `<button type="button" class="mimg empty" id="target-img" aria-label="No monster"></button>`;
    $("#target-rows").innerHTML = "";
    return;
  }
  img.outerHTML = mimg(m).replace("<button ", `<button id="target-img" `);
  $("#target-img").dataset.level = T.level;
  name.textContent = m.name;
  name.dataset.infoMonster = m.id;
  name.dataset.level = T.level;
  const tame = m.tame != null ? `tame ${m.tame}%` : "no tame rate";
  $("#target-sub").textContent = `${m.role_name} · max Lv. ${m.max_level} · ${tame}`;
  const range = $("#level-range"), num = $("#level-num");
  range.max = num.max = m.max_level;
  range.value = num.value = T.level;
  $("#level-max").textContent = `/ ${m.max_level}`;
  const custom = T.start && T.start.filter((r) => r && r.lock !== RED);
  const yl = custom ? custom.filter((r) => r.lock === YELLOW).length : 0;
  $("#start-summary").innerHTML = custom
    ? `<b>custom</b>, ${custom.length} ${custom.length === 1 ? "ability" : "abilities"}${yl ? ` (${yl} yellow-locked)` : ""}`
    : `what it learns by Lv. ${T.level}`;
  $("#start-edit").textContent = custom ? "Edit start…" : "Custom start…";
  $("#start-remove").hidden = !custom;
  $("#reset-natives").textContent = custom ? "Reset to starting list" : "Reset to natives";
  const startLock = new Map(startSlots());

  const issues = targetIssues();
  const badRows = new Set(issues.filter((x) => x.err).map((x) => x.row));
  const reds = T.rows.filter((r) => r && r.red).length;
  const chosen = T.rows.filter((r) => r && !r.red).length;
  $("#target-count").textContent = `${chosen} of ${10 - reds} free slots set · ${plural(reds, "red lock")}`;
  $("#target-rows").innerHTML = T.rows.map((r, i) => {
    const num = `<span class="num">${pad2(i + 1)}</span>`;
    if (!r) {
      return `<li>${num}<span class="badge rk">·</span><span class="name empty-row">any ability</span>
        <button type="button" class="icon-btn" data-edit="${i}" aria-label="Choose the ability of row ${i + 1}" title="Choose ability">✎</button>
        <button type="button" class="icon-btn" disabled aria-hidden="true">✕</button></li>`;
    }
    const cls = [r.red ? "red-row" : "", badRows.has(i) ? "bad" : ""].join(" ");
    const tag = r.red ? (r.native ? "red lock" : "red upgrade") : r.native ? (startLock.get(r.aid) === YELLOW ? "has it (YL)" : "has it") : "to infuse";
    const canEdit = !r.red || redUpgrades(r).length > 0;
    const canClear = !r.red || !r.native;
    return `<li class="${cls}">${num}${badge(r.aid, r.red ? RED : 0)}<span class="name">${abilityLink(r.aid)}</span>
      <span class="tag">${tag}</span>
      <button type="button" class="icon-btn" data-edit="${i}" ${canEdit ? "" : "disabled"} aria-label="Choose the ability of row ${i + 1}" title="${r.red ? "Upgrade the red lock" : "Choose ability"}">✎</button>
      <button type="button" class="icon-btn" data-clear="${i}" ${canClear ? "" : "disabled"} aria-label="${r.red ? "Undo the upgrade" : "Empty"} row ${i + 1}" title="${r.red ? "Undo the upgrade" : "Empty this row"}">${r.red ? "↺" : "✕"}</button></li>`;
  }).join("");
  renderTargetIssues(issues);
}

function renderTargetIssues(issues = targetIssues()) {
  $("#target-issues").innerHTML = issues.map((x) => `<li class="${x.err ? "" : "note"}">${esc(x.text)}</li>`).join("");
}

// =============================================================================================== pickers
const picker = { items: [], sorts: [], onPick: null };

/** A searchable list in a dialog. items: [{key, t1 (html), t2 (html), search, disabled, current, info: [kind, id]}] */
function openPicker({ title, items, sorts, onPick, note = "", placeholder = "Search…" }) {
  Object.assign(picker, { items, sorts, onPick });
  $("#picker-title").textContent = title;
  $("#picker-note").innerHTML = note;
  const search = $("#picker-search");
  search.value = "";
  search.placeholder = placeholder;
  const sel = $("#picker-sort");
  sel.innerHTML = sorts.map((s, i) => `<option value="${i}">${esc(s.label)}</option>`).join("");
  sel.hidden = sorts.length < 2;
  renderPicker();
  const dlg = $("#dlg-picker");
  if (!dlg.open) dlg.showModal();
  if (finePointer) search.focus();
  else search.blur();
  $("#picker-list").scrollTop = 0;
}

function renderPicker() {
  const q = $("#picker-search").value.trim().toLowerCase();
  const nq = norm(q);
  const sort = picker.sorts[Number($("#picker-sort").value) || 0];
  let items = picker.items;
  if (q) {
    items = items.filter((it) => norm(it.name).includes(nq) || it.search.includes(q));
    items.sort((x, y) => (norm(y.name).startsWith(nq) - norm(x.name).startsWith(nq)) || sort.cmp(x, y));
  } else items = items.slice().sort(sort.cmp);
  $("#picker-list").innerHTML = items.slice(0, 250).map((it) => `
    <li class="${it.current ? "current" : ""}">
      <button type="button" class="pick" data-pick="${esc(it.key)}" ${it.disabled ? "disabled" : ""}>
        ${it.lead || ""}<span class="txt"><span class="t1">${it.t1}</span>${it.t2 ? `<span class="t2">${it.t2}</span>` : ""}${it.warn ? `<span class="t2 warn">${esc(it.warn)}</span>` : ""}</span>
      </button>
      ${it.info ? `<button type="button" class="icon-btn" data-info-${it.info[0]}="${it.info[1]}" aria-label="Details" title="Details">ⓘ</button>` : ""}
    </li>`).join("") || `<li class="muted" style="padding:.6rem">Nothing matches.</li>`;
}

function monsterItems(filter = () => true) {
  return G.monsters.filter(filter).map((m) => {
    const flags = [m.rare && "rare", m.rift && "Rift Beast", m.gated && "time-gated", m.dlc && "DLC", m.unique && "one of a kind"].filter(Boolean);
    return {
      key: String(m.id), name: m.name, m,
      lead: mimg(m, "small").replace("<button ", "<span ").replace("</button>", "</span>").replace(/data-info-monster="\d+"/, ""),
      t1: esc(m.name),
      t2: esc([m.role_name, `max Lv. ${m.max_level}`, m.tame != null ? `tame ${m.tame}%` : "no tame rate", ...flags].join(" · ")),
      search: [m.name, m.role_name, ...m.locations].join(" ").toLowerCase(),
      info: ["monster", m.id],
    };
  });
}
const MONSTER_SORTS = [
  { label: "Name", cmp: (x, y) => x.m.name.localeCompare(y.m.name) },
  { label: "Role", cmp: (x, y) => x.m.role_name.localeCompare(y.m.role_name) || x.m.name.localeCompare(y.m.name) },
  { label: "Max level", cmp: (x, y) => y.m.max_level - x.m.max_level || x.m.name.localeCompare(y.m.name) },
  { label: "Guide order", cmp: (x, y) => x.m.id - y.m.id },
];

function pickTarget() {
  const items = monsterItems();
  for (const it of items) it.current = it.m.id === T.mid;
  openPicker({
    title: "Choose the monster to infuse", items, sorts: MONSTER_SORTS, placeholder: "Search a monster or an area…",
    onPick: (key) => setTarget(Number(key)),
  });
}

const ABILITY_SORTS = [
  { label: "Rank", cmp: (x, y) => y.a.cmp - x.a.cmp || x.a.name.localeCompare(y.a.name) },
  { label: "Name", cmp: (x, y) => x.a.name.localeCompare(y.a.name) },
  { label: "Type", cmp: (x, y) => G.types[x.a.type].localeCompare(G.types[y.a.type]) || x.a.cmp - y.a.cmp },
];

function pickAbility(i) {
  const row = T.rows[i];
  const m = G.M.get(T.mid);
  const natives = startSlots();
  const redRows = T.rows.map((r, k) => [r, k]).filter(([r]) => r && r.red);
  let pool, note = "";
  if (row && row.red) {
    pool = [ab(row.base ?? row.aid), ...redUpgrades(row)];
    note = `Red-locked ${esc(ab(row.base ?? row.aid).name)} can be replaced by a higher tier of its type: the new one stays red-locked.`;
  } else {
    pool = G.abilities;
    note = "One ability of each type. Greyed out: abilities that cannot be infused into this monster.";
  }
  const items = pool.map((a) => {
    let disabled = false, warn = "";
    const native = natives.some(([x, l]) => x === a.id && l !== RED);
    if (!(row && row.red)) {
      const red = redRows.find(([r]) => typeOf(r.aid) === a.type);
      const other = T.rows.findIndex((r, k) => k !== i && r && !r.red && typeOf(r.aid) === a.type);
      if (!a.infusable) { disabled = true; warn = "red lock only: never handed over"; }
      else if (red) {
        disabled = true;
        warn = ab(red[0].aid).cmp >= a.cmp ? `blocked by red-locked ${ab(red[0].aid).name}` : `upgrade of red-locked ${ab(red[0].aid).name}: edit row ${red[1] + 1}`;
      } else if (!native && !(G.sources.get(a.id) || []).length) { disabled = true; warn = "no monster hands it over"; }
      else if (other >= 0) warn = `replaces ${ab(T.rows[other].aid).name} (row ${other + 1})`;
      if (!disabled && native) warn = warn ? `${warn}; ${m.name} has it` : `${m.name} has it`;
    }
    return {
      key: String(a.id), name: a.name, a, disabled, warn,
      current: row && row.aid === a.id,
      lead: badge(a.id, row && row.red ? RED : 0),
      t1: esc(a.name),
      t2: esc([a.effect, G.types[a.type] !== a.name ? `type: ${G.types[a.type]}` : ""].filter(Boolean).join(" · ")),
      search: [a.name, a.effect || "", G.types[a.type]].join(" ").toLowerCase(),
      info: ["ability", a.id],
    };
  });
  openPicker({
    title: `Row ${i + 1}: choose an ability`, items, sorts: ABILITY_SORTS, note, placeholder: "Search an ability or an effect…",
    onPick: (key) => chooseAbility(i, Number(key)),
  });
}

// =============================================================================================== starting list dialog
// The dialog edits a draft; "Use this list" makes it the target's starting list.
const SD = { rows: [] };

const naturalStart = () => fitStart(slotsAt(G.M.get(T.mid), T.level).map(([aid, lock]) => ({ aid, lock }))).rows;
/** The level's red lock that a red row holds (or upgraded). */
const redBase = (aid) => slotsAt(G.M.get(T.mid), T.level).find(([x, l]) => l === RED && typeOf(x) === typeOf(aid))[0];

function openStart() {
  SD.rows = T.start ? T.start.slice() : naturalStart();
  renderStart();
  $("#dlg-start").showModal();
}

function renderStart() {
  const m = G.M.get(T.mid);
  $("#start-title").textContent = `Starting list: Lv. ${T.level} ${m.name}`;
  const reds = SD.rows.filter((r) => r && r.lock === RED).length;
  const used = SD.rows.filter((r) => r && r.lock !== RED).length;
  $("#start-count").textContent = `${used} of ${10 - reds} free slots used · ${plural(reds, "red lock")}`;
  $("#start-rows").innerHTML = SD.rows.map((r, i) => {
    const num = `<span class="num">${pad2(i + 1)}</span>`;
    const edit = (on, title) => `<button type="button" class="icon-btn" data-s-edit="${i}" ${on ? "" : "disabled"} aria-label="Choose the ability of row ${i + 1}" title="${title}">✎</button>`;
    if (!r) {
      return `<li>${num}<span class="badge rk">·</span><span class="name empty-row">empty</span>
        <label class="yl-check off" aria-hidden="true"><input type="checkbox" disabled tabindex="-1">YL</label>
        ${edit(true, "Choose ability")}<button type="button" class="icon-btn" disabled aria-hidden="true">✕</button></li>`;
    }
    if (r.lock === RED) {
      const upgraded = r.aid !== redBase(r.aid);
      return `<li class="red-row">${num}${badge(r.aid, RED)}<span class="name">${abilityLink(r.aid)}</span>
        <span class="tag">${upgraded ? "red, upgraded" : "red lock"}</span>
        <label class="yl-check off" aria-hidden="true"><input type="checkbox" disabled tabindex="-1">YL</label>
        ${edit(redUpgrades({ aid: redBase(r.aid) }).length > 0, "Upgraded by an infusion? Choose the tier it holds")}
        <button type="button" class="icon-btn" data-s-clear="${i}" ${upgraded ? "" : "disabled"} aria-label="Undo the upgrade of row ${i + 1}" title="Undo the upgrade">↺</button></li>`;
    }
    return `<li>${num}${badge(r.aid, r.lock)}<span class="name">${abilityLink(r.aid)}</span>
      <label class="yl-check" title="Yellow-locked"><input type="checkbox" data-s-lock="${i}" ${r.lock === YELLOW ? "checked" : ""} aria-label="Row ${i + 1}: yellow-locked">YL</label>
      ${edit(true, "Choose ability")}
      <button type="button" class="icon-btn" data-s-clear="${i}" aria-label="Empty row ${i + 1}" title="Empty this row">✕</button></li>`;
  }).join("");
}

/** Draft changed: put it back in the game's order and show it. */
function startEdited(rows) {
  SD.rows = fitStart(rows).rows;
  renderStart();
}

function pickStartAbility(i) {
  const row = SD.rows[i];
  const isRed = row && row.lock === RED;
  let pool, note;
  if (isRed) {
    const base = ab(redBase(row.aid));
    pool = [base, ...redUpgrades({ aid: base.id })];
    note = `Red-locked ${esc(base.name)} came with the monster. An infusion of a higher tier upgrades it (still red-locked): choose the one it holds now.`;
  } else {
    pool = G.abilities;
    note = "An ability the monster holds now: one of each type. Greyed out: abilities it cannot hold.";
  }
  const items = pool.map((a) => {
    let disabled = false, warn = "";
    if (!isRed) {
      const red = SD.rows.findIndex((r) => r && r.lock === RED && typeOf(r.aid) === a.type);
      const other = SD.rows.findIndex((r, k) => k !== i && r && r.lock !== RED && typeOf(r.aid) === a.type);
      if (!a.infusable) { disabled = true; warn = "red lock only: never held without its red lock"; }
      else if (red >= 0) { disabled = true; warn = `the type of red-locked ${ab(SD.rows[red].aid).name} (row ${red + 1})`; }
      else if (other >= 0) warn = `replaces ${ab(SD.rows[other].aid).name} (row ${other + 1})`;
    }
    return {
      key: String(a.id), name: a.name, a, disabled, warn,
      current: row && row.aid === a.id,
      lead: badge(a.id, isRed ? RED : 0),
      t1: esc(a.name),
      t2: esc([a.effect, G.types[a.type] !== a.name ? `type: ${G.types[a.type]}` : ""].filter(Boolean).join(" · ")),
      search: [a.name, a.effect || "", G.types[a.type]].join(" ").toLowerCase(),
      info: ["ability", a.id],
    };
  });
  openPicker({
    title: `Starting list, row ${i + 1}`, items, sorts: ABILITY_SORTS, note, placeholder: "Search an ability or an effect…",
    onPick: (key) => chooseStart(i, Number(key)),
  });
}

function chooseStart(i, aid) {
  const rows = SD.rows.slice();
  const row = rows[i];
  if (row && row.lock === RED) rows[i] = { aid, lock: RED };
  else {
    const j = rows.findIndex((r, k) => k !== i && r && r.lock !== RED && typeOf(r.aid) === typeOf(aid));
    if (j >= 0) {
      toast(`${ab(rows[j].aid).name} (row ${j + 1}) replaced: one ability of each type`);
      rows[j] = null;
    }
    rows[i] = { aid, lock: row ? row.lock : 0 };
  }
  startEdited(rows);
}

function clearStartRow(i) {
  const rows = SD.rows.slice();
  rows[i] = rows[i].lock === RED ? { aid: redBase(rows[i].aid), lock: RED } : null;
  startEdited(rows);
}

function setStartLock(i, yellow) {
  const rows = SD.rows.slice();
  rows[i] = { ...rows[i], lock: yellow ? YELLOW : 0 };
  startEdited(rows);
}

/** The draft becomes the starting list (the natural list again if it is the same). */
function applyStart() {
  const key = (rows) => rows.filter(Boolean).map((r) => `${r.aid}:${r.lock}`).join(",");
  setStart(key(SD.rows) === key(naturalStart()) ? null : SD.rows.slice());
  $("#dlg-start").close();
}

function setStart(rows) {
  T.start = rows;
  const lost = refreshNatives();
  if (lost.length) toast(`Removed: ${lost.map((x) => ab(x).name).join(", ")} (red locks take the room)`);
  targetChanged();
}

// =============================================================================================== info dialogs
const infoStack = [];

function showInfo(kind, id, level = null, push = true) {
  if (push) infoStack.push({ kind, id, level });
  const body = $("#info-body");
  if (kind === "monster") body.innerHTML = monsterInfo(G.M.get(id), level);
  else body.innerHTML = abilityInfo(ab(id));
  $("#info-title").textContent = kind === "monster" ? G.M.get(id).name : ab(id).name;
  $("#info-back").hidden = infoStack.length < 2;
  const dlg = $("#dlg-info");
  if (!dlg.open) dlg.showModal();
  body.scrollTop = 0;
}

function monsterInfo(m, level) {
  level = level || (m.id === T.mid ? T.level : m.max_level);
  const flags = [
    m.rare && "rare", m.rift && "Rift Beast", m.gated && "time-gated: fought again only by closing the Time Gate",
    m.dlc && "DLC", m.unique && "one of a kind",
  ].filter(Boolean);
  const avoid = avoidReasons(m, level), bad = unusable(m);
  const home = isHome(m);
  const effort = `${effortOf(m, level)} at Lv. ${level} = catching ${round1(catchEffort(m))} + travel ${round1(travelEffort(m))} + levelling ${round1(levelEffort(level))}`;
  const copies = m.copies == null ? "no limit" : `${m.copies}${m.copies_dlc && m.copies_dlc !== m.copies ? ` (${m.copies_dlc} with the Perpetual Battlefield DLC)` : ""}`;
  const fact = (k, v) => (v == null || v === "" ? "" : `<dt>${esc(k)}</dt><dd>${v}</dd>`);
  const range = (r) => (r && r[0] != null ? (r[0] === r[1] ? `${r[0]}` : `${r[0]}–${r[1]}`) : null);
  const passives = m.passives.map(([lv, aid, red]) => {
    const cls = lv <= level ? "" : "muted";
    return `<li class="${cls}"><span class="num">${Math.max(lv, 1)}</span>${badge(aid, red ? RED : 0)}<span class="name">${abilityLink(aid)}</span></li>`;
  }).join("");
  const isTarget = m.id === T.mid;
  return `
    <div class="info-top">${mimg(m, "big").replace(/data-info-monster="\d+"/, "")}
      <div>
        <div class="mname">${esc(m.name)}</div>
        <div class="msub">${esc(m.ref)} · ${esc(m.role_name)}${m.growth ? ` · ${esc(m.growth)}` : ""}</div>
        <div class="chips" style="margin-top:.4rem">
          ${flags.map((f) => `<span class="chip flag">${esc(f)}</span>`).join("")}
          ${bad ? `<span class="chip flag bad">not used: ${esc(bad)}</span>` : ""}
          ${avoid.length ? `<span class="chip flag bad">avoided at Lv. ${level}: ${esc(avoid.join(", "))}</span>` : ""}
        </div>
        <button type="button" class="btn small primary" style="margin-top:.5rem" data-set-target="${m.id}" ${isTarget ? "hidden" : ""}>Make it the target</button>
      </div>
    </div>
    <dl class="facts">
      ${fact("Max level", m.max_level)}
      ${fact("Tame rate", m.tame != null ? `${m.tame}%` + (m.tame_note ? ` (${esc(m.tame_note)})` : "") : esc(m.tame_note || "none"))}
      ${fact("Found in", m.locations.map((l) => esc(l)).join("<br>") + (home ? " <span class=\"muted\">(home area)</span>" : ""))}
      ${fact("Habitat", m.habitats.map(esc).join(", "))}
      ${fact("Obtained by", esc(m.acquisition))}
      ${fact("Copies", esc(copies) + (m.hold > 1 ? `; ${m.hold} in the party at once` : ""))}
      ${fact("Copy note", esc(m.copy_note))}
      ${m.unique || m.copies != null ? fact("Risk", esc(m.loss_risk)) : ""}
      ${fact("Effort", esc(effort))}
      ${fact("Speed", m.speed)}
      ${fact("Base HP / Str / Mag", [range(m.hp), range(m.str), range(m.mag)].map((x) => x ?? "?").join(" / "))}
      ${m.feral ? fact("Feral link", `${esc(m.feral.name)}${m.feral.description ? `: ${esc(m.feral.description)}` : ""}`) : ""}
    </dl>
    ${m.notes ? `<p class="muted">${esc(m.notes)}</p>` : ""}
    <h3>Passive abilities <span class="muted" style="font-weight:400">(level learned; greyed: above Lv. ${level})</span></h3>
    <ol class="slots compact">${passives || `<li class="muted">none</li>`}</ol>
    ${m.skills.length ? `<h3>Skills</h3><div class="chips">${m.skills.map(([lv, n]) => `<span class="chip flag">Lv. ${lv} ${esc(n)}</span>`).join("")}</div>` : ""}`;
}

function abilityInfo(a) {
  const tiers = G.byType.get(a.type) || [];
  const src = (G.sources.get(a.id) || []).map((s) => ({ ...s, lv: Math.max(s.lv, 1) }))
    .map((s) => ({ ...s, effort: effortOf(s.m, s.lv), avoid: avoidReasons(s.m, s.lv), bad: unusable(s.m) }))
    .sort((x, y) => (!!x.bad - !!y.bad) || (x.avoid.length > 0) - (y.avoid.length > 0) || x.effort - y.effort);
  const red = G.redOn.get(a.id) || [];
  const rows = src.map((s) => `<tr>
      <td>${monsterLink(s.m, s.lv)}</td>
      <td class="n">${Math.max(s.lv, 1)}${s.until ? `–${s.until - 1}` : "+"}</td>
      <td class="n">${s.m.tame != null ? `${s.m.tame}%` : "–"}</td>
      <td class="n">${s.effort}</td>
      <td>${s.bad ? `<span class="warn">not used: ${esc(s.bad)}</span>` : s.avoid.length ? `<span class="warn">avoided: ${esc(s.avoid.join(", "))}</span>` : `<span class="muted" title="${esc(s.m.locations.join("; "))}">${esc(placeOf(s.m))}</span>`}</td>
    </tr>`).join("");
  return `
    <div class="chips" style="margin-bottom:.5rem">
      ${a.rank != null ? `<span class="chip flag">rank ${a.rank}</span><span class="chip flag">yellow-locked: rank ${a.yrank}</span>` : `<span class="chip flag">no rank</span>`}
      ${a.infusable ? "" : `<span class="chip flag bad">red lock only: never handed over</span>`}
    </div>
    <dl class="facts">
      <dt>Effect</dt><dd>${esc(a.effect || "–")}</dd>
      <dt>Type</dt><dd>${esc(G.types[a.type])}</dd>
      ${a.notes ? `<dt>Note</dt><dd>${esc(a.notes)}</dd>` : ""}
    </dl>
    ${tiers.length > 1 ? `<h3>Same type (one per monster)</h3><div class="chips">${tiers.map((t) =>
      t.id === a.id ? `<span class="chip flag"><b>${esc(t.name)}</b></span>` : `<span class="chip flag">${abilityLink(t.id)}</span>`).join("")}</div>` : ""}
    <h3>Handed over by ${plural(src.length, "monster")}</h3>
    ${src.length ? `<p class="muted" style="margin:.2rem 0;font-size:.8rem">Levels at which the monster holds it; effort = catching + travel + levelling with your preferences.</p>
    <div class="table-scroll"><table class="gather"><thead><tr><th>Monster</th><th>Level</th><th>Tame</th><th>Effort</th><th></th></tr></thead>
    <tbody>${rows}</tbody></table></div>` : `<p class="muted">No monster hands it over.</p>`}
    ${red.length ? `<h3>Red-locked on</h3><div class="chips">${red.map(({ m, lv }) => `<span class="chip flag">${monsterLink(m, Math.max(lv, 1))} Lv. ${Math.max(lv, 1)}</span>`).join("")}</div>` : ""}`;
}

// =============================================================================================== engine (worker.js)
const engine = {
  worker: null, ready: false, seq: 0, pending: new Map(), python: "",

  start() {
    this.ready = false;
    this.worker = new Worker("worker.js");
    this.worker.onmessage = (e) => this.onMessage(e.data);
    this.worker.onerror = (e) => this.fail(e.message || "the worker stopped");
    setEngine("loading", "Python: loading…");
  },

  onMessage(msg) {
    if (msg.type === "status") setEngine("loading", msg.text);
    else if (msg.type === "ready") {
      this.ready = true;
      this.python = msg.python;
      setEngine(run.active ? "busy" : "ready", run.active ? "Python: searching…" : `Python ${msg.python}: ready`);
      renderRunInfo();
    } else if (msg.type === "reply") {
      const p = this.pending.get(msg.id);
      this.pending.delete(msg.id);
      if (p) p.resolve(msg.data);
    } else if (msg.type === "fatal") this.fail(msg.error);
  },

  fail(error) {
    setEngine("error", "Python: failed to load");
    $("#engine").title = error;
    for (const p of this.pending.values()) p.reject(new Error(`Python could not start: ${error}`));
    this.pending.clear();
  },

  request(msg) {
    const id = ++this.seq;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.worker.postMessage({ ...msg, id });
    });
  },

  /** Stop a search: the worker is thrown away and a new one loads (the browser has the files cached). */
  restart() {
    this.worker.terminate();
    for (const p of this.pending.values()) p.reject(new Error("cancelled"));
    this.pending.clear();
    this.start();
  },
};

function setEngine(state, text) {
  const e = $("#engine");
  e.className = `engine ${state}`;
  e.textContent = text;
}

// =============================================================================================== search
const run = { active: false, t0: 0, timer: null, last: "" };
const R = { req: null, res: null, plan: 0, step: 0 };

async function generate() {
  if (!T.mid || run.active) return;
  sortRows();
  targetChanged();
  const issues = targetIssues().filter((x) => x.err);
  if (issues.length) {
    toast(issues[0].text);
    return;
  }
  const req = { target: T.mid, level: T.level, wanted: wantedIds(), prefs: P };
  if (T.start) req.start = startSlots(); // the target was infused before: plan from its current list
  run.active = true;
  run.t0 = performance.now();
  run.last = "";
  $("#generate").classList.add("busy");
  $("#generate").disabled = true;
  $("#cancel").hidden = false;
  if (engine.ready) setEngine("busy", "Python: searching…");
  run.timer = setInterval(renderRunInfo, 250);
  renderRunInfo();
  try {
    const res = await engine.request({ type: "plan", request: req });
    Object.assign(R, { req, res, plan: 0, step: res.ok && res.plans.length ? res.plans[0].steps.length : 0 });
    run.last = res.ok ? `${plural(res.plans.length, "plan")} in ${res.seconds.toFixed(1)} s` : `<span class="err">no plan</span>`;
    renderResult();
    if (!finePointer) $("#h-result").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (e) {
    run.last = e.message === "cancelled" ? "Cancelled." : `<span class="err">${esc(e.message)}</span>`;
  } finally {
    run.active = false;
    clearInterval(run.timer);
    $("#generate").classList.remove("busy");
    $("#generate").disabled = !T.mid;
    $("#cancel").hidden = true;
    if (engine.ready) setEngine("ready", `Python ${engine.python}: ready`);
    renderRunInfo();
  }
}

function renderRunInfo() {
  const box = $("#run-info");
  if (!run.active) {
    box.innerHTML = run.last;
    return;
  }
  const s = (performance.now() - run.t0) / 1000;
  box.textContent = engine.ready ? `Searching… ${s.toFixed(0)} s (limit ${P.time_limit} s)` : `Waiting for Python… ${s.toFixed(0)} s`;
}

function renderPrefsSummary() {
  const parts = [P.objective === "effort" ? "least effort" : "fewest infusions"];
  if (P.max_level) parts.push(`donors ≤ Lv. ${P.max_level}`);
  if (P.min_tame_rate) parts.push(`tame ≥ ${P.min_tame_rate}%`);
  if (P.avoid_time_gated) parts.push("no time-gated");
  if (P.exclude.length) parts.push(`excluded: ${P.exclude.join(", ")}`);
  parts.push(`${P.time_limit} s search`);
  $("#prefs-summary").innerHTML = `${esc(parts.join(" · "))} <button type="button" class="linklike" data-view="prefs">change</button>`;
}

// =============================================================================================== result
const slotKey = ([aid, lock]) => `${aid}:${lock}`;

/** A 10-row list; `prev` marks what changed, `wanted` ticks the wanted abilities. */
function slotList(slots, { prev = null, wanted = null, compact = false, rows = 10, payload = false } = {}) {
  const before = prev ? new Set(prev.map(slotKey)) : null;
  const beforeIds = prev ? new Set(prev.map(([a]) => a)) : null;
  const out = slots.map((s, i) => {
    const [aid, lock] = s;
    let cls = "";
    if (before && !before.has(slotKey(s))) cls = beforeIds.has(aid) ? "changed" : "added";
    if (payload && lock === RED) cls += " red-row";
    const mark = wanted ? (wanted.has(aid) ? `<span class="wanted-mark" title="wanted">✓</span>` : lock === RED ? `<span class="wanted-mark"></span>` : `<span class="extra-mark" title="not in your list">+</span>`) : "";
    const tag = payload && lock === RED ? `<span class="tag">stays</span>` : "";
    return `<li class="${cls}"><span class="num">${pad2(i + 1)}</span>${badge(aid, lock)}<span class="name">${abilityLink(aid)}</span>${tag}${mark}</li>`;
  });
  for (let i = slots.length; i < rows; i++) out.push(`<li><span class="num">${pad2(i + 1)}</span><span class="badge rk">·</span><span class="name empty-row">empty</span></li>`);
  return `<ol class="slots${compact ? " compact" : ""}">${out.join("")}</ol>`;
}

function renderResult() {
  const box = $("#result");
  const res = R.res;
  if (!res) {
    box.innerHTML = `<p class="empty-state">Choose a target and its abilities, then press <b>Generate</b>.</p>`;
    return;
  }
  if (!res.ok) {
    box.innerHTML = `<div class="error-box"><b>No plan.</b> ${esc(res.error)}</div>`;
    return;
  }
  if (!res.plans.length) {
    box.innerHTML = `<div class="error-box"><b>No plan found</b> within ${esc(R.req.prefs.time_limit)} s and ${esc(R.req.prefs.max_infusions)} infusions.
      ${res.note ? esc(res.note) : ""} Try a longer search time, looser filters, or fewer abilities.</div>`;
    return;
  }
  const tm = G.M.get(res.target.monster);
  const p = res.plans[R.plan];
  const N = p.steps.length;
  const k = Math.min(R.step, N);
  const st = res.stats || {};
  const wanted = new Set(res.wanted);
  const objective = st.objective === "infusions" ? "fewest infusions" : "least effort";
  const proven = res.optimal ? `<b>proven ${objective}</b>` : `best found (${objective} not proven)`;

  const tabs = res.plans.map((q, i) => `<button type="button" role="tab" aria-selected="${i === R.plan}" data-plan="${i}">
      Plan ${i + 1}<small>${plural(q.cost.infusions, "infusion")} · effort ${Math.round(q.cost.effort)}</small></button>`).join("");
  const targetNow = k === 0 ? res.start : p.steps[k - 1].target;
  const targetPrev = k === 0 ? null : k === 1 ? res.start : p.steps[k - 2].target;
  const where = k === 0 ? (R.req.start ? "Start: your starting list" : "Start") : k === N ? `Result (step ${N})` : `After step ${k} of ${N}`;
  const stepLabel = N ? `${where}` : "Nothing to infuse";

  box.innerHTML = `
    <div class="plan-tabs" role="tablist" aria-label="Plans">${tabs}</div>
    <div class="res-status">${proven} · ${res.seconds.toFixed(1)} s · ${res.nodes.toLocaleString()} states
      ${st.filters ? `<br>Filters: ${esc(st.filters)}` : ""}${res.note ? `<br>${esc(res.note)}` : ""}</div>
    <div class="mcard mirror">${mimg(tm, "", res.target.level)}
      <div class="mcard-body">
        ${monsterLink(tm, res.target.level, `Lv. ${res.target.level} ${tm.name}`).replace('class="linklike"', 'class="linklike mname"')}
        <div class="msub">${esc(stepLabel)}${k === N && N ? " · ✓ = in your list" : ""}</div>
      </div>
    </div>
    ${N ? `<div class="stepnav" aria-label="Steps">
      <button type="button" class="icon-btn" data-step="0" aria-label="Start" title="Start">⏮</button>
      <button type="button" class="icon-btn" data-step="${Math.max(k - 1, 0)}" aria-label="Previous step" title="Previous step">◀</button>
      <input type="range" min="0" max="${N}" value="${k}" id="step-range" aria-label="Step">
      <button type="button" class="icon-btn" data-step="${Math.min(k + 1, N)}" aria-label="Next step" title="Next step">▶</button>
      <button type="button" class="icon-btn" data-step="${N}" aria-label="Result" title="Result">⏭</button>
      <span class="where">${k === 0 ? "start" : `step ${k} / ${N}`}</span>
    </div>` : ""}
    ${slotList(targetNow, { prev: targetPrev && p.steps[k - 1].to_target ? targetPrev : null, wanted })}
    ${k > 0 ? stepCard(p.steps[k - 1], k, res) : ""}
    <details class="section" open><summary>Gather these monsters (${p.monsters.length + 1})</summary>${gatherTable(p, res)}</details>
    <details class="section" open><summary>Infuse in this order (${N})</summary>
      <ol class="steps-list">${p.steps.map((s, i) => `<li><button type="button" data-step="${i + 1}" ${i + 1 === k ? 'aria-current="step"' : ""}>
        <span class="k">${pad2(i + 1)}</span><span class="${s.to_target ? "to-target" : ""}">${esc(s.recipient.label)} ← ${esc(s.donor.label)}</span></button></li>`).join("")}</ol>
    </details>
    ${notes(p).length ? `<details class="section" open><summary>Notes</summary><ul class="notes">${notes(p).map((w) => `<li>${esc(w)}</li>`).join("")}</ul></details>` : ""}
    <div class="row-actions"><button type="button" class="btn small" id="copy-plan">Copy plan as text</button></div>`;
}

function stepCard(s, k, res) {
  const dm = G.M.get(s.donor.monster), rm = G.M.get(s.recipient.monster);
  const rKind = s.to_target ? "target" : "workbench";
  const dKind = res.plans[R.plan].monsters.find((x) => x.label === s.donor.label)?.role === "workbench" ? "workbench, consumed" : "donor, consumed";
  const events = s.events.map((e, i) => `<li class="${["cut", "vanished"].includes(s.ev[i][0]) ? "bad" : ""}">${esc(e)}</li>`).join("");
  const side = (m, inst, sub, list) => `<div class="step-side">
      <div class="mcard">${mimg(m, "small", inst.level)}<div class="mcard-body">${monsterLink(m, inst.level, inst.label).replace('class="linklike"', 'class="linklike mname"')}<div class="msub">${esc(sub)}</div></div></div>
      ${list}</div>`;
  return `<div class="stepcard">
    <h4>Step ${k}: infuse ${esc(s.donor.label)} into ${esc(s.recipient.label)}${s.to_target ? "" : " (workbench)"}</h4>
    <div class="step-flow">
      ${side(dm, s.donor, dKind, slotList(s.donor_state, { compact: true, rows: 0, payload: true }))}
      <div class="arrow" aria-hidden="true">→</div>
      ${s.to_target
        ? side(rm, s.recipient, "target before this step (after: above)", slotList(s.before, { compact: true, rows: 0 }))
        : side(rm, s.recipient, `${rKind}: after this step`, slotList(s.after, { compact: true, rows: 0, prev: s.before }))}
    </div>
    ${events ? `<ul class="events">${events}</ul>` : ""}
  </div>`;
}

function gatherTable(p, res) {
  const tm = G.M.get(res.target.monster);
  const row = (i, m, level, label, role, effort) => {
    const avoid = role === "target" ? [] : avoidReasons(m, level);
    const flags = [m.rare && "rare", m.gated && "time-gated"].filter(Boolean);
    return `<tr><td class="n">${pad2(i)}</td>
      <td>${monsterLink(m, level, label)}${avoid.length ? ` <span class="warn" title="outside your filters">⚠ ${esc(avoid.join(", "))}</span>` : ""}</td>
      <td>${role}</td><td class="n">${effort ?? ""}</td><td class="n">${m.tame != null ? `${m.tame}%` : "–"}</td>
      <td><span title="${esc(m.locations.join("; "))}">${esc(placeOf(m))}</span>${flags.length ? ` <span class="muted">(${flags.join(", ")})</span>` : ""}</td></tr>`;
  };
  const body = [row(1, tm, res.target.level, res.target.label, "target", null)]
    .concat(p.monsters.map((x, i) => row(i + 2, G.M.get(x.monster), x.level, x.label, x.role, x.effort)));
  return `<div class="table-scroll"><table class="gather"><thead><tr><th>#</th><th>Monster</th><th>Use</th><th>Effort</th><th>Tame</th><th>Where</th></tr></thead>
    <tbody>${body.join("")}</tbody></table></div>
    <p class="muted" style="font-size:.8rem;margin:.3rem 0 0">Total effort ${round1(p.cost.effort)} (catching, travel and levelling with your preferences) · levels to reach: ${p.cost.levels}</p>`;
}

/** The plan's notes, without "uses X: LIMITED - at most 3 copies" (the gather list says which monsters to get). */
const notes = (p) => p.warnings.filter((w) => !/^uses .+: LIMITED - /.test(w));

function slotText([aid, lock]) {
  const a = ab(aid);
  return `${a.name} (${lock === RED ? "RL" : lock === YELLOW ? "YL" : a.rank ?? "?"})`;
}

function planText() {
  const res = R.res, p = res.plans[R.plan];
  const lines = [`${res.target.label}: plan ${R.plan + 1}, ${plural(p.cost.infusions, "infusion")}, effort ${Math.round(p.cost.effort)}`, ""];
  if (R.req.start) lines.push("Starting list (infused before):", ...res.start.map((s, i) => `  ${pad2(i + 1)}) ${slotText(s)}`), "");
  lines.push("Gather these monsters:");
  lines.push(`  01) ${res.target.label}  (target)`);
  p.monsters.forEach((x, i) => {
    const m = G.M.get(x.monster);
    lines.push(`  ${pad2(i + 2)}) ${x.label}  (${x.role}; ${m.tame != null ? `tame ${m.tame}%` : "no tame rate"}; ${m.locations.join(", ")})`);
  });
  lines.push("", "Infuse in this order:");
  p.steps.forEach((s, i) => lines.push(`  ${pad2(i + 1)}) ${s.recipient.label} <-- ${s.donor.label}`));
  lines.push("", "Result:");
  p.final.forEach((s, i) => lines.push(`  ${pad2(i + 1)}) ${slotText(s)}`));
  if (notes(p).length) lines.push("", "Notes:", ...notes(p).map((w) => `  - ${w}`));
  return lines.join("\n");
}

// =============================================================================================== preferences page
const PREF_GROUPS = [
  ["Best plan", [
    { key: "objective", kind: "choice", label: "Best plan means", choices: [["effort", "least effort (game time)"], ["infusions", "fewest infusions"]],
      help: "Least effort weighs how hard each monster is to catch and to level; fewest infusions ignores it." },
  ]],
  ["Monster filters", [
    { key: "max_level", kind: "int", min: 0, max: 99, label: "Avoid donors above level", help: "0 = no limit." },
    { key: "min_tame_rate", kind: "num", min: 0, max: 100, step: 1, label: "Avoid tame rates below (%)", help: "0 = no limit." },
    { key: "avoid_time_gated", kind: "bool", label: "Avoid time-gated monsters",
      help: "Monsters fought again only by closing the Time Gate and replaying the area (Academia 500 AF's Xolotl, Miquiztli, Tezcatlipoca, Apkallu, …)." },
    { key: "allow", kind: "monsters", label: "Exempt from these filters", help: "For example Fencer: time-gated but easy to catch." },
    { key: "exclude", kind: "monsters", label: "Never use" },
  ]],
  ["Carriers and travel", [
    { key: "carriers", kind: "monsters", carriers: true, label: "Carriers",
      help: "Easy monsters with nothing to hand over. You can hold one of each monster at a time: when a plan needs two Yeomen, the first one's abilities wait in a carrier." },
    { key: "home_areas", kind: "areas", label: "Home areas", help: "Monsters that live elsewhere cost the travel cost more." },
    { key: "travel_cost", kind: "num", min: 0, max: 100, step: 0.5, label: "Travel cost", help: "Tame rate 10% costs 10, so 5 is about half a crystal hunt. 0 = off." },
  ]],
  ["What you own", [
    { key: "allow_unique", kind: "bool", label: "Use one-of-a-kind monsters", help: "Special monsters you cannot catch again (guide section 08)." },
    { key: "allow_dlc", kind: "bool", label: "Use DLC monsters" },
    { key: "valfodr_dlc", kind: "bool", label: "I own the Perpetual Battlefield DLC", help: "Special monsters can then be farmed from Valfodr." },
  ]],
  ["Search", [
    { key: "alternatives", kind: "int", min: 1, max: 10, label: "Plans to show" },
    { key: "time_limit", kind: "num", min: 1, max: 600, step: 1, label: "Search time limit (s)",
      help: "The best plans found so far are shown when it runs out. The browser searches more slowly than the command line." },
    { key: "max_infusions", kind: "int", min: 1, max: 60, label: "Most infusions in a plan" },
  ]],
  ["Advanced", [
    { key: "slack", kind: "int", min: 0, max: 5, label: "Alternatives: extra infusions", help: "With the fewest-infusions objective, alternatives may be this many infusions longer." },
    { key: "effort_slack", kind: "num", min: 0, max: 2, step: 0.05, label: "Alternatives: extra effort", help: "With the least-effort objective, alternatives may cost this fraction more (0.15 = 15%)." },
    { key: "focus", kind: "bool", label: "Only the best donors", help: "When an ability has a clean, cheap donor, the others are skipped (faster search)." },
  ]],
];
const PREF_FIELDS = Object.fromEntries(PREF_GROUPS.flatMap(([, fields]) => fields.map((f) => [f.key, f])));

function renderPrefsForm() {
  $("#prefs-form").innerHTML = PREF_GROUPS.map(([title, fields]) => `<fieldset><legend>${esc(title)}</legend>${fields.map((f) => {
    const v = P[f.key];
    let input;
    if (f.kind === "bool") input = `<input type="checkbox" id="pf-${f.key}" data-pref="${f.key}" ${v ? "checked" : ""}>`;
    else if (f.kind === "choice") input = `<select id="pf-${f.key}" data-pref="${f.key}">${f.choices.map(([val, txt]) => `<option value="${val}" ${val === v ? "selected" : ""}>${esc(txt)}</option>`).join("")}</select>`;
    else if (f.kind === "int" || f.kind === "num") input = `<input type="number" id="pf-${f.key}" data-pref="${f.key}" value="${esc(v)}" min="${f.min}" max="${f.max}" step="${f.kind === "int" ? 1 : f.step}" inputmode="decimal">`;
    else {
      const chips = v.map((x, i) => `<span class="chip">${f.kind === "monsters" && G.mByName.get(norm(x)) ? monsterLink(G.mByName.get(norm(x)), null, x) : esc(x)}<button type="button" data-pref-remove="${f.key}" data-index="${i}" aria-label="Remove ${esc(x)}">✕</button></span>`).join("");
      input = `<div class="chips">${chips || '<span class="muted">none</span>'}<button type="button" class="btn small" data-pref-add="${f.key}">Add…</button></div>`;
    }
    const lbl = ["monsters", "areas"].includes(f.kind) ? `<span class="lbl">${esc(f.label)}</span>` : `<label class="lbl" for="pf-${f.key}">${esc(f.label)}</label>`;
    return `<div class="pref">${lbl}${input}${f.help ? `<div class="help">${esc(f.help)}</div>` : ""}</div>`;
  }).join("")}</fieldset>`).join("");
  $("#prefs-text").value = prefsToToml(P);
}

function setPref(key, value) {
  P[key] = value;
  savePrefs();
  renderPrefsForm();
}

function addToPrefList(key) {
  const f = PREF_FIELDS[key];
  if (f.kind === "areas") {
    const items = G.areas.filter((a) => !P.home_areas.includes(a)).map((a) => ({ key: a, name: a, t1: esc(a), search: a.toLowerCase() }));
    openPicker({ title: "Add a home area", items, sorts: [{ label: "Name", cmp: (x, y) => x.name.localeCompare(y.name) }], onPick: (a) => setPref(key, [...P.home_areas, a]) });
    return;
  }
  const carrierOk = (m) => m.windows.some(([, slots]) => slots.every(([, l]) => l === RED) && 10 - slots.length >= 2);
  const items = monsterItems((m) => !inList(P[key], m) && (!f.carriers || carrierOk(m)));
  const note = f.carriers ? "Only monsters with nothing to hand over at some level (all their passives red-locked)." : "";
  openPicker({ title: `${f.label}: add a monster`, items, sorts: MONSTER_SORTS, note, onPick: (id) => setPref(key, [...P[key], G.M.get(Number(id)).name]) });
}

// ---------------------------------------------------------------------- preferences.toml text
const TOML_HEAD = `# Preferences for the FFXIII-2 infusion planner (web app and python -m ffxiii_infusion plan).
# Delete a line to get the built-in default.
`;

function tomlValue(v) {
  if (Array.isArray(v)) return `[${v.map(tomlValue).join(", ")}]`;
  if (typeof v === "string") return JSON.stringify(v);
  return String(v);
}

function prefsToToml(p) {
  const lines = [TOML_HEAD];
  for (const [title, fields] of PREF_GROUPS) {
    lines.push(`# --- ${title}`);
    for (const f of fields) {
      const help = f.help ? ` ${f.help}` : "";
      const choices = f.kind === "choice" ? ` (${f.choices.map(([v]) => JSON.stringify(v)).join(" or ")})` : "";
      lines.push(`# ${f.label}${choices}.${help}`);
      lines.push(`${f.key} = ${tomlValue(p[f.key])}`);
    }
    lines.push("");
  }
  return lines.join("\n");
}

/** The TOML subset of preferences.toml: key = string, number, boolean or array of those; comments. */
function parseToml(text) {
  let i = 0;
  const n = text.length;
  const fail = (msg) => {
    const line = text.slice(0, i).split("\n").length;
    throw new Error(`line ${line}: ${msg}`);
  };
  const skip = (newlines) => {
    for (;;) {
      const c = text[i];
      if (c === " " || c === "\t" || c === "\r" || (newlines && c === "\n")) i++;
      else if (c === "#") while (i < n && text[i] !== "\n") i++;
      else break;
    }
  };
  const value = () => {
    skip(false);
    const c = text[i];
    if (c === '"' || c === "'") {
      const end = text.indexOf(c, i + 1);
      if (end < 0 || text.slice(i, end).includes("\n")) fail("unterminated string");
      const raw = text.slice(i + 1, end);
      i = end + 1;
      return c === '"' ? JSON.parse(`"${raw}"`) : raw;
    }
    if (c === "[") {
      i++;
      const arr = [];
      for (;;) {
        skip(true);
        if (text[i] === "]") { i++; return arr; }
        arr.push(value());
        skip(true);
        if (text[i] === ",") i++;
        else if (text[i] !== "]") fail("expected , or ] in an array");
      }
    }
    const m = /^[^\s,\]#]+/.exec(text.slice(i));
    if (!m) fail("expected a value");
    i += m[0].length;
    if (m[0] === "true") return true;
    if (m[0] === "false") return false;
    const num = Number(m[0].replace(/_/g, ""));
    if (Number.isNaN(num)) fail(`unknown value ${m[0]}`);
    return num;
  };
  const out = {};
  for (;;) {
    skip(true);
    if (i >= n) return out;
    if (text[i] === "[") fail("tables ([section]) are not used in preferences.toml");
    const m = /^[A-Za-z0-9_-]+/.exec(text.slice(i));
    if (!m) fail("expected a key");
    i += m[0].length;
    skip(false);
    if (text[i] !== "=") fail(`expected = after ${m[0]}`);
    i++;
    out[m[0]] = value();
    skip(false);
    if (i < n && text[i] !== "\n") fail("one key per line");
  }
}

/** Check preference values like the Python side (prefs.py): known keys, right types, known monsters and areas, no
    negative numbers. Missing keys keep their value in `base`. Used for loaded files and for what the browser saved
    (on GitHub Pages every site of an account shares the same storage, so a saved entry is not trusted either). */
function checkPrefs(raw, base) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("not a list of preferences");
  const out = structuredClone(base);
  for (const [k, v] of Object.entries(raw)) {
    if (!Object.hasOwn(G.builtin_prefs, k)) throw new Error(`unknown preference ${k}`);
    const def = G.builtin_prefs[k], f = PREF_FIELDS[k];
    const ok = Array.isArray(def) ? Array.isArray(v) && v.every((x) => typeof x === "string")
      : typeof def === "boolean" ? typeof v === "boolean"
      : typeof def === "number" ? Number.isFinite(v) && v >= 0 && (f.kind !== "int" || Number.isInteger(v))
      : typeof v === "string";
    if (!ok) throw new Error(`${k} = ${JSON.stringify(v)} has the wrong type`);
    if (f.kind === "choice" && !f.choices.some(([c]) => c === v)) throw new Error(`${k}: use ${f.choices.map(([c]) => c).join(" or ")}`);
    if (f.kind === "monsters") {
      const bad = v.filter((x) => !G.mByName.has(norm(x)));
      if (bad.length) throw new Error(`${k}: unknown monster ${bad.join(", ")}`);
      out[k] = v.map((x) => G.mByName.get(norm(x)).name);
      continue;
    }
    if (f.kind === "areas") {
      const bad = v.filter((x) => !G.areas.some((a) => a.toLowerCase().startsWith(x.toLowerCase())));
      if (bad.length) throw new Error(`${k}: unknown area ${bad.join(", ")}`);
    }
    out[k] = v;
  }
  return out;
}

function prefsFromToml(text) {
  return checkPrefs(parseToml(text), G.builtin_prefs);
}

function applyTomlText(text, source) {
  try {
    P = prefsFromToml(text);
    savePrefs();
    renderPrefsForm();
    $("#prefs-text-msg").textContent = `${source} applied.`;
    toast(`Preferences from ${source} applied`);
  } catch (e) {
    $("#prefs-text-msg").textContent = `${source}: ${e.message}`;
    toast(`${source}: ${e.message}`);
  }
}

// =============================================================================================== views and events
function showView(name) {
  for (const v of ["planner", "prefs", "help"]) $(`#view-${v}`).hidden = v !== name;
  $$(".topbar nav button").forEach((b) => (b.dataset.view === name ? b.setAttribute("aria-current", "page") : b.removeAttribute("aria-current")));
  if (name === "prefs") renderPrefsForm();
  window.scrollTo(0, 0);
}

function wireEvents() {
  document.addEventListener("click", (e) => {
    const t = e.target.closest("button, a, [data-info-monster], [data-info-ability]");
    if (!t) return;
    const d = t.dataset;
    if (d.view) { e.preventDefault(); showView(d.view); return; }
    if (d.infoMonster) { showInfo("monster", Number(d.infoMonster), d.level ? Number(d.level) : null); return; }
    if (d.infoAbility) { showInfo("ability", Number(d.infoAbility)); return; }
    if (d.pick) {
      $("#dlg-picker").close();
      picker.onPick(d.pick);
      return;
    }
    if (d.sEdit) { pickStartAbility(Number(d.sEdit)); return; }
    if (d.sClear) { clearStartRow(Number(d.sClear)); return; }
    if (d.edit) { pickAbility(Number(d.edit)); return; }
    if (d.clear) { clearRow(Number(d.clear)); return; }
    if (d.setTarget) {
      $("#dlg-info").close();
      if ($("#dlg-picker").open) $("#dlg-picker").close();
      showView("planner");
      setTarget(Number(d.setTarget));
      return;
    }
    if (d.plan) { R.plan = Number(d.plan); R.step = R.res.plans[R.plan].steps.length; renderResult(); return; }
    if (d.step) { R.step = Number(d.step); renderResult(); return; }
    if (d.prefAdd) { addToPrefList(d.prefAdd); return; }
    if (d.prefRemove) { setPref(d.prefRemove, P[d.prefRemove].filter((_, i) => i !== Number(d.index))); return; }
    if (t.id === "copy-plan") {
      navigator.clipboard.writeText(planText()).then(() => toast("Plan copied"), () => toast("Copy failed: the browser refused"));
    }
  });

  $("#choose-target").addEventListener("click", pickTarget);
  $("#level-range").addEventListener("input", (e) => setLevel(Number(e.target.value)));
  $("#level-num").addEventListener("change", (e) => {
    const v = Number(e.target.value);
    if (e.target.value === "" || !Number.isFinite(v)) e.target.value = T.level; // emptied: keep the level
    else setLevel(v);
    if (Number(e.target.value) !== T.level) e.target.value = T.level; // clamped to 1..max
  });
  $("#sort-rank").addEventListener("click", () => { sortRows(); targetChanged(); });
  $("#reset-natives").addEventListener("click", resetRows);
  $("#start-edit").addEventListener("click", openStart);
  $("#start-remove").addEventListener("click", () => setStart(null));
  $("#start-rows").addEventListener("change", (e) => {
    if (e.target.dataset.sLock) setStartLock(Number(e.target.dataset.sLock), e.target.checked);
  });
  $("#start-natural").addEventListener("click", () => startEdited(naturalStart()));
  $("#start-clear").addEventListener("click", () => startEdited(SD.rows.filter((r) => r && r.lock === RED)));
  $("#start-cancel").addEventListener("click", () => $("#dlg-start").close());
  $("#start-apply").addEventListener("click", applyStart);
  $("#clear-free").addEventListener("click", () => {
    T.rows.forEach((r) => r && !r.red && r.native && T.cleared.add(r.aid));
    T.rows = padRows(T.rows.filter((r) => r && r.red));
    targetChanged();
  });
  $("#generate").addEventListener("click", generate);
  $("#cancel").addEventListener("click", () => engine.restart());

  $("#picker-search").addEventListener("input", renderPicker);
  $("#picker-sort").addEventListener("change", renderPicker);
  $("#picker-search").addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    $("#picker-list .pick:not(:disabled)")?.click();
  });
  $("#info-back").addEventListener("click", () => {
    infoStack.pop();
    const top = infoStack[infoStack.length - 1];
    if (top) showInfo(top.kind, top.id, top.level, false);
  });
  $("#dlg-info").addEventListener("close", () => { infoStack.length = 0; });
  for (const dlg of $$("dialog")) {
    dlg.addEventListener("click", (e) => { if (e.target === dlg) dlg.close(); }); // click on the backdrop
  }
  document.addEventListener("input", (e) => {
    if (e.target.id === "step-range") { R.step = Number(e.target.value); renderResult(); $("#step-range").focus(); }
  });

  $("#prefs-form").addEventListener("change", (e) => {
    const key = e.target.dataset.pref;
    if (!key) return;
    const f = PREF_FIELDS[key];
    if (f.kind === "bool") return setPref(key, e.target.checked);
    if (f.kind === "choice") return setPref(key, e.target.value);
    let v = Number(e.target.value);
    if (e.target.value === "" || Number.isNaN(v)) { renderPrefsForm(); return; }
    v = Math.min(Math.max(v, f.min), f.max);
    if (f.kind === "int") v = Math.round(v);
    setPref(key, v);
  });
  $("#prefs-download").addEventListener("click", () => {
    const blob = new Blob([prefsToToml(P)], { type: "text/plain" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "preferences.toml";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
  $("#prefs-file").addEventListener("change", async (e) => {
    const file = e.target.files[0];
    if (file) applyTomlText(await file.text(), file.name);
    e.target.value = "";
  });
  $("#prefs-apply").addEventListener("click", () => applyTomlText($("#prefs-text").value, "The text"));
  $("#prefs-reset").addEventListener("click", () => {
    P = structuredClone(G.default_prefs);
    savePrefs();
    renderPrefsForm();
    toast("Preferences reset to the defaults");
  });
  window.addEventListener("hashchange", () => {
    if (location.hash.length > 1 && location.hash.slice(1) !== encodeTarget() && decodeTarget(location.hash)) targetChanged();
  });
}

// =============================================================================================== start
async function main() {
  engine.start(); // Python loads while the page gets ready
  try {
    await loadGame();
  } catch (e) {
    $("#result").innerHTML = `<div class="error-box">Cannot load the game data: ${esc(e.message)}</div>`;
    return;
  }
  loadPrefs();
  wireEvents();
  renderPrefsSummary();
  const saved = location.hash.length > 1 ? location.hash : storageGet(STORE.target) || "";
  if (saved && decodeTarget(saved)) targetChanged();
  else renderTarget();
}

main();
