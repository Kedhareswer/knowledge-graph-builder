"use strict"
;(() => {
const $ = (s) => document.querySelector(s)
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]))
const PALETTE = ["#ff9374", "#83c8ff", "#ffd44f", "#8fe3b0", "#cdb8ff", "#ffa8d2", "#f2f0e6", "#ffb35c", "#7fded9", "#c3d86a"]
const still = matchMedia("(prefers-reduced-motion: reduce)").matches
cytoscape.use(cytoscapeFcose)
const DEMO = window.KB_DEMO || null // the view-only website: one finished graph and no server (see demo/)

let P = null, job = null, tab = "improve", selected = [], selEdge = null, hidden = new Set(), files = [], status = {}
let draft = { problem: "", paste: "", feedback: "", ask: "", more: "", discuss: "", test: "", answers: {} }
let plan = null, shown = "", trail = [], timer = 0, moreFiles = [], pairAt = 0, board = "sample", more = 3, just = []
let asked = -1 // the demo question that is open
let place = null, walk = [] // where you are on a big map (a kind, or one thing), and the way there

// ---------- talking to the server ----------
async function api(method, url, body) {
  if (DEMO) return fromFile(method, url)
  const opt = { method }
  if (body instanceof FormData) opt.body = body
  else if (body) { opt.body = JSON.stringify(body); opt.headers = { "Content-Type": "application/json" } }
  let r
  try { r = await fetch("/api" + url, opt) } catch { toast("The app isn't running. Start it again with: uv run python -m builder"); throw new Error("offline") }
  const data = await r.json().catch(() => ({}))
  if (!r.ok) { toast(typeof data.detail === "string" ? data.detail : "That didn't work (" + r.status + ")"); throw new Error(r.status) }
  return data
}
function fromFile(method, url) {
  if (method !== "GET") { toast("This demo is view-only. Get the app to change a graph."); throw new Error("view only") }
  if (url.includes("/find?q=")) {
    const q = decodeURIComponent(url.split("q=")[1]).toLowerCase()
    return DEMO.nodes.filter((n) => [n.name, ...(n.aliases || []), ...Object.values(n.props)].some((x) => String(x).toLowerCase().includes(q))).sort((a, b) => b.name.toLowerCase().includes(q) - a.name.toLowerCase().includes(q)).slice(0, 8)
  }
  return url.endsWith("/job") ? { state: "idle" } : structuredClone(DEMO)
}
const at = (path = "") => "/projects/" + P.id + path
function toast(text) { const t = $("#toast"); t.textContent = text; t.classList.add("on"); clearTimeout(toast.t); toast.t = setTimeout(() => t.classList.remove("on"), 7000) }

// A big graph arrives as counts only. The things on screen are fetched as they are needed.
const spots = (c) => [...new Set([...c.touched, ...c.gone, ...c.gone_edges.flatMap((k) => { const x = k.split("|"); return [x[0], x[2]] })])]
async function take(v) {
  const same = v.overview && P?.id === v.id && P.nodes
  if (place && (!same || v.proposal)) { place = null; walk = [] }
  else if (place) {
    const r = await api("POST", "/projects/" + v.id + "/map", { kind: place.kind, around: place.id, group: place.group })
    if (r.place && r.nodes.length) { place.fitted = false; Object.assign(v, { nodes: r.nodes, edges: r.edges }); Object.assign(place, r.place); P = v; return }
    place = null; walk = []; P = v; return
  }
  const keep = same && !v.nodes.length ? P.nodes.slice(0, 100).map((n) => n.id) : []
  if (v.overview) { const c = v.proposal, ids = [...new Set([...(c ? spots(c).slice(0, 120) : []), ...keep])]; if (ids.length) Object.assign(v, await api("POST", "/projects/" + v.id + "/map", { ids })) }
  P = v
}
async function ensure(ids) {
  if (!P.overview) return
  let have = P.nodes.map((n) => n.id); const want = ids.filter((i) => !have.includes(i))
  if (want.length) { if (place) { place = null; walk = []; have = [] } Object.assign(P, await api("POST", at("/map"), { ids: [...ids, ...have] })); drawBoard() }
}
// Open a kind of thing, one thing, or one branch of it. It replaces what was on the map.
async function visit(to) {
  const turn = visit.turn = (visit.turn || 0) + 1, r = await api("POST", at("/map"), { kind: to.kind, around: to.id, group: to.group })
  if (turn !== visit.turn || !r.place) return
  if (!(to.kind && P.kinds[to.kind] === 1)) { const on = new Set(r.nodes.map((n) => n.id)); await leave((i) => on.has(i) || i === "K:" + to.kind); if (turn !== visit.turn) return }
  if (to.kind && P.kinds[to.kind] === 1 && r.nodes.some((n) => n.label === to.kind)) { walk = []; return visit({ id: r.nodes.find((n) => n.label === to.kind).id }) }
  P.nodes = r.nodes; P.edges = r.edges
  place = { key: [to.kind, to.id, to.group].join("~") + (to.parts || []).map((x) => "~" + x.value).join(""), kind: to.kind, id: to.id, group: to.group, part: to.part, parts: to.parts, ...r.place }
  place.name = to.part || to.kind || (to.group ? to.group.split("|")[0] + " " + to.group.split("|")[2] : nodeBy(to.id).name)
  const i = walk.findIndex((x) => x.key === place.key)
  if (to.part) { const up = walk.findIndex((x) => (x.parts || []).length === to.parts.length - 1 && place.key.startsWith(x.key + "~") && x.kind === to.kind && x.id === to.id); walk = [...(up >= 0 ? walk.slice(0, up + 1) : [{ key: [to.kind, to.id, to.group].join("~"), kind: to.kind, id: to.id, group: to.group, name: to.kind || "Branch" }]), place] }
  else walk = to.kind ? [place] : i >= 0 ? [...walk.slice(0, i), place] : [...walk, place]
  selected = to.id && innerWidth > 760 ? [to.id] : []; selEdge = null; trail = []; just = []; choose.two = false
  render()
}

async function run(url, body) { // start a slow step, then watch it
  await api("POST", at(url), body || {})
  job = { state: "running", label: "Starting", done: 0, total: 0, seconds: 0 }
  render(); watch()
}
function watch() {
  clearTimeout(timer)
  const id = P.id
  timer = setTimeout(async () => {
    let j
    try { j = await api("GET", "/projects/" + id + "/job") } catch { return watch() }
    if (!P || P.id !== id) return
    if (j.state === "running") { job = j; drawWait(); return watch() }
    job = null
    if (j.state === "error") toast(j.error)
    if (j.result?.warning) toast(j.result.warning)
    const was = P.stage
    await take(await api("GET", "/projects/" + id))
    if (was !== P.stage || P.stage === "plan") plan = null
    if (was !== P.stage) { tab = "improve"; board = "sample" }
    if (P.proposal) { selected = []; selEdge = null }
    if (P.stage === "graph" && tab === "ask" && P.answers.length) { trail = P.answers.at(-1).used; await ensure(trail) }
    render(); if (P.proposal) look(spots(P.proposal)); else if (tab === "ask") look(trail); if (was !== P.stage) $("#body").scrollTop = 0; neoLater()
  }, 700)
}
function neoLater() { // the Neo4j copy is written in the background
  clearTimeout(neoLater.t); neoLater.t = setTimeout(async () => { if (!P) return; const j = await api("GET", at("/job")).catch(() => null); if (j) { const was = P.neo; P.neo = j.neo; P.neo_detail = j.neo_detail; drawHeader(); if (tab === "ask" && was !== j.neo && document.activeElement?.id !== "ask") render(); if (j.neo === "saving") neoLater() } }, 1500)
}
async function change(method, url, body) { await take(await api(method, at(url), body)); just = []; selected = selected.filter((i) => P.nodes?.some((n) => n.id === i)); if (selEdge && !P.edges?.some((e) => e.id === selEdge)) selEdge = null; render(); neoLater() }

async function open(id) {
  if (DEMO) id = DEMO.id
  clearTimeout(timer); selected = []; selEdge = null; trail = []; place = null; walk = []; hidden = new Set(); plan = null; job = null; shown = ""; tab = DEMO ? "ask" : "improve"; moreFiles = []; pairAt = 0; board = "sample"; more = 3; just = []; asked = -1
  draft = { ...draft, feedback: "", ask: "", more: "", discuss: "", test: "", answers: {} }
  if (!id) { P = null; files = files || []; status = await api("GET", "/status").catch(() => ({})); return render() }
  P = null; await api("GET", "/projects/" + id).then(take).catch(() => {})
  if (!P) { location.hash = ""; return }
  const j = await api("GET", at("/job")); if (j.state === "running") { job = j; watch() } else if (j.state === "error" && P.stage === "new") toast(j.error)
  render()
}
addEventListener("hashchange", () => open(location.hash.slice(1)))

// ---------- header ----------
function drawHeader() {
  if (DEMO) return
  $("#where").textContent = P ? P.name : ""
  $("#neo").textContent = !P?.built ? "" : { saved: "Saved in Neo4j", saving: "Saving to Neo4j", words: "Search by meaning is off", off: "Neo4j is off" }[P.neo] || ""
  document.title = P ? P.name + " | Knowledge Builder" : "Knowledge Builder"
}

// ---------- left panel ----------
function render() {
  const stage = P ? P.stage : "home"
  document.body.className = stage + (stage === "graph" && skin.wide ? " wide" : "")
  drawHeader()
  const TABS = DEMO ? [["ask", "Questions"], ["goals", "Tests"], ["data", "Sources"], ["improve", "Fixes"]] : [["improve", "Improve"], ["ask", "Ask"], ["goals", "Tests"], ["data", "Data"]]
  $("#tabs").innerHTML = stage === "graph" ? TABS.map(([k, t]) => '<button type="button" role="tab" data-tab="' + k + '" aria-selected="' + (tab === k) + '">' + t + "</button>").join("") + '<button type="button" class="hide" data-do="panel" aria-expanded="true" aria-label="Hide this panel">Hide</button>' : ""
  if (job) { $("#body").innerHTML = '<div class="wait" id="wait"></div>'; $("#foot").innerHTML = ""; drawWait() }
  else {
    const [body, foot] = { home, new: failedStart, questions, plan: planning, graph: () => (DEMO ? SHOW : { improve, ask, goals, data })[tab]() }[stage]()
    const y = $("#body").scrollTop, f = document.activeElement?.id
    $("#body").innerHTML = body; $("#foot").innerHTML = foot || ""; $("#body").scrollTop = y
    if (f && f !== document.activeElement?.id) document.getElementById(f)?.focus?.({ preventScroll: true })
  }
  if (stage === "home") fillProjects()
  drawBoard()
}
function drawWait() {
  const w = $("#wait"); if (!w) return render()
  const pct = job.total ? Math.round(job.done / job.total * 100) : 0
  const next = { new: "Next, it will ask you a few questions.", questions: "Next, you see the suggested designs, filled with a little of your real data.", plan: "What is read so far is saved, so nothing is lost if you stop.", graph: "Your graph stays as it is until you accept a change." }[P.stage]
  w.innerHTML = "<h1>" + esc(job.label) + '</h1><div class="track' + (job.total ? "" : " free") + '"><i style="' + (job.total ? "width:" + pct + "%" : "") + '"></i></div><p>' + (job.total ? job.done + " of " + job.total + " pieces. " : "") + job.seconds + ' seconds so far.</p><p class="small">' + next + "</p>"
}

const home = () => [
  '<h1>What do you want to figure out?</h1><p class="lead">Describe the problem and add your data. It asks a few questions, builds a graph you can see, and improves it with your feedback.</p>' +
  '<div class="field"><label for="problem">Your problem</label><textarea id="problem" data-draft="problem" rows="4" placeholder="Our orders keep arriving late. I want to see what causes the delays and who can fix them.">' + esc(draft.problem) + "</textarea></div>" +
  '<div class="row"><button type="button" class="btn" data-do="sample">Fill in the bakery example</button></div>' +
  (status.ai === false ? '<p class="bad field">Claude Code wasn\'t found on this computer. Install it, or add an API key to .env.</p>' : "") +
  (status.neo4j === false ? '<p class="field">Neo4j is off. You can still build. To save there too, run <b>docker compose up -d</b>.</p>' : "") +
  '<div id="projects"></div>',
  '<span class="small">Your data is sent to Claude ' + (status.provider === "api" ? "through the API." : "through your own login.") + '</span><button type="button" class="btn cta" data-do="create">Start</button>',
]
async function fillProjects() {
  const list = await api("GET", "/projects").catch(() => [])
  if (!$("#projects") || !list.length) return
  $("#projects").innerHTML = '<h2>Your graphs</h2><ul class="projects stack" style="gap:0">' + list.map((p) => '<li><button type="button" data-open="' + p.id + '"><b>' + esc(p.name) + "</b><span>" + esc(p.problem) + '</span></button><button type="button" class="icon" data-kill="' + p.id + '" data-name="' + esc(p.name) + '" aria-label="Delete ' + esc(p.name) + '">Delete</button></li>').join("") + "</ul>"
}
const failedStart = () => ["<h1>This didn't finish</h1><p class=\"lead\">The AI hasn't looked through your data yet.</p>", '<span></span><button type="button" class="btn cta" data-do="again">Try again</button>']

const questionBox = (q, i, value) => '<div class="q" data-q="' + i + '"><h2>' + esc(q.question) + '</h2><p class="small">' + esc(q.why) + '</p><div class="opts">' + q.options.map((o) => '<button type="button" data-opt="' + esc(o) + '" aria-pressed="' + (value === o) + '">' + esc(o) + "</button>").join("") + "</div>"
const questions = () => [
  "<h1>A few questions first</h1><p class=\"lead\">" + esc(P.summary) + "</p>" +
  P.questions.map((q, i) => { const v = draft.answers[i] ?? q.answer; return questionBox(q, i, v) + '<input type="text" data-answer="' + i + '" id="a' + i + '" aria-label="Your own answer" placeholder="Or write your own answer" value="' + esc(q.options.includes(v) ? "" : v) + '"></div>' }).join("") +
  (P.missing.length ? '<h2>Extra data that would help</h2><ul class="stack small">' + P.missing.map((m) => "<li>" + esc(m) + "</li>").join("") + "</ul>" : ""),
  '<span class="small">You can leave any of them blank.</span><button type="button" class="btn cta" data-do="answers">Plan the graph</button>',
]

