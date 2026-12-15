/* Runs the Python planner (ffxiii_infusion) in Pyodide, off the page's main thread.

   Messages in:  {type: "plan", id, request}       request = {target, level, wanted: [ability ids], prefs}
                 {type: "check_prefs", id, text}    validate the text of a preferences.toml
   Messages out: {type: "status", text}            while loading
                 {type: "ready", python}            loaded
                 {type: "reply", id, data}          the JSON answer of the Python side
                 {type: "fatal", error}             loading failed
   The page cancels a search by terminating the worker and starting a new one. */
"use strict";

const PYODIDE_VERSION = "0.29.5";
const PYODIDE_URL = `https://cdn.jsdelivr.net/pyodide/v${PYODIDE_VERSION}/full/`;

let engine = null;
const queue = [];

function status(text) { postMessage({ type: "status", text }); }

async function init() {
  status("Loading Python…");
  importScripts(PYODIDE_URL + "pyodide.js");
  const py = await loadPyodide({ indexURL: PYODIDE_URL });
  status("Loading sqlite3…");
  await py.loadPackage("sqlite3");
  status("Loading the planner…");
  const build = new URL("data/engine.zip", self.location).href;
  const resp = await fetch(build, { cache: "no-cache" });
  if (!resp.ok) throw new Error(`cannot load ${build}: HTTP ${resp.status}`);
  py.unpackArchive(await resp.arrayBuffer(), "zip", { extractDir: "/home/pyodide/app" });
  py.runPython(`
import sys
sys.path.insert(0, "/home/pyodide/app")
from ffxiii_infusion.web_api import Engine
engine = Engine()
`);
  engine = py.globals.get("engine");
  postMessage({ type: "ready", python: py.runPython("import sys; sys.version.split()[0]") });
  while (queue.length) handle(queue.shift());
}

function handle(msg) {
  let text;
  try {
    if (msg.type === "plan") text = engine.plan_json(JSON.stringify(msg.request));
    else if (msg.type === "check_prefs") text = engine.check_prefs_json(msg.text);
    else text = JSON.stringify({ ok: false, error: `unknown message ${msg.type}` });
  } catch (e) {
    text = JSON.stringify({ ok: false, error: `Python error: ${e.message || e}` });
  }
  postMessage({ type: "reply", id: msg.id, data: JSON.parse(text) });
}

onmessage = (e) => {
  if (engine) handle(e.data);
  else queue.push(e.data);
};

init().catch((e) => postMessage({ type: "fatal", error: String(e && e.message ? e.message : e) }));