const lineList = (l) => "<ul>" + l.map((x) => "<li>" + esc(x) + "</li>").join("") + "</ul>"
const span = (s) => s < 90 ? s + " seconds" : Math.round(s / 60) + " minutes"
const planBody = () => ({ schema: { labels: plan.labels, relationships: plan.relationships }, goals: plan.goals, columns: plan.columns })
const savePlan = async () => { await take(await api("PUT", at("/plan"), planBody())); plan = null }
function planning() {
  plan ||= { labels: structuredClone(P.schema.labels), relationships: structuredClone(P.schema.relationships), goals: P.goals.map((g) => g.question), columns: [] }
  const pick = (id, label) => '<select id="' + id + '" aria-label="' + label + '">' + plan.labels.map((l) => "<option>" + esc(l.name) + "</option>").join("") + "</select>", c = P.plan_proposal, e = P.estimate
  const col = (m, i, n, key, title) => '<label><span>' + title + '</span><select data-col="' + key + '" data-table="' + m.id + '" data-node="' + i + '"><option value="">None</option>' + m.columns.map((x) => "<option" + (x === n[key] ? " selected" : "") + ">" + esc(x) + "</option>").join("") + "</select></label>"
  return [
    '<h1>Shape your knowledge base</h1><p class="lead">These designs fit your problem and data. Pick one, then change anything. Nothing is built yet.</p>' +
    (P.paused ? '<p class="note">Reading stopped early. ' + esc(P.paused) + " What was read is saved. Press Build to carry on.</p>" : "") +
    (c ? '<div class="change" style="margin:16px 0 20px"><h2>' + (c.lines.length ? "Suggested change to the plan" : "About the plan") + '</h2><p style="margin-top:6px">' + esc(c.reply) + "</p>" + (c.lines.length ? lineList(c.lines) : "") + '<div class="row">' + (c.lines.length ? '<button type="button" class="btn cta" data-do="planyes">Use it</button><button type="button" class="btn" data-do="planno">Discard</button>' : '<button type="button" class="btn" data-do="planno">OK</button>') + "</div></div>" : "") +
    (P.designs.length ? '<div class="stack">' + P.designs.map((d, i) => '<button type="button" class="design" data-design="' + i + '" aria-pressed="' + (i === P.design) + '"><b>' + esc(d.name) + (i ? "" : " <em>Recommended</em>") + "</b><span>" + esc(d.idea) + "</span>" + (i === P.design ? "<span><b>Good for:</b> " + esc(d.good_for) + "</span><span><b>Leaves out:</b> " + esc(d.leaves_out) + "</span>" : "") + "</button>").join("") + "</div>" : "") +
    '<h2>Tell it what to change</h2><textarea id="discuss" data-draft="discuss" rows="2" style="min-height:64px" placeholder="Track suppliers too, and I don\'t need prices.">' + esc(draft.discuss) + '</textarea><div class="row"><button type="button" class="btn" data-do="discuss">Suggest a new plan</button></div>' +
    '<h2>Kinds of things</h2><p class="small">Each dot in the graph is one of these. Its details are listed under it.</p><div class="stack" style="gap:16px">' + plan.labels.map((l, i) => '<div class="kind"><i class="dot" style="background:' + color(l.name) + '"></i><input type="text" data-label="' + i + '" id="l' + i + '" aria-label="Name" value="' + esc(l.name) + '"><button type="button" class="icon" data-dellabel="' + i + '" aria-label="Remove ' + esc(l.name) + '">Remove</button><p class="small">' + esc(l.description) + (l.identity ? " Told apart by " + esc(l.identity) + "." : "") + '</p><div class="details">' + (l.properties || []).map((d, j) => '<button type="button" data-delprop="' + i + "," + j + '" title="' + esc(d.meaning) + '" aria-label="Remove the detail ' + esc(d.name) + '">' + esc(d.name) + ' <span aria-hidden="true">×</span></button>').join("") + '<input type="text" data-newprop="' + i + '" id="p' + i + '" aria-label="Add a detail to ' + esc(l.name) + '" placeholder="Add a detail"></div></div>').join("") + '</div><div class="row"><button type="button" class="btn" data-do="addlabel">Add a kind</button></div>' +
    '<h2>Allowed connections</h2><div class="stack" style="gap:0">' + plan.relationships.map((r, i) => '<div class="rel"><span>' + esc(r.from) + " <b>" + esc(r.type) + "</b> " + esc(r.to) + '</span><button type="button" class="icon" data-delrel="' + i + '" aria-label="Remove this connection">Remove</button></div>').join("") + "</div>" +
    '<div class="addrel">' + pick("rf", "From") + '<input type="text" id="rt" aria-label="Connection" placeholder="connects to">' + pick("ro", "To") + '<button type="button" class="btn" data-do="addrel">Add</button></div>' +
    (P.mapping?.length ? '<h2>How your tables are read</h2><p class="small">The ID column keeps two things with the same name apart.</p>' + P.mapping.map((m) => '<h3 class="tname">' + esc(m.name) + "</h3>" + m.nodes.map((n, i) => { const w = plan.columns.find((x) => x.table === m.id && x.node === i) || n; return '<div class="cols"><b>' + esc(n.label) + "</b>" + col(m, i, w, "name_column", "Name") + col(m, i, w, "id_column", "ID") + "</div>" }).join("") + '<p class="small" style="margin-top:8px">Each row connects ' + esc(m.edges.map((x) => m.nodes.find((n) => n.key === x.from).label + " " + x.type + " " + m.nodes.find((n) => n.key === x.to).label).join(", ") || "nothing") + ".</p>" + m.loose.map((k) => '<p class="bad">“' + esc(m.nodes.find((n) => n.key === k).name_column || k) + '” is connected to nothing, so questions about it can\'t be answered. Say above how it connects.</p>').join("")).join("") : "") +
    '<h2>Questions it must answer</h2><p class="small">These become your tests. They run after building, and again when you change something.</p><div class="stack">' + plan.goals.map((g, i) => '<div class="line"><textarea rows="2" style="min-height:0" data-goal="' + i + '" id="g' + i + '" aria-label="Question">' + esc(g) + '</textarea><button type="button" class="icon" data-delgoal="' + i + '" aria-label="Remove this question">Remove</button></div>').join("") + '</div><div class="row"><button type="button" class="btn" data-do="addgoal">Add a question</button></div>' +
    '<h2>What building takes</h2><p class="small">' + (e.rows ? e.rows.toLocaleString("en") + " table rows, filled in by code. " : "") + (e.pieces ? e.pieces.toLocaleString("en") + (e.pieces === 1 ? " piece" : " pieces") + " of text for the AI to read. " : "") + "About " + span(e.seconds) + (e.cost >= .01 ? ", worth about $" + e.cost.toFixed(2) + " at API prices, plus the tests" : "") + ".</p>",
    '<button type="button" class="btn" data-do="back">Back</button><button type="button" class="btn cta" data-do="build">' + (P.paused ? "Carry on building" : "Build the graph") + "</button>",
  ]
}

const nodeBy = (id) => (P.stage === "plan" ? P.sample?.nodes || [] : P.nodes).find((n) => n.id === id)
const count = (n, one, many = one + "s") => n.toLocaleString("en") + " " + (n === 1 ? one : many)
const WORD = { yes: "Answered", partly: "Partly", no: "Not yet" }
const VERDICT = { better: "Better", worse: "Worse", changed: "Changed, you decide", same: "Same answer", untouched: "Not affected" }
const doubt = (a) => a.unsure?.length ? '<p class="bad">Check this: ' + esc(a.unsure.join(", ")) + " isn't in the evidence.</p>" : ""
const sums = (a) => a.counts ? "<details><summary>See the counts</summary><pre>" + esc(a.counts) + "</pre></details>" : ""
const sideBySide = (a, b, one = "Before", two = "After") => '<div class="versus"><div><b>' + one + "</b><p>" + esc(a.answer) + "</p>" + doubt(a) + "</div><div><b>" + two + "</b><p>" + esc(b.answer) + "</p>" + doubt(b) + sums(b) + "</div></div>"
const badge = (v) => '<span class="verdict ' + v + '">' + VERDICT[v] + "</span>"
// What a waiting change does: the size and health from code at once, answers when asked for, raw counts folded away
function effects(c) {
  const i = c.impact; if (!i) return ""
  let h = i.health.length ? '<table class="effect">' + i.health.map(([k, a, b]) => "<tr><td>" + esc(k) + "</td><td>" + a.toLocaleString("en") + "</td><td>to</td><td><b>" + b.toLocaleString("en") + "</b></td></tr>").join("") + "</table>" : ""
  if (!c.compare) return h
  const rows = c.compare.filter((r) => r.after), rest = c.compare.length - rows.length, n = (v) => rows.filter((r) => r.verdict === v).length
  const sum = [["better", "better"], ["worse", "worse"], ["changed", "changed"], ["same", "the same"]].filter(([v]) => n(v)).map(([v, w]) => n(v) + " " + w); if (rest) sum.push(rest + " not affected")
  return h + '<h3 class="tests">Your test questions: ' + sum.join(", ") + "</h3>" + rows.map((r) => '<details class="test"' + (["better", "worse", "changed"].includes(r.verdict) ? " open" : "") + "><summary>" + badge(r.verdict) + " " + esc(r.question) + "</summary>" + (r.difference && r.verdict !== "same" ? "<p>" + esc(r.difference) + "</p>" : "") + sideBySide(r.before, r.after) + "</details>").join("")
}
function shifts(c) {
  const by = {}; for (const x of c.impact?.counts || []) (by[x.question] ||= []).push(x)
  const q = Object.entries(by); if (!q.length) return ""
  return '<details class="counts"><summary>Counts it changes for ' + count(q.length, "question") + "</summary>" + q.map(([k, xs]) => '<div class="shift"><p class="small">' + esc(k) + "</p>" + xs.map((x) => x.before.map((l) => "<del>" + esc(l.trim()) + "</del>").join("") + x.after.map((l) => "<ins>" + esc(l.trim()) + "</ins>").join("")).join("") + "</div>").join("") + "</details>"
}
function improve() {
  let h = ""
  const c = P.proposal
  if (c) {
    const any = c.lines.length || c.rules.length
    h += '<div class="change"><h2>' + (any ? "Suggested change" : "It needs more from you") + '</h2><p style="margin-top:6px">' + esc(c.reply) + "</p>" +
      (c.lines.length ? "<ul>" + c.lines.map((l) => "<li>" + esc(l) + "</li>").join("") + "</ul>" : "") +
      c.rules.map((r) => '<p style="margin-top:10px"><b>Rule to remember:</b> ' + esc(r) + "</p>").join("") +
      effects(c) + '<div class="row">' + (any ? '<button type="button" class="btn cta" data-do="accept">Keep it</button>' + (c.size && !c.compare && P.goals.length ? '<button type="button" class="btn" data-do="compare">Test it first</button>' : "") + '<button type="button" class="btn" data-do="reject">Discard</button>' : '<button type="button" class="btn" data-do="reject">OK</button>') + "</div>" + shifts(c) + "</div>"
  }
  h += '<h2>Tell it what to change</h2><textarea id="feedback" data-draft="feedback" rows="3" placeholder="Dale Dairy also supplies butter. Vans are not important, remove them.">' + esc(draft.feedback) + '</textarea><div class="row"><button type="button" class="btn cta" data-do="feedback">Suggest changes</button>' +
    (selected.length && selected.every(nodeBy) ? '<span class="small">About ' + esc(selected.map((i) => nodeBy(i)?.name).join(", ")) + "</span>" : "") + "</div>"
  const L = P.lookalikes
  if (L.length) {
    pairAt %= L.length
    const x = L[pairAt], side = (n) => '<button type="button" data-show="' + esc(n.id) + '"><b>' + esc(n.name) + "</b><span>" + esc(n.label) + ", " + count(n.links, "connection") + "</span></button>"
    h += "<h2>Are these the same?</h2><p class=\"small\">" + (L.length > 1 ? (L.length === 12 ? "12 or more" : L.length) + " pairs look alike." : "This pair looks alike.") + ' Merging keeps the connections of both.</p><div class="pair">' + side(x.a) + side(x.b) + '</div><div class="row"><button type="button" class="btn" data-do="same">Same, merge them</button><button type="button" class="btn" data-do="apart">Different</button>' + (L.length > 1 ? '<button type="button" class="btn" data-do="nextpair">Later</button>' : "") + "</div>"
  }
  const F = P.findings, I = P.ideas
  if (F.length || I.length) {
    h += '<h2>Suggested fixes</h2><p class="small">You see what each one does before you keep it.</p>' +
      I.map((x, i) => '<div class="fix"><h3>' + esc(x.title) + "</h3><p>" + esc(x.why) + '</p><div class="row"><button type="button" class="btn" data-idea="' + i + '">Preview</button></div></div>').join("") +
      F.slice(0, more).map((x) => '<div class="fix"><h3>' + esc(x.title) + "</h3><p>" + esc(x.why) + '</p><div class="row">' + (x.ask ? '<button type="button" class="btn" data-askfix="' + esc(x.id) + '">Look for connections</button>' : "") + x.choices.map((l, i) => '<button type="button" class="btn" data-fix="' + esc(x.id) + '" data-choice="' + i + '">' + esc(l) + "</button>").join("") + (x.about.length ? '<button type="button" class="icon" data-look="' + esc(x.id) + '">Show</button>' : "") + '<button type="button" class="icon" data-dismiss="' + esc(x.id) + '">Ignore</button></div></div>').join("") +
      (P.findings_total > more ? '<div class="row"><button type="button" class="btn" data-do="morefixes">Show more (' + (P.findings_total - more).toLocaleString("en") + ")</button></div>" : "")
  }
  if (P.review.length) h += '<h2>Questions for you</h2><p class="small">Your answers fill gaps in the graph.</p>' + P.review.map((q, i) => questionBox(q, i, null).replace('class="q"', 'class="q" style="margin-top:20px"') + '<div class="line"><input type="text" id="r' + i + '" aria-label="Your own answer" placeholder="Or write your own answer"><button type="button" class="btn" data-send="' + i + '">Send</button><button type="button" class="icon" data-skip="' + i + '">Skip</button></div></div>').join("")
  if (!L.length && !P.review.length && !c && !F.length && !I.length) h += '<h2>Nothing is waiting for you</h2><p class="small">Run the tests on the Tests tab to find the next gap.</p>'
  if (P.paused) h += '<p class="note">Reading stopped early. ' + esc(P.paused) + " Press “Read new data” on the Data tab to carry on.</p>"
  if (P.failed) h += '<p class="bad field">' + P.failed + ' pieces of text could not be read. Press “Read new data” on the Data tab to try again.</p>'
  return [h]
}
const ask = () => ['<h2>Ask your graph</h2>' + (P.proposal?.size ? '<p class="note">A change is waiting. You get the answer with and without it.</p>' : "") + (P.neo === "words" ? '<p class="note">Search by meaning is off, so passages are found by their words only. ' + esc(P.neo_detail) + "</p>" : "") + '<textarea id="ask" data-draft="ask" rows="2" style="min-height:64px" placeholder="Who can fix the flour delays?">' + esc(draft.ask) + '</textarea><div class="row"><button type="button" class="btn cta" data-do="ask">Ask</button></div><div style="margin-top:20px">' +
  P.answers.map((a, i) => ({ a, i })).reverse().map(({ a, i }) => '<div class="answer"><h3>' + esc(a.question) + "</h3>" +
    (a.trial ? "<p>" + badge(a.verdict) + (a.difference && a.verdict !== "same" ? " " + esc(a.difference) : "") + "</p>" + sideBySide(a, a.trial, "Without the change", "With the change") : a.before ? "<p>" + badge(a.verdict) + (a.difference && a.verdict !== "same" ? " " + esc(a.difference) : "") + "</p>" + sideBySide(a.before, a) : "<p>" + esc(a.answer) + "</p>" + (a.verdict === "untouched" ? '<p class="small">The waiting change doesn\'t affect this answer.</p>' : "") + doubt(a) + (a.missing ? '<p class="small">' + esc(a.missing) + "</p>" : "") + sums(a)) +
    '<div class="links">' + (a.used.length ? '<button type="button" class="trail" data-trail="' + i + '">Show the ' + count(a.used.length, "thing") + " it used</button>" : "") + (a.stale ? '<button type="button" class="trail" data-again="' + i + '">The graph changed. Ask again</button>' : "") + (P.goals.some((g) => g.question === a.question) ? "" : '<button type="button" class="trail" data-totest="' + i + '">Add to tests</button>') + "</div></div>").join("") + "</div>"]
const goals = () => {
  const ok = P.goals.filter((g) => g.status === "yes").length, old = P.goals.filter((g) => g.stale || !g.status).length
  return ["<h2>Can the graph solve your problem?</h2><p class=\"small\">It fully answers " + ok + " of " + count(P.goals.length, "test question") + "." + (old ? " " + count(old, "answer") + (old === 1 ? " is" : " are") + " from before your last change." : "") + '</p><div class="row"><button type="button" class="btn cta" data-do="review">Run the tests</button></div><div style="margin-top:18px">' + P.goals.map((g, i) => '<div class="goal"><h3>' + esc(g.question) + "</h3>" + (g.status ? '<p><span class="' + g.status + '">' + WORD[g.status] + ".</span> " + esc(g.answer) + "</p>" + doubt(g) + (g.missing ? '<p class="small">' + esc(g.missing) + "</p>" : "") + (g.confirmed === "before" ? '<p class="small">You marked an earlier answer right. This one is worded differently.</p>' : "") + sums(g) : '<p class="small">Not tested yet.</p>') + '<div class="links">' + (g.status ? '<button type="button" class="trail" data-right="' + i + '" aria-pressed="' + (g.confirmed === "now") + '">' + (g.confirmed === "now" ? "You marked this right" : "This is right") + "</button>" : "") + '<button type="button" class="trail" data-untest="' + i + '">Remove</button></div></div>').join("") + '</div><p class="small">Mark an answer right, and later changes are compared with it.</p><div class="line" style="margin-top:12px"><input type="text" id="test" data-draft="test" aria-label="New test question" placeholder="Add a test question" value="' + esc(draft.test) + '"><button type="button" class="btn" data-do="addtest">Add</button></div>']
}
const data = () => {
  const rules = P.edits.filter((e) => !e.off).flatMap((e) => e.rules), left = P.reads
  return ["<h2>Your data</h2><div style=\"margin-top:10px\">" + P.sources.map((s) => '<div class="src"><div><b>' + esc(s.name) + '</b><p class="small">' + (s.kind === "table" ? count(s.size, "row") : s.size.toLocaleString("en") + " characters") + (s.read ? "" : ", not read yet") + (s.note ? ". " + esc(s.note) : "") + "</p></div>" + (P.sources.length > 1 ? '<button type="button" class="icon" data-dropsource="' + s.id + '" data-name="' + esc(s.name) + '">Remove</button>' : "") + "</div>").join("") + "</div>" +
    '<div class="field"><label for="more">Add more</label><textarea id="more" data-draft="more" rows="2" style="min-height:64px" placeholder="Paste text or a table">' + esc(draft.more) + '</textarea></div><div class="row"><label class="btn" style="cursor:pointer">Choose files<input type="file" id="morefiles" multiple hidden></label><button type="button" class="btn" data-do="addmore">Add</button>' + (left ? '<button type="button" class="btn cta" data-do="readnew">Read new data</button>' : "") + "</div>" + (moreFiles.length ? '<p class="small" style="margin-top:8px">' + esc(moreFiles.map((f) => f.name).join(", ")) + "</p>" : "") +
    "<h2>Rules it follows</h2>" + (rules.length ? '<ul class="hist" style="margin-top:8px">' + rules.map((r) => "<li>" + esc(r) + "</li>").join("") + "</ul>" : '<p class="small">None yet. Feedback such as “always ignore test orders” becomes a rule.</p>') +
    "<h2>Your changes</h2>" + (P.edits.length ? '<ul class="hist" style="margin-top:8px">' + [...P.edits].reverse().map((e) => '<li class="past' + (e.off ? " off" : "") + '"><div>' + esc(e.summary) + '<p class="small">' + (e.off ? "Turned off" : e.skipped ? "Part of this no longer applies" : esc(e.effect)) + '</p></div><button type="button" class="icon" data-switch="' + e.id + '" data-off="' + (e.off ? "" : 1) + '">' + (e.off ? "Turn on" : "Turn off") + "</button></li>").join("") + '</ul><div class="row"><button type="button" class="btn" data-do="undo">Undo the last one</button></div>' : '<p class="small">None yet. They are replayed when you add data, so a fix stays fixed.</p>') +
    (P.dropped.length ? '<h2>Left out</h2><p class="small">These facts didn\'t fit the plan.</p><ul class="hist" style="margin-top:8px">' + P.dropped.map((d) => "<li>" + esc(d.text) + "</li>").join("") + "</ul>" : "") +
    '<h2>This project</h2><p class="small">' + (P.usage.calls || 0) + " AI calls so far" + (P.usage.cost ? ", worth about $" + P.usage.cost.toFixed(2) + " at API prices" : "") + '.</p><div class="row"><a class="btn" style="text-decoration:none" href="/api/projects/' + P.id + '/export">Download as JSON</a><button type="button" class="btn" data-do="reread">Read everything again</button></div>']
}

// ---------- the view-only demo: the same graph, read instead of changed ----------
const SHOW = {
  ask: () => ["<h1>Why are the cakes late?</h1><p class=\"lead\">A made-up bakery has a page of meeting notes and a table of orders. The app read both and drew this map. Pick a question to see which dots the answer came from.</p><div class=\"asks\">" +
    P.answers.map((a, i) => '<div class="askbox' + (i === asked ? " on" : "") + '"><button type="button" id="ask' + i + '" data-asked="' + i + '" aria-expanded="' + (i === asked) + '" aria-controls="said' + i + '">' + esc(a.question) + '</button><div class="said" id="said' + i + '"' + (i === asked ? "" : " inert") + "><div><p>" + esc(a.answer) + "</p>" + (a.missing ? '<p class="small"><b>Still unknown.</b> ' + esc(a.missing) + "</p>" : "") + sums(a) + "</div></div></div>").join("") + "</div>" +
    '<p class="small hintline">Or click any dot or line to see where it came from.</p>'],
  goals: () => ["<h2>Can the graph solve the problem?</h2><p class=\"small\">The app writes test questions before it builds, then marks its own answers. It fully answers " + P.goals.filter((g) => g.status === "yes").length + " of " + P.goals.length + '.</p><div style="margin-top:18px">' + P.goals.map((g) => '<div class="goal"><h3>' + esc(g.question) + '</h3><p><span class="' + g.status + '">' + WORD[g.status] + ".</span> " + esc(g.answer) + "</p>" + (g.missing ? '<p class="small">' + esc(g.missing) + "</p>" : "") + sums(g) + "</div>").join("") + "</div>"],
  data: () => ["<h2>What the app was given</h2><p class=\"small\">One line in the notes tries to trick the AI into adding a fake company. It isn't on the map.</p>" + P.originals.map((s) => '<h3 class="tname">' + esc(s.name) + "</h3>" + (s.kind === "table" ? '<div class="scroll" tabindex="0" role="region" aria-label="' + esc(s.name) + '"><table><tr>' + s.columns.map((c) => "<th>" + esc(c) + "</th>").join("") + "</tr>" + s.rows.map((r) => "<tr>" + s.columns.map((c) => "<td>" + esc(r[c]) + "</td>").join("") + "</tr>").join("") + "</table></div>" : '<div class="notes">' + s.text.split(/\n\s*\n/).map((t) => "<p>" + esc(t) + "</p>").join("") + "</div>")).join("")],
  improve: () => ["<h2>What was corrected</h2><p class=\"small\">The AI's first map had gaps and doubles. In the app you fix them by clicking, or by saying what is wrong.</p><ul class=\"hist\" style=\"margin-top:12px\">" + P.edits.map((e) => "<li>" + esc(e.summary.replace("From your answers: ", "")).split("; ").join("<br>") + (e.effect ? '<p class="small">' + esc(e.effect) + "</p>" : "") + "</li>").join("") + "</ul>"],
}
// Pointing at a question lights its dots. Picking it opens the answer and moves the map there.
function preview(i) { if (tab !== "ask" || selected.length || selEdge || moving) return; const want = i >= 0 ? P.answers[i].used : asked >= 0 ? P.answers[asked].used : []; if (want !== trail) { trail = want; marks() } }
function openAnswer(i) {
  asked = asked === i ? -1 : i; trail = asked >= 0 ? P.answers[asked].used : []; selected = []; selEdge = null; hidden.clear()
  document.querySelectorAll(".askbox").forEach((b, k) => { b.classList.toggle("on", k === asked); b.firstChild.setAttribute("aria-expanded", k === asked); b.lastChild.inert = k !== asked })
  if (moving) settle()
  drawTools(); drawCard(); marks(); asked >= 0 ? look(trail) : glideOut()
  if (asked >= 0 && innerWidth <= 760) setTimeout(() => { const b = $("#ask" + asked); if (b) scrollTo({ top: scrollY + b.getBoundingClientRect().top - $(".board").offsetHeight - 6, behavior: still ? "auto" : "smooth" }) }, 380)
}
const glideOut = () => { settle(); still ? fit() : cy.stop().animate(view(), { duration: 550, easing: "ease-in-out", complete: tidyLabels }) }
if (DEMO) for (const [ev, on] of [["mouseover", true], ["mouseout", false]]) $("#body").addEventListener(ev, (e) => { const b = e.target.closest("[data-asked]"); if (b && !b.contains(e.relatedTarget)) preview(on ? +b.dataset.asked : -1) })

// ---------- board ----------
const labels = () => (plan && P.stage === "plan" ? plan.labels : P.schema.labels).map((l) => l.name)
// ---------- the look of the map: yours to change, kept in this browser ----------
const LOOKS = {
  paper: { bg: "#f4f4ee", shapes: "kind", fill: "color", lines: "bent", branch: "label" },
  soft: { bg: "#fafafc", shapes: "round", fill: "ring", lines: "curved", branch: "circle" },
  night: { bg: "#143c2f", shapes: "round", fill: "color", lines: "straight", branch: "label" },
}
const FRESH = () => ({ style: "paper", ...LOOKS.paper, motion: "lively", names: "medium", kinds: {}, by: {} })
let skin = FRESH(), editing = false
try { skin = { ...skin, ...JSON.parse(localStorage.getItem("kb-look") || "{}") } } catch {}
const SHAPES = { burst: "Star burst", hexagon: "Hexagon", ellipse: "Circle", rectangle: "Square", triangle: "Triangle", diamond: "Diamond", pentagon: "Pentagon", star: "Star", octagon: "Octagon" }
const BURST = Array.from({ length: 24 }, (_, i) => { const a = i * Math.PI / 12, r = i % 2 ? .78 : 1; return [Math.cos(a) * r, Math.sin(a) * r] })
const shade = (l, level) => level ? mix(color(l), light(skin.bg) ? "#ffffff" : skin.bg, { Advanced: 0, Intermediate: .5, Beginner: .78 }[level] ?? .93) : color(l)
const color = (l) => skin.kinds[l]?.color || PALETTE[Math.max(0, labels().indexOf(l)) % PALETTE.length]
const shapeOf = (l) => skin.kinds[l]?.shape || (skin.shapes === "round" ? "ellipse" : Object.keys(SHAPES)[Math.max(0, labels().indexOf(l)) % 9])
const rgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16))
const mix = (a, b, t) => "#" + rgb(a).map((x, i) => Math.round(x + (rgb(b)[i] - x) * t).toString(16).padStart(2, "0")).join("")
const light = (h) => { const [r, g, b] = rgb(h); return r * .299 + g * .587 + b * .114 > 140 }
const ink = () => light(skin.bg) ? "#16201b" : "#ffffff"
const textSize = () => ({ small: .86, medium: 1, large: 1.2 })[skin.names] || 1
function icon(l) {
  const s = shapeOf(l), ring = (n, r = 1, turn = -Math.PI / 2, inner) => Array.from({ length: inner ? n * 2 : n }, (_, i) => { const a = turn + i * 2 * Math.PI / (inner ? n * 2 : n), q = inner && i % 2 ? inner : r; return [Math.cos(a) * q, Math.sin(a) * q] })
  const pts = { burst: BURST, hexagon: ring(6, 1, 0), triangle: [[0, -.9], [1, .85], [-1, .85]], diamond: ring(4), pentagon: ring(5), star: ring(5, 1, -Math.PI / 2, .45), octagon: ring(8, 1, Math.PI / 8), rectangle: [[-.85, -.85], [.85, -.85], [.85, .85], [-.85, .85]] }[s]
  const paint = 'fill="' + (skin.fill === "ring" ? "#fff" : color(l)) + '" stroke="' + (skin.fill === "ring" ? mix(color(l), "#16201b", .15) : "#16201b") + '" stroke-width="' + (skin.fill === "ring" ? .4 : .16) + '"'
  return '<svg class="shape" viewBox="-1.25 -1.25 2.5 2.5" aria-hidden="true">' + (pts ? '<polygon points="' + pts.map((p) => p.map((x) => x.toFixed(2)).join(",")).join(" ") + '" stroke-linejoin="round" ' + paint + "/>" : '<circle r="1" ' + paint + "/>") + "</svg>"
}
function mapStyle() {
  const fg = ink(), bg = skin.bg, day = light(bg), line = mix(bg, fg, day ? .62 : .5), soft = mix(bg, fg, day ? .36 : .32), accent = day ? "#e4481c" : "#ffd44f", tag = day ? "#ffffff" : mix(bg, "#000000", .35), ring = skin.fill === "ring", round = skin.branch === "circle"
  const flow = { bent: { "curve-style": "segments", "edge-distances": "node-position", "segment-distances": (e) => e.scratch("bend")?.d || "0", "segment-weights": (e) => e.scratch("bend")?.w || "0.5", "segment-radii": 0 }, curved: { "curve-style": "unbundled-bezier", "control-point-distances": (e) => e.scratch("bow") || 0, "control-point-weights": .5 }, straight: { "curve-style": "straight" } }[skin.lines]
  return [
    { selector: "node", style: { "background-color": ring ? (day ? "#ffffff" : bg) : "data(color)", width: "data(size)", height: "data(size)", shape: (n) => { const s = shapeOf(n.data("label")); return s === "burst" ? "polygon" : s }, "shape-polygon-points": BURST.flat().map((x) => x.toFixed(3)).join(" "), "border-width": ring ? 3 : day ? 1.5 : 0, "border-color": ring ? (day ? (n) => mix(n.data("color"), "#16201b", .15) : "data(color)") : fg, label: "data(name)", color: fg, "font-family": "Bricolage, system-ui, sans-serif", "font-size": 14, "font-weight": day ? 500 : 600, "text-valign": "bottom", "text-margin-y": 6, "text-wrap": "wrap", "text-max-width": 130, "text-outline-color": bg, "text-outline-width": 2.5, "overlay-opacity": 0 } },
    { selector: "edge", style: { width: day ? 1.5 : 2, "line-color": line, "target-arrow-color": line, "source-arrow-color": line, "target-arrow-shape": "triangle", "arrow-scale": day ? .75 : 1, "curve-style": "bezier", "control-point-step-size": 46, "overlay-opacity": 0, "font-family": "Cascadia Code, Consolas, monospace", "font-size": 11, color: fg, "text-background-color": tag, "text-background-opacity": 1, "text-background-padding": 4, "text-background-shape": "roundrectangle" } },
    { selector: "edge.flow", style: { ...flow, ...(skin.lines === "curved" ? { "source-arrow-shape": "circle" } : {}) } },
    { selector: "edge.dense", style: { width: 1.2, "line-opacity": .4, "arrow-scale": .6 } },
    { selector: "edge.named", style: { label: "data(type)" } },
    { selector: "edge.hub", style: { width: 1.2, "line-color": soft, "line-opacity": day ? .8 : .5, "line-style": "dashed", "line-dash-pattern": [3, 6], "target-arrow-shape": "none", "source-arrow-shape": "none", "curve-style": "straight" } },
    { selector: "node.branch", style: { shape: round ? "ellipse" : "round-rectangle", "background-color": tag, "border-width": round ? 4 : 1.5, "border-color": round ? "data(color)" : day ? fg : "data(color)", "text-valign": "center", "text-halign": "center", "text-margin-x": 0, "text-margin-y": 0, "text-outline-width": 0, "z-index": 5, ...(round ? { "underlay-color": fg, "underlay-opacity": .06, "underlay-padding": 9, "underlay-shape": "ellipse" } : {}) } },
    { selector: "edge.stem", style: { width: day ? 1.8 : 3, "line-color": fg, "target-arrow-color": fg, "source-arrow-color": fg } },
    { selector: "edge.plain", style: { "target-arrow-shape": "none", "source-arrow-shape": "none" } },
    { selector: "node.hub", style: { "background-color": "data(color)", "border-width": day ? 2.5 : 5, "border-color": fg, "z-index": 5 } },
    { selector: ".quiet", style: { "text-opacity": 0, "text-background-opacity": 0, "text-outline-opacity": 0 } },
    { selector: ".faded", style: { opacity: .18 } },
    { selector: "node.lit", style: { "border-width": 4, "border-color": fg } },
    { selector: "edge.lit", style: { width: day ? 2.5 : 3.5, "line-opacity": 1, "line-color": accent, "target-arrow-color": accent, "source-arrow-color": accent } },
    { selector: ".touched", style: { "border-width": 5, "border-color": accent } },
    { selector: ".gone", style: { opacity: .6, "border-width": 4, "border-color": "#ff7a5c", "border-style": "dashed", "line-style": "dashed", "line-color": "#ff7a5c", "target-arrow-color": "#ff7a5c" } },
    { selector: "node.fresh", style: { "border-width": 5, "border-color": "#35b56c", "border-style": "dashed" } },
    { selector: "edge.fresh", style: { "line-style": "dashed", width: 3, "line-opacity": 1, "line-color": "#35b56c", "target-arrow-color": "#35b56c" } },
    { selector: ".off", style: { display: "none" } },
    { selector: "node.peek", style: { "z-index": 99, "text-opacity": 1, "text-outline-opacity": 1, "text-background-color": tag, "text-background-opacity": 1, "text-background-padding": 4 } },
    { selector: "node.peek[tip]", style: { label: "data(tip)" } },
  ]
}
// The board's own words and buttons follow the map's colours
function paintBoard() {
  const b = $(".board").style, on = P && (P.stage === "graph" || P.stage === "plan"), fg = ink()
  for (const [k, v] of Object.entries({ "--bg": skin.bg, "--fg": fg, "--dim": mix(skin.bg, fg, .72), "--chip": mix(skin.bg, fg, light(skin.bg) ? .07 : .14), "--over": mix(skin.bg, fg, light(skin.bg) ? .14 : .26) })) on ? b.setProperty(k, v) : b.removeProperty(k)
  $(".board").classList.toggle("mine", !!on)
}
function relook(now = {}) { // apply a change to the look at once
  Object.assign(skin, now); try { localStorage.setItem("kb-look", JSON.stringify(skin)) } catch {}
  if (!P) return
  settle(); cy.batch(() => { cy.elements().removeStyle("width height"); cy.nodes().forEach((n) => { n.data("color", shade(n.data("label"), n.data("level"))) }) }); cy.style(mapStyle()); shapeLines()
  paintBoard(); $("#find")?.blur(); drawTools(); marks(); float()
}

const cy = cytoscape({ container: $("#cy"), minZoom: .15, maxZoom: 2.5, boxSelectionEnabled: false, style: mapStyle() })
window.cy = cy; Object.defineProperty(window, "moving", { get: () => moving })

function drawBoard() {
  paintBoard()
  const stage = P ? P.stage : "home", graphy = stage === "plan" || stage === "graph"
  $("#sheet").classList.toggle("on", !graphy); $("#cy").style.visibility = graphy ? "" : "hidden"
  drawPath()
  if (!graphy) { $("#tools").innerHTML = ""; $("#card").className = ""; cy.elements().remove(); shown = ""; return stage === "home" ? drawDrop() : drawPapers() }
  if (stage === "plan") {
    $("#card").className = ""
    const s = plan || P.schema, real = board === "sample" && P.sample && (!plan || JSON.stringify(plan.labels) + JSON.stringify(plan.relationships) === JSON.stringify(P.schema.labels) + JSON.stringify(P.schema.relationships))
    $("#tools").innerHTML = '<button type="button" class="tool" data-board="plan" aria-pressed="' + !real + '">The plan</button><button type="button" class="tool" data-board="sample" aria-pressed="' + !!real + '">' + (P.sample ? "A sample of your data" : "Try it on your data") + "</button>"
    if (real) { const n = P.sample.nodes; drawGraph(n.map((x) => ({ id: x.id, name: x.name, label: x.label, size: 30 })), P.sample.edges, "sample" + P.design); return drawCard() }
    return drawGraph(s.labels.map((l) => ({ id: "L:" + l.name, name: l.name, label: l.name, size: 58 })), s.relationships.map((r) => ({ id: r.from + "|" + r.type + "|" + r.to, from: "L:" + r.from, to: "L:" + r.to, type: r.type })), "plan")
  }
  if (P.overview && !P.nodes.length) {
    drawTools(); $("#card").className = ""
    return drawGraph(Object.entries(P.kinds).map(([l, n]) => ({ id: "K:" + l, name: n.toLocaleString("en") + " " + l, label: l, size: 40 + Math.min(70, Math.log10(n + 1) * 18) })), P.links.map((r) => ({ id: r.from + "|" + r.type + "|" + r.to, from: "K:" + r.from, to: "K:" + r.to, type: r.type + " " + r.count.toLocaleString("en") })), "kinds")
  }
  if (place) return drawPlace()
  const deg = {}; for (const e of P.edges) { deg[e.from] = (deg[e.from] || 0) + 1; deg[e.to] = (deg[e.to] || 0) + 1 }
  drawTools()
  const c = P.proposal, nodes = P.nodes.map((n) => ({ id: n.id, name: n.name, label: n.label, size: 26 + Math.min(34, Math.sqrt(deg[n.id] || 0) * 9) })), edges = [...P.edges]
  if (c) { for (const n of c.new_nodes || []) if (!nodes.some((x) => x.id === n.id)) nodes.push({ ...n, size: 32 }); const on = new Set(nodes.map((n) => n.id)), had = new Set(edges.map((e) => e.id)); for (const e of c.new_edges || []) if (on.has(e.from) && on.has(e.to) && !had.has(e.id)) edges.push(e) }
  drawGraph(nodes, edges, "graph")
  drawCard()
}
// A place on a big map: a kind with all its things around it, or one thing with a branch for each way it connects.
// The hub, the branch labels and the lines that hold them are only drawn. They are not facts in the graph.
// Things can be sorted by any detail that puts most of them in a handful of groups
// A thing can also be sorted by what it connects to, such as the organization that gave a course
const valueOf = (n, by) => n.props[by] ?? place?.ties?.[by]?.[n.id]
const waysToSort = (nodes) => {
  const seen = {}; for (const n of nodes) for (const [k, v] of Object.entries(n.props)) (seen[k] ||= new Map()).set(v, (seen[k].get(v) || 0) + 1)
  const first = ["kind", "area", "type", "level"], rank = (k) => first.includes(k) ? first.indexOf(k) : 9
  return Object.entries(seen).filter(([k, m]) => { if (/date|started|completed|link|commit|basis/.test(k)) return false; const all = [...m.values()].reduce((a, b) => a + b, 0); return m.size > 1 && m.size <= 15 && all >= nodes.length * .6 && all > m.size }).map(([k]) => k).sort((a, b) => rank(a) - rank(b)).concat(Object.keys(place?.ties || {}))
}
function sorting(nodes, label) { const ways = nodes.length > 3 ? waysToSort(nodes) : [], want = skin.by?.[label]; return { ways, by: want === "" ? "" : ways.includes(want) ? want : ways[0] || "" } }
const ONES = "One each from others", LEVELS = ["Advanced", "Intermediate", "Beginner"]
function sortInto(nodes, by) {
  const m = new Map(); for (const n of nodes) { const v = valueOf(n, by) || "Not recorded"; m.has(v) ? m.get(v).push(n.id) : m.set(v, [n.id]) }
  if (place?.ties?.[by]) { const ones = [...m].filter(([, ids]) => ids.length === 1); if (ones.length > 2) { ones.forEach(([k]) => m.delete(k)); m.set(ONES, ones.flatMap(([, ids]) => ids)) } }
  return [...m].sort((a, b) => LEVELS.includes(a[0]) && LEVELS.includes(b[0]) ? LEVELS.indexOf(a[0]) - LEVELS.indexOf(b[0]) : b[1].length - a[1].length)
}
const wrapped = (t) => { const o = [""]; for (const w of t.split(" ")) (o.at(-1) + " " + w).trim().length > 18 && o.at(-1) ? o.push(w) : o[o.length - 1] = (o.at(-1) + " " + w).trim(); return o.join("\n") }
function drawPlace() {
  drawTools(); drawCard()
  const size = (n) => 22 + Math.min(30, Math.sqrt(n.links) * 4), dot = (n) => ({ id: n.id, name: n.name, label: n.label, links: n.links, size: size(n), level: n.props?.level })
  const mid = place.id || "G:hub", label = place.kind || (place.group ? place.groups[0]?.label : ""), way = place.groups?.[0]?.way
  let own = place.kind ? P.nodes.filter((n) => n.label === place.kind) : place.group ? P.nodes.filter((n) => place.groups[0]?.ids.includes(n.id)) : []
  const parts = place.parts || [], free = sorting(own, label); let ways = free.ways
  for (const x of parts) { const ids = new Set(sortInto(own, x.by).find(([v]) => v === x.value)?.[1]); own = own.filter((n) => ids.has(n.id)); ways = ways.filter((w) => w !== x.by) }
  // A group that is still big is sorted once more, by the next detail
  const by = !parts.length ? free.by : own.length > 60 ? ways[0] || "" : ""
  Object.assign(place, { label, ways: parts.length ? [] : ways, by, shown: own.length })
  let branches = []
  if (by) branches = sortInto(own, by).map(([v, ids]) => ({ key: "part|" + v, title: v, label, way, ids, total: ids.length, go: { kind: place.kind, id: place.id, group: place.group, part: v, parts: [...parts, { by, value: v }] } }))
  else if (place.group) branches = place.groups.map((g) => ({ ...g, title: g.type, go: null }))
  if (place.id && !place.group && !parts.length) {
    branches = place.groups.map((g) => ({ ...g, title: g.type, go: g.total > 1 ? { id: place.id, group: g.key } : null }))
    if (place.beside?.length) branches.push({ key: "beside", title: label === "Topic" || place.beside[0].via === "Project" ? "USED TOGETHER" : "MUCH IN COMMON", label: nodeBy(place.id).label, way: "both", ids: place.beside.map((x) => x.id), total: place.beside.length, guess: true, go: null })
  }
  // Too much to read at once: the biggest branches wait for a click
  const open = branches.filter((b) => b.ids.length).sort((a, b) => b.ids.length - a.ids.length), room = ($("#cy").offsetWidth - cardRoom()) * $("#cy").offsetHeight, load = () => open.reduce((a, b) => a + b.ids.length, 0)
  if (branches.length > 1 && place.kind && load() > 120) open.splice(0).forEach((b) => { b.ids = [] })
  while (branches.length > 3 && open.length && branches.length * 26000 + load() * 10000 > room) open.shift().ids = []
  const known = new Map(P.nodes.map((n) => [n.id, n])); for (const x of place.beside || []) if (!known.has(x.id)) known.set(x.id, { id: x.id, name: x.name, label: nodeBy(place.id).label, links: x.shared })
  const mine = new Set(own.map((n) => n.id)), inside = new Set(branches.length ? branches.flatMap((b) => b.ids) : mine)
  const edges = [], role = (id) => id === mid ? "hub" : undefined
  // A kind brings what its things connect to, when there is room for it
  const facts = place.kind || place.part ? P.edges.filter((e) => e.from !== e.to && (inside.has(e.from) || inside.has(e.to)) && e.from !== place.id && e.to !== place.id) : []
  const beside = place.kind && !place.part && P.nodes.length <= 45 && innerWidth > 760 ? P.nodes.filter((n) => n.label !== place.kind && facts.some((e) => e.from === n.id || e.to === n.id)) : []
  const near = new Set(beside.map((n) => n.id)), nodes = [...inside].map((i) => dot(known.get(i))).concat(beside.map(dot))
  if (place.part && facts.length && !by) nodes.unshift({ id: "G:hub", name: wrapped(place.part) + "\n" + own.length + " " + place.kind, label: place.kind, links: 1e5, size: 130, role: "branch" })
  else if (place.kind) nodes.unshift({ id: "G:hub", name: (place.part ? own.length : place.total).toLocaleString("en") + " " + (place.part ? wrapped(place.part) : place.kind), label: place.kind, links: 1e5, size: 70, role: "hub" })
  else nodes.unshift({ ...dot(nodeBy(place.id)), size: 64, links: 1e5, role: "hub" })
  const real = facts.filter((e) => (inside.has(e.from) || near.has(e.from)) && (inside.has(e.to) || near.has(e.to)))
  for (const e of real) edges.push({ id: e.id, from: e.from, to: e.to, type: e.type })
  // A thing that sits under another one here hangs from it, not from the middle
  const under = {}; for (const e of real) if (e.type === "BELONGS_TO" && inside.has(e.from) && inside.has(e.to)) (under[e.to] ||= []).push(e.from)
  const kids = new Set(Object.values(under).flat()), reached = new Set(), climb = (i) => { if (reached.has(i)) return; reached.add(i); (under[i] || []).forEach(climb) }
  const loose = (ids) => { const top = place.part ? ids.filter((i) => !kids.has(i)) : ids; top.forEach(climb); return [...top, ...ids.filter((i) => place.part && !reached.has(i))] }
  const touching = place.id ? P.edges.filter((e) => e.from === place.id || e.to === place.id) : []
  if (!branches.length) for (const i of loose([...inside])) {
    const e = place.group && touching.find((e) => (e.from === i || e.to === i) && e.type === place.groups[0].type)
    edges.push(e ? { id: e.id, from: e.from, to: e.to, type: e.type } : { id: "H:" + i, from: mid, to: i, type: "", role: "hub" })
  }
  for (const b of branches) {
    const id = "B:" + b.key, inward = b.way === "in", on = new Set(b.ids)
    nodes.push({ id, name: wrapped(b.title) + "\n" + (b.ids.length ? "" : "+ ") + (b.ids.length && b.ids.length < b.total ? b.ids.length + " of " : "") + b.total.toLocaleString("en") + " " + b.label, label: b.label, links: 1e4, size: 40, role: "branch" })
    edges.push({ id: "S:" + b.key, from: inward ? id : mid, to: inward ? mid : id, type: "", role: b.guess ? "hub" : place.kind ? "stem plain" : "stem" })
    for (const i of b.ids) {
      const e = !b.guess && touching.find((e) => (e.from === i || e.to === i) && (b.type || place.groups?.[0]?.type) === e.type && (inward ? e.to : e.from) === place.id)
      edges.push(e ? { id: e.id, from: inward ? i : id, to: inward ? id : i, type: e.type } : { id: "H:" + b.key + i, from: id, to: i, type: "", role: "hub" })
    }
  }
  place.branches = branches; place.web = real.length > 0; place.one = real.length > 9 && new Set(real.map((e) => e.type)).size === 1 ? real[0].type : ""; place.rated = nodes.filter((n) => n.level).length > nodes.length / 2; place.fitted = true
  drawPath(); drawGraph(nodes, edges, "place " + place.key + "~" + place.by)
}
// Rings around a middle point, the first things nearest to it
function rings(n, gap, first, out = null) { // out: the way it faces, with a free lane behind it for its own line
  const at = []; let r = first, k = 0; const base = gap; if (n > 60) gap = first
  while (at.length < n) { const room = Math.min(n - at.length, Math.max(3, Math.floor(2 * Math.PI * r / gap))); for (let i = 0; i < room; i++) { const a = out === null ? -Math.PI / 2 + (i + (k % 2) / 2) * 2 * Math.PI / room : out + (i - (room - 1) / 2) * 2 * Math.PI / (room + 1); at.push([Math.cos(a) * r, Math.sin(a) * r]) } k++; if (k === 2) gap = base; if (at.length < n) r += gap }
  return { at, r: n ? r : 0 }
}
// How big a branch label is on screen
const labelSize = () => textSize() * (innerWidth <= 760 ? .88 : 1)
function pillBox(b) { const rows = [...wrapped(b.title).split("\n"), "+ " + b.total + " " + b.label], T = labelSize(), w = Math.max(...rows.map((x) => x.length)) * 7.6 * T + 20; return skin.branch === "circle" ? [Math.max(84, w), Math.max(84, w)] : [w, (rows.length * 14.5 + 13) * T] }
const sizeLabels = (z) => cy.batch(() => place.branches.forEach((b) => { const [w, h] = pillBox(b); cy.getElementById("B:" + b.key).style({ width: w / Math.max(z, .3), height: h / Math.max(z, .3) }) }))
// Push branches apart until no label covers another label, the middle, or a dot of another branch
function spread() {
  const mid = cy.getElementById(place.id || "G:hub"), box = (n, more = 0) => { const p = n.position(), w = n.width() / 2 + more, h = n.height() / 2 + more; return { x1: p.x - w, x2: p.x + w, y1: p.y - h, y2: p.y + h } }
  const blocks = place.branches.map((b) => { const n = cy.getElementById("B:" + b.key); return { n, dots: cy.collection(b.ids.map((i) => cy.getElementById(i))).filter((x) => x.edgesWith(n).length) } })
  for (let t = 0; t < 60; t++) {
    const Z = Math.max(.3, view().zoom), gap = 4 / Z; let moved = false; sizeLabels(Z)
    cy.batch(() => blocks.concat({ n: mid, dots: cy.collection(), fixed: true }).forEach((a, i, all) => all.slice(i + 1).forEach((b) => {
      const A = box(a.n, gap), B = box(b.n, gap), pairs = [[A, B], ...b.dots.map((d) => [A, box(d)]), ...a.dots.map((d) => [box(d), B])]
      let best = null; for (const [p, q] of pairs) { const x = Math.min(p.x2, q.x2) - Math.max(p.x1, q.x1), y = Math.min(p.y2, q.y2) - Math.max(p.y1, q.y1); if (x > .5 && y > .5 && (!best || Math.min(x, y) > Math.min(best.x, best.y))) best = { x, y } }
      if (!best) return
      moved = true; const pa = a.n.position(), pb = b.n.position(), side = best.x < best.y, k = b.fixed ? 1 : .5, d = side ? best.x * k : best.y * k, s = side ? (pa.x < pb.x ? -1 : 1) : pa.y < pb.y ? -1 : 1, by = (e, m) => e.n.union(e.dots).shift(side ? { x: m, y: 0 } : { x: 0, y: m })
      by(a, s * d); if (!b.fixed) by(b, -s * d)
    })))
    if (!moved) break
  }
}
function placeLayout(z = 1) {
  const pill = (b) => { const [w, h] = pillBox(b); return (skin.branch === "circle" ? w / 2 : Math.hypot(w, h) / 2) / Math.max(z, .38) }
  const to = {}, sort = (ids) => [...ids].sort((a, b) => cy.getElementById(b).data("links") - cy.getElementById(a).data("links")), shape = (cy.width() - cardRoom()) / cy.height(), wide = Math.max(1, Math.min(1.4, shape))
  to[place.id || "G:hub"] = [0, 0]
  if (!place.branches.length) {
    const ids = sort(cy.nodes().not(".hub").map((n) => n.id())), s = rings(ids.length, ids.length > 60 ? 62 : 100, 125); ids.forEach((i, k) => { to[i] = s.at[k] })
  } else {
    const seen = new Set(), ring = (n, m, p) => rings(n, n > 60 ? 62 : 92, Math.max(n > 60 ? 130 : 145, p), m), parts = place.branches.map((g) => { const ids = sort(g.ids).filter((i) => !seen.has(i)); ids.forEach((i) => seen.add(i)); const p = pill(g) + 16 / Math.max(z, .38); return { g, ids, p, r: !ids.length ? Math.max(75, p * .66) : Math.max(75, p, ring(ids.length, null, p).r + 45) } })
    // Big branches and small ones take turns around the middle, far enough out that none touch
    const line = [], left = parts.sort((a, b) => b.r - a.r).slice(); while (left.length) { line.push(left.shift()); if (left.length) line.push(left.pop()) }
    let D = Math.max(100, ...line.map((p) => p.r)) + 60; const turn = (p) => 2 * Math.asin(Math.min(1, p.r / D)), all = () => line.reduce((a, p) => a + turn(p), 0)
    while (all() > 2 * Math.PI) D *= 1.04
    const spare = (2 * Math.PI - all()) / line.length; let a = -turn(line[0]) / 2 - (shape < 1.15 ? Math.PI / 2 : 0)
    for (const p of line) { const w = turn(p), m = a + w / 2, x = Math.cos(m) * D, y = Math.sin(m) * D, s = ring(p.ids.length, m, p.p); to["B:" + p.g.key] = [x, y]; p.ids.forEach((i, k) => { to[i] = [x + s.at[k][0], y + s.at[k][1] * (p.ids.length > 1 ? .85 : 1)] }); a += w + spare }
  }
  cy.nodes().forEach((n) => { const p = to[n.id()] || [0, 0]; n.position({ x: p[0] * wide, y: p[1] }) })
}
// Lines with a flat step in them, or a gentle bow
function shapeLines() {
  const few = cy.edges().not(".hub").length <= 90 && (place || shown.startsWith("kinds"))
  cy.batch(() => cy.edges().not(".hub").forEach((e) => {
    const plain = !few || skin.lines === "straight" || e.isLoop() || (shown.startsWith("kinds") && e.parallelEdges().length > 1); e.toggleClass("flow", !plain); if (plain) return
    const a = e.source().position(), b = e.target().position(), dx = b.x - a.x, dy = b.y - a.y, l = Math.hypot(dx, dy) || 1, turn = [...e.id()].reduce((x, c) => x + c.charCodeAt(0), 0) % 2
    const y = a.y + dy * (turn ? .4 : .6), at = [[a.x + dx * (turn ? .28 : .5), y], [a.x + dx * (turn ? .5 : .72), y]].map(([px, py]) => { const u = px - a.x, v = py - a.y; return { w: (u * dx + v * dy) / (l * l), d: (-u * dy + v * dx) / l } })
    const inside = (n, [x, y]) => { const c = n.position(); return Math.abs(x - c.x) < n.width() / 2 + 14 / cy.zoom() && Math.abs(y - c.y) < n.height() / 2 + 14 / cy.zoom() }, pts = [[a.x + dx * (turn ? .28 : .5), y], [a.x + dx * (turn ? .5 : .72), y]]
    if (skin.lines === "bent" && pts.some((p) => inside(e.source(), p) || inside(e.target(), p))) return e.removeClass("flow")
    e.scratch("bend", { w: at.map((p) => p.w.toFixed(4)).join(" "), d: at.map((p) => p.d.toFixed(2)).join(" ") }); e.scratch("bow", (turn ? 1 : -1) * Math.min(60, l * .13))
  }))
  cy.edges(".flow").forEach((e) => { e.updateStyle() })
}
// ---------- motion ----------
// Things you already saw glide to their new place, new ones fade in after them, then the lines draw themselves.
let moving = false, refit = false, was = null, homes = null, tick = 0
const ANIMATED = "opacity width height line-style line-dash-pattern line-dash-offset target-arrow-shape source-arrow-shape text-opacity text-background-opacity"
const ease = (t) => t < 0 ? 0 : t > 1 ? 1 : t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2
const calmer = () => still || skin.motion === "off"
function where() { // where everything is on screen now
  const o = {}; cy.nodes().not(".off").forEach((n) => { const p = n.renderedPosition(); o[n.id()] = { ...p, w: n.renderedWidth() }; if (n.id() === "G:hub") o["K:" + n.data("label")] = o[n.id()] })
  return Object.keys(o).length ? o : null
}
function settle() { // stop any motion, with everything in its place
  cancelAnimationFrame(tick); tick = 0
  if (homes) cy.batch(() => cy.nodes().forEach((n) => { if (homes[n.id()] && !n.grabbed()) n.position({ ...homes[n.id()] }) }))
  if (moving) { moving = false; cy.elements().removeStyle(ANIMATED) }
  homes = null
}
async function leave(stay) { // what is not coming along fades away first
  if (calmer() || !cy.nodes().length) return
  settle(); moving = true; const mine = leave.n = (leave.n || 0) + 1
  const out = cy.elements().filter((x) => x.isEdge() || !stay(x.id())), t0 = performance.now()
  await new Promise((done) => { const step = (t) => { const k = Math.min(1, (t - t0) / 200); if (mine !== leave.n) return done(); cy.batch(() => out.style("opacity", 1 - ease(k))); k < 1 ? requestAnimationFrame(step) : done() }; requestAnimationFrame(step) })
}
function enter(from) {
  if (calmer()) return
  if (place?.kind && from?.["K:" + place.kind]) from["G:hub"] = from["K:" + place.kind]
  const slow = skin.motion === "calm" ? 1.45 : 1, pan = cy.pan(), z = cy.zoom(), mid = cy.getElementById(place ? place.id || "G:hub" : ""), c = mid.length ? mid.position() : null
  const nodes = cy.nodes().map((n) => { const to = { ...n.position() }, f = from?.[n.id()]; return { n, to, f: f && { x: (f.x - pan.x) / z, y: (f.y - pan.y) / z, w: f.w / z }, w: n.width() } })
  const fresh = nodes.filter((x) => !x.f), kept = nodes.length - fresh.length, far = (x) => c ? Math.hypot(x.to.x - c.x, x.to.y - c.y) : x.to.x
  fresh.sort((a, b) => far(a) - far(b)).forEach((x, i) => {
    const near = x.n.hasClass("branch") || !c ? c : x.n.connectedEdges().connectedNodes(".branch,.hub").not(x.n)[0]?.position() || c
    x.at = (kept ? 260 : 60) + (x.n.hasClass("branch") || x.n.hasClass("hub") ? 0 : 160) + i / fresh.length * Math.min(750, fresh.length * 55); x.f0 = near ? { x: x.to.x + (near.x - x.to.x) * .16, y: x.to.y + (near.y - x.to.y) * .16 } : { x: x.to.x, y: x.to.y + 14 / z }
  })
  const start = Object.fromEntries(nodes.map((x) => [x.n.id(), x.at ?? 260])), many = cy.edges().length > 120
  const edges = cy.edges().map((e) => { const L = Math.hypot(e.source().position("x") - e.target().position("x"), e.source().position("y") - e.target().position("y")) * 1.6 + 10; return { e, L, draw: !many && !e.hasClass("hub") && !e.hasClass("gone") && !e.hasClass("fresh"), at: Math.max(start[e.data("source")], start[e.data("target")]) + 240, full: +e.style("opacity") } })
  const end = Math.max(700, ...nodes.map((x) => (x.at || 0) + 480), ...edges.map((x) => x.at + 520)) * slow
  nodes.forEach((x) => { x.full = +x.n.style("opacity"); x.wide = !x.n.hasClass("branch") })
  moving = true; const t0 = performance.now()
  const step = (now) => {
    const t = (now - t0) / slow
    cy.batch(() => {
      for (const x of nodes) {
        if (x.n.grabbed()) continue
        const k = ease(x.f ? t / 720 : (t - x.at) / 480), f = x.f || x.f0
        x.n.position({ x: f.x + (x.to.x - f.x) * k, y: f.y + (x.to.y - f.y) * k })
        if (x.f) { if (x.wide) { const w = x.f.w + (x.w - x.f.w) * k; x.n.style({ width: w, height: w }) } } else x.n.style("opacity", k * x.full)
      }
      for (const x of edges) {
        const k = ease((t - x.at) / 520)
        if (!x.draw) x.e.style("opacity", k * x.full)
        else x.e.style({ opacity: k > 0 ? x.full : 0, "line-style": "dashed", "line-dash-pattern": [x.L, x.L], "line-dash-offset": x.L * (1 - k), "target-arrow-shape": k > .97 && !x.e.hasClass("plain") ? "triangle" : "none", "source-arrow-shape": "none", "text-opacity": k, "text-background-opacity": k })
      }
    })
    if (now - t0 < end) tick = requestAnimationFrame(step)
    else { moving = false; cy.batch(() => { nodes.forEach((x) => { if (!x.n.grabbed()) x.n.position(x.to) }); cy.elements().removeStyle(ANIMATED) }); if (refit) fit(); else tidyLabels(); refit = false; float() }
  }
  step(t0)
}
// Afterwards everything drifts a little, like something resting on water. Neighbours move together, so names never touch.
function float() {
  if (moving || calmer() || skin.motion !== "lively" || !(place || shown.startsWith("kinds")) || cy.nodes().length > 90) return
  cancelAnimationFrame(tick); homes = {}; cy.nodes().forEach((n) => { homes[n.id()] = { ...n.position() } })
  const t0 = performance.now(); let last = 0
  const step = (now) => {
    tick = requestAnimationFrame(step); if (now - last < 32) return; last = now
    const t = now - t0, a = 3.5 * Math.min(1, t / 1500) / cy.zoom()
    cy.batch(() => cy.nodes().forEach((n) => { const h = homes[n.id()]; if (h && !n.grabbed()) n.position({ x: h.x + a * Math.sin(t * .0008 + h.y * .004), y: h.y + a * Math.sin(t * .00065 + h.x * .004 + 1) - a * Math.sin(1) }) }))
  }
  tick = requestAnimationFrame(step)
}
function drawGraph(nodes, edges, mode) {
  const whole = mode === "plan" || mode === "kinds", first = shown !== mode + (P?.id || "")
  if (first) { was = where(); settle(); homes = null; cy.elements().remove() }
  shown = mode + (P?.id || "")
  const want = new Set([...nodes, ...edges].map((x) => x.id)); let added = 0
  cy.batch(() => {
    cy.elements().forEach((x) => { if (!want.has(x.id())) x.remove() })
    for (const n of nodes) {
      const d = { id: n.id, name: n.name, size: n.size, color: shade(n.label, n.level), level: n.level, label: n.label, links: n.links || 0, tip: n.links && !n.role ? n.name + "\n" + n.label.toUpperCase() + (n.level ? " · " + n.level.toUpperCase() : "") + " · " + count(n.links, "connection") : undefined }, old = cy.getElementById(n.id)
      if (old.length) old.data(d)
      else { const saved = mode === "graph" && P.positions[n.id]; const x = cy.add({ data: d, classes: n.role || "", position: saved ? { x: saved[0], y: saved[1] } : undefined }); if (!saved) { added++; x.scratch("new", true) } }
    }
    for (const e of edges) if (!cy.getElementById(e.id).length) { cy.add({ data: { id: e.id, source: e.from, target: e.to, type: e.type }, classes: e.role || "" }); if (whole) added++ }
  })
  const move = added && (place || mode === "kinds")
  if (move && !first) { was = where(); settle() }
  if (added) layout(first ? whole || added === nodes.length : mode === "plan")
  else if (first) fit()
  shapeLines(); marks()
  if (move) enter(was)
  else if (DEMO && first) enter(null)
}
// On a small map the closed branches stand in rows above and below the middle
function inRows() {
  const all = place.branches, W = cy.width() - cardRoom(), sizes = all.map(pillBox); if (all.some((b) => b.ids.length) || all.length < 6 || sizes.reduce((a, [w, h]) => a + (w + 10) * (h + 8), 0) < .26 * W * cy.height()) return false
  const widest = Math.max(...sizes.map((x) => x[0])) + 10, cols = Math.max(1, Math.min(4, Math.floor((W - 20) / widest))), mw = Math.min(widest + 60, (W - 24) / cols), rows = Array.from({ length: Math.ceil(all.length / cols) }, (_, r) => all.slice(r * cols, r * cols + cols)), top = Math.ceil(rows.length / 2), tall = (row) => Math.max(...row.map((b) => pillBox(b)[1])) + (innerWidth <= 760 ? 6 : 10)
  const hub = cy.getElementById(place.id || "G:hub"), R = innerWidth <= 760 ? 34 : 50
  sizeLabels(1); hub.position({ x: 0, y: 0 })
  const put = (row, y) => row.forEach((b, i) => cy.getElementById("B:" + b.key).position({ x: (i - (row.length - 1) / 2) * mw, y }))
  let y = -R; for (const row of rows.slice(0, top).reverse()) { const h = tall(row); put(row, y - h / 2); y -= h }
  y = R + 26; for (const row of rows.slice(top)) { const h = tall(row); put(row, y + h / 2); y += h }
  return true
}
function layout(whole) {
  cy.resize()
  if (place && !place.web) { cy.nodes().forEach((n) => { n.removeScratch("new") }); if (place.branches.length && inRows()) return fit(); let z = 1; for (let i = 0; i < 30; i++) { sizeLabels(z); placeLayout(z); const now = view().zoom; if (!place.branches.length || Math.abs(now - z) < .01) break; z = (z + now) / 2 } if (place.branches.length) spread(); return fit() }
  if (place) { whole = true; place.branches.forEach((b) => { const [w, h] = pillBox(b); cy.getElementById("B:" + b.key).style({ width: w * 1.7, height: h * 1.7 }) }) }
  const fixed = whole ? [] : cy.nodes().filter((n) => !n.scratch("new")).map((n) => ({ nodeId: n.id(), position: { ...n.position() } }))
  cy.layout({ name: "fcose", quality: "proof", randomize: whole || fixed.length === 0, animate: false, nodeSeparation: 100, idealEdgeLength: shown.startsWith("plan") || shown.startsWith("kinds") || (cy.nodes().length < 60 && cy.edges().length > cy.nodes().length * 2) ? 190 : 95, nodeRepulsion: 9000, gravity: .45, nodeDimensionsIncludeLabels: true, tilingPaddingVertical: 40, tilingPaddingHorizontal: 70, fixedNodeConstraint: fixed.length ? fixed : undefined, fit: false }).run()
  cy.nodes().forEach((n) => { n.removeScratch("new") })
  fit(); savePositions()
}
// How much of the map the open details card takes, if enough is left beside it
function cardRoom() { const w = innerWidth <= 760 ? 0 : editing ? $("#look").offsetWidth + 16 : $("#card").classList.contains("on") ? $("#card").offsetWidth + 16 : 0; return cy.width() - w > 340 ? w : 0 }
function view() { const shutAll = !!place?.branches?.length && place.branches.every((b) => !b.ids.length), els = cy.elements().not(".off"), b = els.boundingBox({ includeLabels: !place }), W = cy.width() - cardRoom(), H = cy.height() - (place ? 56 : 0), zoom = Math.max(cy.minZoom(), Math.min(1.25, (W - (shutAll ? 20 : place ? Math.min(150, W * .2) : 110)) / b.w, (H - (shutAll ? 12 : place ? 56 : 80)) / b.h)); return { zoom, pan: { x: W / 2 - (b.x1 + b.x2) / 2 * zoom, y: H / 2 - (b.y1 + b.y2) / 2 * zoom } } }
function fit() { cy.resize(); if (moving) { refit = true; return } if (place?.branches?.length && !place.web) { let z = cy.zoom(); for (let i = 0; i < 12; i++) { sizeLabels(z); const now = view().zoom; if (Math.abs(now - z) < .01) break; z = (z + now) / 2 } } if (cy.elements().not(".off").length) cy.viewport(view()); tidyLabels() }
// Glide to these dots, keeping clear of the details card
function look(ids) {
  const els = cy.collection(ids.map((i) => cy.getElementById(i)).filter((x) => x.length)); if (!els.length) return
  const b = els.union(els.length === 1 ? els.neighborhood() : els).boundingBox({ includeLabels: false }), W = cy.width() - cardRoom(),
    H = cy.height(), zoom = Math.max(cy.minZoom(), Math.min(1.15, (W - 180) / Math.max(1, b.w), (H - 130) / Math.max(1, b.h)))
  const to = { zoom, pan: { x: W / 2 - (b.x1 + b.x2) / 2 * zoom, y: H / 2 - (b.y1 + b.y2) / 2 * zoom } }
  if (still) cy.viewport(to); else cy.stop().animate(to, { duration: 550, easing: "ease-in-out" })
}
function savePositions() { if (DEMO || P?.stage !== "graph" || job || P.overview) return; const o = {}; cy.nodes().forEach((n) => { const p = n.position(); o[n.id()] = [Math.round(p.x), Math.round(p.y)] }); P.positions = o; fetch("/api" + at("/positions"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(o) }).catch(() => {}) }

// What stands out: the selection, the last answer's trail, or a suggested change
function marks() {
  cy.batch(() => {
    if (!moving) cy.elements().removeClass("quiet")
    cy.elements().removeClass("lit faded named touched gone fresh off")
    cy.edges().toggleClass("dense", cy.edges().length > 250)
    if (P.stage === "plan" || shown.startsWith("kinds")) { if (cy.edges().length <= 30) cy.edges().addClass("named"); if (P.stage === "plan" && selected.length) { const n = cy.getElementById(selected[0]); n.addClass("lit"); n.connectedEdges().addClass("lit named") } }
    else {
      cy.nodes().forEach((n) => { if (hidden.has(n.data("label"))) n.addClass("off") })
      let focus = cy.collection()
      if (place && selected.length === 1 && selected[0] === place.id) cy.getElementById(place.id).addClass("lit")
      else if (selected.length) { const s = cy.collection(selected.map((i) => cy.getElementById(i)).filter((x) => x.length)); s.forEach((x) => { focus = focus.union(x) }); focus.addClass("lit"); const e = focus.connectedEdges(); e.addClass("lit named"); focus = focus.union(focus.closedNeighborhood()) }
      else if (selEdge) { const e = cy.getElementById(selEdge); e.addClass("lit named"); focus = e.union(e.connectedNodes()) }
      else if (trail.length && tab === "ask") { trail.forEach((i) => { focus = focus.union(cy.getElementById(i)) }); focus.addClass("lit"); const e = focus.edgesWith(focus); e.addClass("lit named"); focus = focus.union(e) }
      else if (just.length) just.forEach((i) => cy.getElementById(i).addClass("touched"))
      else if (place?.kind) { const e = cy.edges().not(".hub"); if (e.length <= 150 && !place.one) e.addClass("named") }
      else if (!place && cy.edges().length <= 12) cy.edges().addClass("named")
      if (focus.length) cy.elements().not(focus).addClass("faded")
      if (P.proposal) { P.proposal.touched.forEach((i) => cy.getElementById(i).addClass("touched")); [...P.proposal.gone, ...P.proposal.gone_edges].forEach((i) => cy.getElementById(i).removeClass("faded").addClass("gone")); [...(P.proposal.new_nodes || []), ...(P.proposal.new_edges || [])].forEach((x) => cy.getElementById(x.id).removeClass("faded").addClass(x.type ? "fresh named" : "fresh")) }
    }
  })
  tidyLabels()
}
// Give each name a side of its dot where it touches nothing else, measured on the real drawing.
// A name with no free side is hidden until you zoom in or point at it.
function tidyLabels() {
  if (moving) return
  const Z = cy.zoom(), px = (v) => v / Z, gap = px(5), T = textSize(), round = skin.branch === "circle"; $("#percent").textContent = Math.round(Z * 100) + "%"
  const SIDES = [["bottom", "center", 0, gap], ["top", "center", 0, -gap], ["center", "right", gap, 0], ["center", "left", -gap, 0], ["bottom", "right", 0, 0], ["bottom", "left", 0, 0], ["top", "right", 0, 0], ["top", "left", 0, 0]]
  const branches = cy.nodes(".branch"), nodes = cy.nodes().not(".off,.branch").removeClass("quiet"), named = cy.edges(".named").not(".faded").removeClass("quiet"), big = nodes.length > 120
  // Names keep the same size on screen at every zoom level.
  cy.batch(() => {
    nodes.style({ "font-size": px(14 * T), "text-max-width": px(130 * T) + "px", "text-outline-width": px(2.5) })
    branches.removeClass("quiet").forEach((n) => { const T = labelSize(), rows = n.data("name").split("\n"), long = Math.max(...rows.map((x) => x.length)); n.style({ "font-size": px((round ? 12 : 13) * T), "text-max-width": px(260 * T) + "px", width: px(round ? Math.max(84, long * 7.2 * T + 18) : long * 7.6 * T + 20), height: px(round ? Math.max(84, long * 7.2 * T + 18) : (rows.length * 14.5 + 13) * T) }) })
    named.style({ "font-size": px(11.5), "text-background-padding": px(4) + "px" })
  })
  shapeLines()
  const hit = (a, b, m = 1) => a.x1 < b.x2 + m && b.x1 < a.x2 + m && a.y1 < b.y2 + m && b.y1 < a.y2 + m
  const only = { includeNodes: false, includeEdges: false, includeLabels: true, includeOverlays: false }, put = []
  for (const over of [editing ? "#look" : "#card.on", "#zoom"]) if ($(over)?.offsetWidth) { const m = $("#cy").getBoundingClientRect(), k = $(over).getBoundingClientRect(); put.push({ x1: k.left - m.left - 4, x2: k.right - m.left, y1: k.top - m.top - 4, y2: k.bottom - m.top }) }
  const dots = nodes.map((n) => { const c = n.renderedPosition(), r = n.renderedOuterWidth() / 2; return { id: n.id(), x1: c.x - r, x2: c.x + r, y1: c.y - r, y2: c.y + r } })
  branches.forEach((n) => { const c = n.renderedPosition(), w = n.renderedOuterWidth() / 2, h = n.renderedOuterHeight() / 2; put.push({ x1: c.x - w, x2: c.x + w, y1: c.y - h, y2: c.y + h }) })
  const rank = (n) => (n.hasClass("lit") ? 1e6 : 0) + (place?.kind && n.data("label") === place.kind ? 1e4 : 0) + (n.hasClass("touched") ? 1e5 : 0) - (n.hasClass("faded") ? 1e5 : 0) + (n.data("links") || n.degree())
  const W = cy.width(), H = cy.height()
  nodes.filter((n) => { const c = n.renderedPosition(); return c.x > -200 && c.y > -100 && c.x < W + 200 && c.y < H + 100 }).sort((a, b) => rank(b) - rank(a)).forEach((n, i) => {
    const c = n.renderedPosition()
    if (big && i > 200 && !n.hasClass("lit")) return n.addClass("quiet")
    const inside = c.x > 0 && c.y > 0 && c.x < W && c.y < H
    for (const [v, h, x, y] of SIDES) {
      n.style({ "text-valign": v, "text-halign": h, "text-margin-x": x, "text-margin-y": y })
      const b = n.renderedBoundingBox(only)
      if (inside && (b.x1 < 4 || b.x2 > W - 4 || b.y1 < 4 || b.y2 > H - 4)) continue
      if (!put.some((p) => hit(p, b)) && !dots.some((d) => d.id !== n.id() && hit(d, b, 0))) return put.push(b)
    }
    n.addClass("quiet")
  })
  named.forEach((e) => {
    const m = e.renderedMidpoint(), w = e.data("type").length * 7 + 12, b = { x1: m.x - w / 2, x2: m.x + w / 2, y1: m.y - 11, y2: m.y + 11 }
    if (put.some((p) => hit(p, b)) || dots.some((d) => hit(d, b))) e.addClass("quiet"); else put.push(b)
  })
}
let vt = 0
// While a small map zooms, names stay the same size on screen instead of growing and snapping back
let lastZoom = 0
function steadyNames() {
  const Z = cy.zoom(), T = textSize(); if (Z === lastZoom || moving || place || cy.nodes().length > 90) return
  lastZoom = Z
  cy.batch(() => { cy.nodes().style({ "font-size": 14 * T / Z, "text-max-width": 130 * T / Z + "px", "text-outline-width": 2.5 / Z }); cy.edges(".named").style({ "font-size": 11.5 / Z, "text-background-padding": 4 / Z + "px" }) })
}
cy.on("viewport", () => { steadyNames(); clearTimeout(vt); vt = setTimeout(tidyLabels, 90) })
cy.on("dragfree", "node", (e) => { if (homes) homes[e.target.id()] = { ...e.target.position() }; shapeLines(); tidyLabels(); savePositions() })
new ResizeObserver(() => { clearTimeout(vt); vt = setTimeout(() => { if (cy.elements().length) fit() }, 120) }).observe($("#cy"))
const choose = (ids, edge = null) => { selected = ids; selEdge = edge; if (P.stage !== "graph") { selected = P.sample ? ids : []; marks(); return drawCard() } marks(); drawCard(); if (DEMO) clearOfCard(); if (tab === "improve" && !job && !DEMO) { const y = $("#body").scrollTop; $("#body").innerHTML = improve()[0]; $("#body").scrollTop = y } }
cy.on("tap", (e) => {
  if (!P || (P.stage !== "graph" && !shown.startsWith("sample"))) return
  if (e.target === cy) { trail = []; just = []; return choose([]) }
  const id = e.target.id()
  if (id.startsWith("K:")) return visit({ kind: id.slice(2) })
  if (id === "G:hub" || id.startsWith("H:")) return fit()
  if (id.startsWith("B:") || id.startsWith("S:")) { const g = place.branches.find((x) => x.key === id.slice(2)); return g.go ? visit(g.go) : null }
  if (P.stage === "plan") { if (e.target.isEdge()) return; selected = [id]; marks(); return drawCard() }
  if (shown.startsWith("kinds")) return
  if (e.target.isEdge()) return choose([], id)
  const more = !DEMO && (e.originalEvent?.shiftKey || e.originalEvent?.ctrlKey || choose.two)
  choose.two = false
  if (more && selected.length && !selected.includes(id)) return choose([selected.at(-1), id])
  if (P.overview && !P.proposal && place?.key !== ["", id, ""].join("~")) return visit({ id })
  choose([id])
})
cy.on("mouseover", "node", (e) => e.target.addClass("peek")).on("mouseout", "node", (e) => e.target.removeClass("peek"))
cy.on("mouseover", "node,edge", () => { $("#cy").style.cursor = P?.stage === "graph" ? "pointer" : "" }).on("mouseout", "node,edge", () => { $("#cy").style.cursor = "" })

function zoomBy(k) { settle(); cy.animate({ zoom: { level: cy.zoom() * k, renderedPosition: { x: (cy.width() - cardRoom()) / 2, y: cy.height() / 2 } } }, { duration: still ? 0 : 260, easing: "ease-in-out", complete: () => { tidyLabels(); float() } }) }
function drawLook() {
  $(".board").classList.toggle("editing", editing); if (!editing) { $("#look").innerHTML = ""; return }
  const row = (title, key, opts) => '<div class="opt"><span id="o-' + key + '">' + title + '</span><div class="seg" role="group" aria-labelledby="o-' + key + '">' + opts.map(([v, t]) => '<button type="button" data-set="' + key + ":" + v + '" aria-pressed="' + (skin[key] === v) + '">' + t + "</button>").join("") + "</div></div>"
  const y = $("#look").scrollTop
  $("#look").innerHTML = '<button type="button" class="icon close" data-do="look">Close</button><h2>Customize the map</h2>' +
    row("Style", "style", [["paper", "Paper"], ["soft", "Soft"], ["night", "Night"]]) +
    '<div class="opt"><label for="look-bg">Background</label><input type="color" id="look-bg" data-paint="bg" value="' + skin.bg + '"></div>' +
    row("Dots", "shapes", [["kind", "A shape per type"], ["round", "Round"]]) + row("Fill", "fill", [["color", "Colour"], ["ring", "Outline"]]) +
    row("Lines", "lines", [["bent", "Bent"], ["curved", "Curved"], ["straight", "Straight"]]) + row("Branches", "branch", [["label", "Labels"], ["circle", "Circles"]]) +
    row("Motion", "motion", [["lively", "Lively"], ["calm", "Calm"], ["off", "Off"]]) + row("Names", "names", [["small", "Small"], ["medium", "Medium"], ["large", "Large"]]) +
    "<h3>Each type</h3>" + labels().map((l) => '<div class="each">' + icon(l) + "<span>" + esc(l) + '</span><select data-shape="' + esc(l) + '" aria-label="Shape of ' + esc(l) + '">' + Object.entries(SHAPES).map(([v, t]) => '<option value="' + v + '"' + (shapeOf(l) === v ? " selected" : "") + ">" + t + "</option>").join("") + '</select><input type="color" data-paint="' + esc(l) + '" data-type="1" aria-label="Colour of ' + esc(l) + '" value="' + color(l) + '"></div>').join("") +
    '<div class="row"><button type="button" class="btn" data-do="lookreset">Reset the look</button></div>'
  $("#look").scrollTop = y
}
// The way here, and how much of it is drawn
function drawPath() {
  if (!P || P.stage !== "graph" || !P.overview || !P.nodes.length) { $("#path").innerHTML = ""; return }
  let say = P.nodes.length + " things on the map. Click one to open it."
  if (place?.branches) {
    const shut = place.branches.some((b) => !b.ids.length), dashes = place.kind ? " Dashed lines only show the group." : place.beside?.length ? " Dashed lines are worked out from what they share. They are not saved facts." : ""
    if (place.kind || place.group) say = (place.part && !place.by ? place.shown + " in this group." : place.by ? "All " + place.shown + (!place.part && place.shown < (place.total || 0) ? " of " + place.total : "") + ", in " + place.branches.length + " groups." : (place.total > place.shown ? place.shown + " of " + place.total + ", the most connected first." : "All " + place.shown + " are on the map.")) + (shut ? " Click a group with a + to open it." : " Click a dot to go there.") + dashes + (!place.by && place.shown > 60 ? " Zoom in or point at a dot to read more names." : "")
    else say = place.branches.length ? "Each label is a branch." + (shut ? " Click one with a + to open it." : " Click a dot to go there.") + dashes : "It has no connections yet."
    if (place.kind && place.one) say += " Arrows mean " + esc(place.one) + "."
    if (place.rated) say += " The stronger the colour, the higher the level."
  }
  const pick = place?.ways?.length ? '<div class="sort"><label for="sortby">Group by</label><select id="sortby">' + [...place.ways.map((w) => [w, w[0].toUpperCase() + w.slice(1)]), ["", "Nothing"]].map(([v, t]) => '<option value="' + esc(v) + '"' + (v === place.by ? " selected" : "") + ">" + esc(t) + "</option>").join("") + "</select></div>" : ""
  const last = walk.slice(-4)
  $("#path").innerHTML = '<button type="button" data-do="overview">Overview</button>' + (walk.length > 4 ? "<i>›</i><i>…</i>" : "") + last.map((x) => "<i>›</i>" + (x === place ? '<b aria-current="page">' + esc(x.name) + "</b>" : '<button type="button" data-walk="' + walk.indexOf(x) + '">' + esc(x.name) + "</button>")).join("") + pick + "<p>" + say + "</p>"
}
function drawTools() {
  if ($("#find") && document.activeElement === $("#find")) return
  $("#tools").innerHTML = (P.stage === "graph" && skin.wide ? '<button type="button" class="tool" data-do="panel" aria-expanded="false">Show panel</button>' : "") + '<div class="find"><input type="search" id="find" placeholder="Find" aria-label="Find a thing"><ul id="hits" hidden></ul></div>' +
    (P.overview && !P.nodes.length ? '<p class="hint">Click a kind to open it</p>' : labels().filter((l) => P.kinds[l]).map((l) => '<button type="button" class="chip" ' + (P.overview ? 'data-kind="' + esc(l) + '" aria-current="' + (place?.kind === l || (!!place?.id && P.kinds[l] === 1 && nodeBy(place.id)?.label === l)) + '"' : 'data-chip="' + esc(l) + '" aria-pressed="' + !hidden.has(l) + '"') + '>' + icon(l) + esc(l) + " " + P.kinds[l].toLocaleString("en") + "</button>").join("") + "") +
    '<button type="button" class="tool" data-do="look" aria-pressed="' + editing + '">Customize</button>' + (P.overview && !P.nodes.length ? "" : '<button type="button" class="tool" data-do="tidy">Rearrange</button>')
}
function hits() {
  clearTimeout(hits.t)
  const ul = $("#hits"), q = $("#find").value.trim(); ul.hidden = !q; if (!q) return
  hits.t = setTimeout(async () => {
    const f = await api("GET", at("/find?q=" + encodeURIComponent(q))); if ($("#find")?.value.trim() !== q) return
    $("#hits").innerHTML = f.length ? f.map((n) => '<li><button type="button" data-show="' + esc(n.id) + '">' + esc(n.name) + ' <span class="small">' + esc(n.label + (n.code ? " " + n.code : "")) + "</span></button></li>").join("") : '<li style="padding:9px 11px">Nothing found</li>'
  }, 120)
}
const proofs = (list) => list.slice(0, 5).map((e) => e.by && e.source ? "<div><q>" + esc(e.quote) + '</q><p class="small">' + esc(e.source) + (DEMO ? ". Added while checking the map.</p></div>" : ". You confirmed who this is about.</p></div>") : e.by ? "<p>" + (e.quote ? "You said: “" + esc(e.quote) + "”" : "You added this.") + "</p>" : e.row ? "<p>" + esc(e.source) + ", row " + e.row + "</p>" : "<div><q>" + esc(e.quote) + '</q><p class="small">' + esc(e.source) + (e.found ? "" : '. <span class="bad">These exact words are not in the source. Check it.</span>') + "</p></div>").join("") + (list.length > 5 ? '<p class="small">and ' + (list.length - 5) + " more</p>" : "")
const X = '<button type="button" class="icon close" data-do="close">Close</button>'
// What a thing holds, laid out to be read: short facts first, then each longer text under its own heading
const TITLES = { "table status": "Status", "other status": "More on status", "code summary": "What the code does", "readme claims": "What its README says", "live link": "Live", started: "Started", description: "About", details: "What it was", "work habits": "How you work" }
const title = (k) => TITLES[k] || (k[0].toUpperCase() + k.slice(1)).replaceAll("_", " ")
const linked = (t) => esc(t).replace(/https?:\/\/[^\s;,)]+/g, (u) => '<a href="' + u + '" target="_blank" rel="noopener noreferrer">' + u.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, "") + "</a>")
function contents(n) {
  const p = { ...n.props }, facts = [], long = []; let level = ""
  delete p.kind; if (!n.props.kind) delete p.type; if (p.area) delete p.category
  if (p.title && n.name.toLowerCase().includes(p.title.toLowerCase())) delete p.title
  if (p.level) { const k = 3 - LEVELS.indexOf(p.level), on = LEVELS.includes(p.level) ? k : 0; level = '<div class="level"><b>' + esc(p.level) + '</b><span aria-hidden="true">' + [1, 2, 3].map((i) => "<i" + (i <= on ? ' class="on"' : "") + "></i>").join("") + "</span>" + (p["level basis"] ? '<p class="small">' + esc(p["level basis"]) + "</p>" : "") + "</div>"; delete p.level; delete p["level basis"] }
  for (const [a, b] of [["start date", "end date"], ["started", "completed"]]) if (p[a] && p[b]) { facts.push(["When", p[a] + " to " + (/present/i.test(p[b]) ? "now" : p[b])]); delete p[a]; delete p[b] }
  for (const [k, v] of Object.entries(p)) (String(v).length > 70 ? long : facts).push([title(k), String(v)])
  const text = (v) => {
    let parts = v.split(/;\s+|\s+·\s+/); if (parts.length < 3) parts = v.split(/(?<=[a-z0-9)%][.!?])\s+(?=[A-Z#])/)
    if (parts.length < 2 || (parts.length === 2 && v.length < 200)) return "<p>" + linked(v) + "</p>"
    const li = (l) => "<ul>" + l.map((x) => "<li>" + linked(x) + "</li>").join("") + "</ul>"
    return parts.length > 6 ? li(parts.slice(0, 5)) + '<details class="rest"><summary>Show ' + (parts.length - 5) + " more</summary>" + li(parts.slice(5)) + "</details>" : li(parts)
  }
  return level + (facts.length ? "<dl>" + facts.map(([k, v]) => "<dt>" + esc(k) + "</dt><dd>" + linked(v).split(" · ").join("<br>").replaceAll("@", "@<wbr>") + "</dd>").join("") + "</dl>" : "") + long.map(([k, v]) => "<h3>" + esc(k) + "</h3>" + text(v)).join("") + (level || facts.length || long.length ? "" : '<p class="small" style="margin-top:8px">Nothing more is recorded about it.</p>')
}
$("#card").addEventListener("toggle", () => cy.emit("viewport"), true) // names make room when it grows
function clearOfCard() { // keep what was picked beside the card, or above it on a phone
  const x = cy.getElementById(selEdge || selected[0] || ""), c = $("#card"), phone = innerWidth <= 760; if (!x.length || !c.classList.contains("on") || (!phone && x.isNode())) return
  const ends = (x.isEdge() ? x.connectedNodes() : x).map((n) => n.renderedPosition()), mid = (k) => ends.reduce((a, p) => a + p[k], 0) / ends.length, over = Math.max(...ends.map((p) => p.x)) + 90 - (cy.width() - cardRoom())
  if (!phone && over <= 0) return
  const by = phone ? { x: cy.width() / 2 - mid("x"), y: (Math.min(c.getBoundingClientRect().top, $("#cy").getBoundingClientRect().bottom) - $("#cy").getBoundingClientRect().top) / 2 - mid("y") } : { x: -over, y: 0 }
  settle(); still ? cy.panBy(by) : cy.stop().animate({ panBy: by }, { duration: 450, easing: "ease-in-out" })
}
function drawCard() {
  const c = $("#card"); let h = ""
  const fact = (e) => esc(nodeBy(e.from).name) + " <b>" + esc(e.type) + "</b> " + esc(nodeBy(e.to).name)
  if (P.stage === "plan") {
    const n = selected.length && P.sample ? nodeBy(selected[0]) : null
    if (n) { const src = Object.fromEntries(P.sources.map((x) => [x.id, x.name])); h = X + "<h2>" + esc(n.name) + '</h2><p class="small">' + esc(n.label) + "</p><dl>" + Object.entries(n.props).map(([k, v]) => "<dt>" + esc(k) + "</dt><dd>" + esc(v) + "</dd>").join("") + "</dl><h3>Where it comes from</h3>" + proofs(n.evidence.map((e) => ({ ...e, source: src[e.source] }))) }
  } else if (selEdge) {
    const e = P.edges.find((x) => x.id === selEdge)
    h = X + "<h2>" + esc(e.type) + '</h2><p style="margin-top:6px">' + fact(e) + "</p><h3>Where it comes from</h3>" + proofs(e.evidence) + (DEMO ? "" : '<div class="row"><button type="button" class="btn" data-flip="' + esc(e.id) + '">Turn around</button><button type="button" class="btn" data-cut="' + esc(e.id) + '">Remove</button></div>')
  } else if (!DEMO && selected.length === 2 && selected.every(nodeBy)) {
    const [a, b] = selected.map(nodeBy), types = [...new Set(P.schema.relationships.map((r) => r.type))]
    h = X + "<h2>Two selected</h2><p style=\"margin-top:8px\">" + esc(a.name) + " and " + esc(b.name) + '</p><h3>They are the same thing</h3><div class="row"><button type="button" class="btn" data-do="merge2">Merge into ' + esc(a.name) + '</button></div><h3>Connect them</h3><div class="stack"><input type="text" id="linktype" list="types" aria-label="Connection" placeholder="works at"><datalist id="types">' + types.map((t) => '<option value="' + esc(t) + '">').join("") + '</datalist></div><div class="row"><button type="button" class="btn" data-do="link2">' + esc(a.name) + " to " + esc(b.name) + "</button></div>"
  } else if (selected.length && nodeBy(selected[0])) {
    const n = nodeBy(selected[0]), links = P.edges.filter((e) => e.from === n.id || e.to === n.id), props = Object.entries(n.props)
    h = X + '<p class="what">' + icon(n.label) + esc(n.label) + (n.props.kind || n.props.type ? " · " + esc((n.props.kind || n.props.type).replace(/ \(you said\)$/, "")) : "") + "</p><h2>" + esc(n.name) + "</h2>" + contents(n) +
      (n.links > links.length && place?.id !== n.id ? '<button type="button" class="btn" style="margin-top:14px" data-around="' + esc(n.id) + '">Open its ' + count(n.links, "connection") + "</button>" : "") +
      '<div class="more">' +
      (links.length ? "<details><summary>" + count(links.length, "connection") + "</summary>" + links.slice(0, 40).map((e) => '<div class="link"><button type="button" class="icon" data-edge="' + esc(e.id) + '">' + fact(e) + "</button></div>").join("") + (links.length > 40 ? '<p class="small">and ' + (links.length - 40) + " more on the map</p>" : "") + "</details>" : "") +
      (Object.keys(n.conflicts || {}).length ? "<details><summary>Sources disagree on " + count(Object.keys(n.conflicts).length, "thing") + "</summary>" + Object.entries(n.conflicts).map(([k, v]) => "<h3>" + esc(title(k)) + "</h3><ul>" + v.map((x) => "<li>" + esc(x) + "</li>").join("") + "</ul>").join("") + "</details>" : "") +
      "<details" + (DEMO ? " open" : "") + "><summary>Where it comes from</summary>" + proofs(n.evidence) + (n.aliases?.length ? '<p class="small" style="margin-top:8px">Also called ' + esc(n.aliases.join(", ")) + "</p>" : "") + "</details>" + (DEMO ? "</div>" :
      '<details><summary>Edit</summary><div class="fields">' + [["Type", '<select id="retype" aria-label="Type">' + labels().map((l) => "<option" + (l === n.label ? " selected" : "") + ">" + esc(l) + "</option>").join("") + "</select>"], ...props.filter(([k]) => P.choices?.[n.label]?.[k]).map(([k, v]) => [title(k), '<select data-regroup="' + esc(k) + '" aria-label="' + esc(title(k)) + '">' + P.choices[n.label][k].map((x) => "<option" + (x === v ? " selected" : "") + ">" + esc(x) + "</option>").join("") + "</select>"])].map(([k, v]) => "<span>" + esc(k) + "</span>" + v).join("") +
      '</div><div class="row"><button type="button" class="btn" data-do="rename">Rename</button><button type="button" class="btn" data-do="pick2">Connect or merge</button><button type="button" class="btn" data-do="delnode">Delete</button></div></details></div>')
  }
  c.className = h ? "on" : ""; c.innerHTML = h; c.scrollTop = 0
  // A dot you picked slides out from under the card
  if (h && !place && !moving && selected.length === 1) { const n = cy.getElementById(selected[0]), over = n.length ? n.renderedPosition().x + 90 - (cy.width() - cardRoom()) : 0; if (over > 0 && cardRoom()) { settle(); if (still) cy.panBy({ x: -over, y: 0 }); else cy.animate({ panBy: { x: -over, y: 0 } }, { duration: 450, easing: "ease-in-out" }) } }
  cy.emit("viewport") // names make room for the card
}

function drawDrop() {
  if ($("#paste") && document.activeElement === $("#paste")) return
  $("#sheet").innerHTML = '<div class="drop" id="drop"><strong>Drop your data here</strong><p>Text, notes, PDF, Word, Excel, CSV or JSON</p><div class="row"><label class="btn" style="cursor:pointer">Choose files<input type="file" id="files" multiple hidden></label></div></div>' +
    files.map((f, i) => '<div class="paper"><header><h3>' + esc(f.name) + '</h3><button type="button" class="icon" data-unfile="' + i + '" aria-label="Remove ' + esc(f.name) + '">Remove</button></header></div>').join("") +
    '<div class="paste"><label for="paste">Or paste it</label><textarea id="paste" data-draft="paste" rows="5" placeholder="Paste text, or cells copied from a spreadsheet">' + esc(draft.paste) + "</textarea></div>"
}
const drawPapers = () => { $("#sheet").innerHTML = P.sources.map((s) => '<div class="paper"><h3>' + esc(s.name) + "</h3>" + (s.kind === "table" ? '<div class="scroll"><table><tr>' + s.sample.columns.map((c) => "<th>" + esc(c) + "</th>").join("") + "</tr>" + s.sample.rows.map((r) => "<tr>" + r.map((c) => "<td>" + esc(c) + "</td>").join("") + "</tr>").join("") + '</table></div><p class="small">' + s.size + " rows. " + esc(s.note) + "</p>" : "<p>" + esc(s.sample) + (s.size > 420 ? " …" : "") + "</p>") + "</div>").join("") }

// ---------- actions ----------
const edit = (...ops) => change("POST", "/edit", { ops })
const cutEdge = (id) => { const [from, type, to] = id.split("|"); return { from, type, to } }
const addFiles = (list) => { files.push(...list); draft.paste = $("#paste")?.value ?? draft.paste; drawDrop() }
function answerReview(i, text) { if (!text.trim()) return toast("Pick an answer or write one"); const q = P.review[i]; selected = q.about.slice(); run("/feedback", { text: "Question: " + q.question + "\nMy answer: " + text, selected: q.about, question: q.question }) }
const DO = {
  async sample() { const s = await api("POST", "/sample"); draft.problem = s.problem; files = s.files.map((f) => new File([f.text], f.name)); render() },
  async create() {
    if (!draft.problem.trim()) { toast("Write what you want to find out first"); return $("#problem").focus() }
    if (!files.length && !draft.paste.trim()) return toast("Add some data: a file or pasted text")
    const f = new FormData(); f.append("problem", draft.problem); f.append("text", draft.paste); files.forEach((x) => f.append("files", x))
    const b = document.querySelector('[data-do="create"]'); b.disabled = true
    try { const { id } = await api("POST", "/projects", f); draft.problem = draft.paste = ""; files = []; location.hash = id } finally { b.disabled = false }
  },
  again: () => run("/understand"),
  answers: () => run("/answers", { answers: P.questions.map((q, i) => draft.answers[i] ?? q.answer ?? "") }),
  back() { P.stage = "questions"; plan = null; render() },
  async discuss() { if (!draft.discuss.trim()) { toast("Write what should change"); return $("#discuss").focus() } const text = draft.discuss; await savePlan(); await run("/plan/discuss", { text }); draft.discuss = "" },
  async planyes() { plan = null; board = "plan"; await change("POST", "/plan/decide", { accept: true }) },
  planno: () => change("POST", "/plan/decide", { accept: false }),
  compare: () => run("/compare"),
  async overview() { await leave((i) => i === "G:hub"); place = null; walk = []; selected = []; selEdge = null; trail = []; P.nodes = []; P.edges = []; render() },
  morefixes() { more += 5; render() },
  addtest() { const q = draft.test.trim(); if (!q) return toast("Write a question"); draft.test = ""; return change("POST", "/goals", { question: q }) },
  addlabel() { plan.labels.push({ name: "NewKind" + (plan.labels.length + 1), description: "", identity: "", properties: [] }); board = "plan"; render(); $("#l" + (plan.labels.length - 1)).select() },
  addrel() { const t = $("#rt").value.trim(); if (!t) return toast("Write how they connect, such as “works at”"); plan.relationships.push({ from: $("#rf").value, type: t.toUpperCase().replace(/\W+/g, "_"), to: $("#ro").value, description: "" }); board = "plan"; render() },
  addgoal() { plan.goals.push(""); render(); $("#g" + (plan.goals.length - 1)).focus() },
  async build() { if (!plan.labels.length) return toast("Keep at least one kind of thing"); await savePlan(); await run("/build") },
  feedback() { if (!draft.feedback.trim()) { toast("Write what should change"); return $("#feedback").focus() } const text = draft.feedback; run("/feedback", { text, selected }).then(() => { draft.feedback = "" }) },
  async accept() { const c = P.proposal; await change("POST", "/proposal", { accept: true }); just = c.touched.filter(nodeBy); marks(); if (just.length) look(just); $("#body").scrollTop = 0; toast("Kept. " + (P.edits.at(-1)?.effect ? P.edits.at(-1).effect + ". " : "") + "You can turn it off on the Data tab.") },
  reject: () => change("POST", "/proposal", { accept: false }),
  same() { const x = P.lookalikes[pairAt], a = x.a, b = x.b, keep = a.name.length >= b.name.length ? a : b; selected = []; edit({ op: "merge", node: keep.id, other: keep === a ? b.id : a.id }) },
  apart() { const x = P.lookalikes[pairAt]; edit({ op: "keep_apart", node: x.a.id, other: x.b.id }) },
  nextpair() { pairAt++; render() },
  ask() { if (!draft.ask.trim()) return toast("Write a question"); const q = draft.ask; selected = []; selEdge = null; run("/ask", { question: q }).then(() => { draft.ask = "" }) },
  review: () => run("/review"),
  async addmore() {
    if (!moreFiles.length && !draft.more.trim()) return toast("Choose a file or paste something first")
    const f = new FormData(); f.append("text", draft.more); moreFiles.forEach((x) => f.append("files", x))
    await change("POST", "/sources", f); draft.more = ""; moreFiles = []; render()
  },
  readnew: () => run("/build"),
  reread() { if (confirm("Read every source again from the start? Your changes and rules are kept.")) run("/build", { fresh: true }) },
  undo: () => change("POST", "/undo"),
  fit, tidy() { was = where(); settle(); layout(true); shapeLines(); marks(); if (place || shown.startsWith("kinds")) enter(was) },
  zoomin: () => zoomBy(1.35), zoomout: () => zoomBy(1 / 1.35),
  panel() { skin.wide = !skin.wide; try { localStorage.setItem("kb-look", JSON.stringify(skin)) } catch {} render(); [...document.querySelectorAll("[data-do=panel]")].find((b) => b.offsetWidth)?.focus() },
  look() { editing = !editing; drawLook(); drawTools(); fit() },
  lookreset() { skin = { ...FRESH(), by: skin.by, wide: skin.wide }; relook(); drawLook(); drawCard() },
  close: () => choose([]),
  rename() { const n = nodeBy(selected[0]), name = prompt("New name", n.name); if (name?.trim() && name.trim() !== n.name) edit({ op: "rename", node: n.id, name: name.trim() }) },
  delnode() { const n = nodeBy(selected[0]); edit({ op: "delete_node", node: n.id }).then(() => toast("Deleted " + n.name + ". You can undo it on the Data tab.")) },
  pick2() { choose.two = true; toast("Now click the second dot") },
  merge2() { const [a, b] = selected; selected = [a]; edit({ op: "merge", node: a, other: b }) },
  link2() { const t = $("#linktype").value.trim(); if (!t) return toast("Write how they connect"); const [a, b] = selected; edit({ op: "add_edge", from: a, type: t, to: b }) },
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("button"); if (!b) return
  const d = b.dataset
  $("#toast").classList.remove("on")
  const go = async () => {
    if (b.id === "home") { location.hash = ""; return }
    if (d.do) return DO[d.do]()
    if (d.asked) return openAnswer(+d.asked)
    if (d.open) { location.hash = d.open; return }
    if (d.kill) { if (confirm("Delete “" + d.name + "” for good? This also removes its copy in Neo4j.")) { await api("DELETE", "/projects/" + d.kill); render() } return }
    if (d.tab) { tab = d.tab; $("#body").scrollTop = 0; return render() }
    if (d.opt != null) { const i = +b.closest("[data-q]").dataset.q; if (P.stage === "graph") return answerReview(i, d.opt); draft.answers[i] = (draft.answers[i] ?? P.questions[i].answer) === d.opt ? "" : d.opt; return render() }
    if (d.send) return answerReview(+d.send, $("#r" + d.send).value)
    if (d.skip) return change("POST", "/skip", { question: P.review[+d.skip].question })
    if (d.design) { if (+d.design === P.design) return; plan = null; board = "plan"; return change("POST", "/plan/choose", { design: +d.design }) }
    if (d.board) { board = d.board; selected = []; if (board === "sample" && (!P.sample || JSON.stringify(plan.labels) + JSON.stringify(plan.relationships) !== JSON.stringify(P.schema.labels) + JSON.stringify(P.schema.relationships))) { await savePlan(); if (!P.sample) return run("/plan/try") } return render() }
    if (d.delprop) { const [i, j] = d.delprop.split(","); plan.labels[i].properties.splice(+j, 1); board = "plan"; return render() }
    if (d.idea) return run("/feedback", { text: P.ideas[+d.idea].instruction, selected: [] })
    if (d.fix) { await change("POST", "/finding", { id: d.fix, choice: +d.choice }); $("#body").scrollTop = 0; return look(spots(P.proposal)) }
    if (d.askfix) return run("/feedback", { text: P.findings.find((x) => x.id === d.askfix).ask, selected: [] })
    if (d.dismiss) return change("POST", "/finding", { id: d.dismiss, dismiss: true })
    if (d.look) { const ids = P.findings.find((x) => x.id === d.look).about.slice(0, 20); await ensure(ids); choose([]); just = ids; marks(); return look(ids) }
    if (d.set) { const [k, v] = d.set.split(":"); relook(k === "style" ? { style: v, ...LOOKS[v] } : { [k]: v }); const f = '[data-set="' + d.set + '"]'; drawLook(); $(f)?.focus(); if (k === "motion" && v !== "off" && place) { was = null; enter(null) } return }
    if (d.kind) return visit({ kind: d.kind })
    if (d.walk) { const x = walk[+d.walk]; return visit({ kind: x.kind, id: x.id, group: x.group, part: x.part, parts: x.parts }) }
    if (d.around) return visit({ id: d.around })
    if (d.again) return run("/ask", { question: P.answers[+d.again].question })
    if (d.totest) { await change("POST", "/goals", { question: P.answers[+d.totest].question }); return toast("Added to your tests") }
    if (d.right) { const g = P.goals[+d.right]; return change("POST", "/goals", { question: g.question, right: g.confirmed !== "now" }) }
    if (d.untest) return change("POST", "/goals", { question: P.goals[+d.untest].question, remove: true })
    if (d.switch) { await change("POST", "/edits/" + d.switch, { off: !!d.off }); return toast((d.off ? "Turned off. " : "Turned on. ") + "The graph has " + count(Object.values(P.kinds).reduce((a, b) => a + b, 0), "thing") + " now.") }
    if (d.dellabel) { const [x] = plan.labels.splice(+d.dellabel, 1); plan.relationships = plan.relationships.filter((r) => r.from !== x.name && r.to !== x.name); return render() }
    if (d.delrel) { board = "plan"; plan.relationships.splice(+d.delrel, 1); return render() }
    if (d.delgoal) { plan.goals.splice(+d.delgoal, 1); return render() }
    if (d.show) { if ($("#find")) $("#find").value = ""; if ($("#hits")) $("#hits").hidden = true; if (choose.two && selected.length && selected[0] !== d.show) { const two = [selected.at(-1), d.show]; choose.two = false; await ensure(two); choose(two); return look(two) } if (P.overview && !P.proposal) { walk = []; return visit({ id: d.show }) } await ensure([d.show]); hidden.delete(nodeBy(d.show).label); choose([d.show]); return look([d.show]) }
    if (d.edge) return choose([], d.edge)
    if (d.flip) { const x = cutEdge(d.flip); selEdge = null; return edit({ op: "flip_edge", ...x }) }
    if (d.cut) { const x = cutEdge(d.cut); selEdge = null; return edit({ op: "delete_edge", ...x }) }
    if (d.chip) { hidden.has(d.chip) ? hidden.delete(d.chip) : hidden.add(d.chip); drawTools(); return marks() }
    if (d.trail) { trail = P.answers[+d.trail].used; await ensure(trail); selected = []; selEdge = null; marks(); drawCard(); return look(trail) }
    if (d.unfile) { files.splice(+d.unfile, 1); return drawDrop() }
    if (d.dropsource) { if (confirm("Remove “" + d.name + "” and what was read from it?")) return change("DELETE", "/sources/" + d.dropsource) }
  }
  go().catch(() => {})
})
document.addEventListener("input", (e) => {
  const t = e.target, d = t.dataset
  if (d.draft) draft[d.draft] = t.value
  if (d.paint) relook(d.type ? { kinds: { ...skin.kinds, [d.paint]: { ...skin.kinds[d.paint], color: t.value } } } : { bg: t.value })
  if (d.answer) { draft.answers[d.answer] = t.value; t.closest(".q").querySelectorAll("[data-opt]").forEach((b) => b.setAttribute("aria-pressed", "false")) }
  if (d.goal) plan.goals[d.goal] = t.value
  if (t.id === "find") hits()
})
document.addEventListener("change", (e) => {
  const t = e.target
  if (t.id === "files") addFiles(t.files)
  if (t.id === "sortby") { skin.by = { ...skin.by, [place.label]: t.value }; try { localStorage.setItem("kb-look", JSON.stringify(skin)) } catch {} drawPlace(); $("#sortby")?.focus() }
  if (t.dataset.regroup) edit({ op: "set_props", node: selected[0], props: { [t.dataset.regroup]: t.value, ...(t.dataset.regroup === "level" ? { "level basis": "You set this" } : {}) } }).catch(() => {})
  if (t.dataset.shape) { relook({ kinds: { ...skin.kinds, [t.dataset.shape]: { ...skin.kinds[t.dataset.shape], shape: t.value } } }); drawLook() }
  if (t.dataset.paint) drawLook()
  if (t.id === "morefiles") { moreFiles.push(...t.files); render() }
  if (t.dataset.newprop) { const l = plan.labels[+t.dataset.newprop], name = t.value.trim(); if (name && !(l.properties ||= []).some((x) => x.name.toLowerCase() === name.toLowerCase())) { l.properties.push({ name, meaning: "" }); board = "plan"; render() } }
  if (t.dataset.col) { const { table, node, col } = t.dataset, m = P.mapping.find((x) => x.id === table).nodes[+node]; let c = plan.columns.find((x) => x.table === table && x.node === +node); if (!c) plan.columns.push(c = { table, node: +node, name_column: m.name_column, id_column: m.id_column }); c[col] = t.value; if (!c.name_column && !c.id_column) { plan.columns.splice(plan.columns.indexOf(c), 1); toast("It needs a name or an ID column"); return render() } savePlan().then(render) }
  if (t.id === "retype") edit({ op: "retype", node: selected[0], label: t.value }).catch(() => {})
  if (t.dataset.label) { const l = plan.labels[+t.dataset.label], name = t.value.replace(/\W+/g, ""); if (!name || plan.labels.some((x) => x !== l && x.name === name)) { t.value = l.name; return toast("Each kind needs its own name") } for (const r of plan.relationships) { if (r.from === l.name) r.from = name; if (r.to === l.name) r.to = name } l.name = name; render() }
})
document.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.id === "find") $("#hits [data-show]")?.click() })
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && P?.stage === "graph") choose([])
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && ["feedback", "ask", "discuss"].includes(e.target.id)) DO[e.target.id]()
  if (e.key === "Enter" && e.target.id === "test") DO.addtest()
  if (e.key === "Enter" && e.target.dataset.newprop) e.target.blur()
  if (e.key === "Enter" && /^r\d+$/.test(e.target.id)) answerReview(+e.target.id.slice(1), e.target.value)
})
for (const ev of ["dragover", "dragleave", "drop"]) document.addEventListener(ev, (e) => {
  if (!e.dataTransfer?.types.includes("Files")) return
  e.preventDefault(); $("#drop")?.classList.toggle("over", ev === "dragover")
  if (ev === "drop") { if (!P) addFiles(e.dataTransfer.files); else if (P.stage === "graph") { moreFiles.push(...e.dataTransfer.files); tab = "data"; render() } }
})
document.fonts.load("600 14px Bricolage").finally(() => open(location.hash.slice(1))).then(() => document.documentElement.classList.add("ready"))
})()
