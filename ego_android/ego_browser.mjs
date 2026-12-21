#!/usr/bin/env node
/**
 * ego-browser (Android / Termux Chromium 159 CDP edition)
 * Inspired by citrolabs/ego-lite (MIT): parallel Agent Spaces sharing one
 * persistent human-logged-in Chromium profile + Code-Mode JS runner + AXTree Ref Snapshots.
 * Zero external npm dependencies — runs natively on Node >=22 (built-in fetch + WebSocket).
 */
import fs from "node:fs";
import path from "node:path";
import os from "node:os";
import { spawn } from "node:child_process";

const CDP_HOST = "127.0.0.1";
const CDP_PORT = Number(process.env.EGO_CDP_PORT || 19333);
const CDP_BASE = `http://${CDP_HOST}:${CDP_PORT}`;
const PROFILE_DIR =
  process.env.EGO_PROFILE_DIR || path.join(os.homedir(), ".agent-browser-profile");
const STATE_DIR =
  process.env.EGO_STATE_DIR || path.join(os.homedir(), ".ego-browser");
const SPACES_FILE = path.join(STATE_DIR, "spaces.json");
const SHARED_SPACES_FILE =
  process.env.EGO_SHARED_SPACES ||
  "/sdcard/Documents/OmegaVault/omega_shared/ego_android/spaces.json";
const REFS_FILE = path.join(STATE_DIR, "refs.json");

const DEFAULT_UA =
  process.env.EGO_USER_AGENT ||
  "Mozilla/5.0 (Linux; Android 15; POCO F6 Pro) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Mobile Safari/537.36";
const IS_ANDROID =
  os.platform() === "android" ||
  (process.env.EGO_PLATFORM || "").toLowerCase() === "android" ||
  Boolean(process.env.TERMUX_VERSION);

function ensureStateDir() {
  fs.mkdirSync(STATE_DIR, { recursive: true });
}

function readJson(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return fallback;
  }
}

function writeJson(file, data) {
  ensureStateDir();
  fs.writeFileSync(file, JSON.stringify(data, null, 2));
}

function readSpaces() {
  const shared = readJson(SHARED_SPACES_FILE, {});
  const local = readJson(SPACES_FILE, {});
  return { ...shared, ...local };
}

function writeSpaces(data) {
  writeJson(SPACES_FILE, data);
  try {
    fs.mkdirSync(path.dirname(SHARED_SPACES_FILE), { recursive: true });
    fs.writeFileSync(SHARED_SPACES_FILE, JSON.stringify(data, null, 2));
  } catch {
    // /sdcard may be unavailable in isolated sandboxes
  }
}

async function fetchJson(url, opts = {}) {
  const res = await fetch(url, {
    ...opts,
    signal: AbortSignal.timeout(opts.timeoutMs || 5000),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status} for ${url}`);
  return res.json();
}

async function getVersion() {
  try {
    return await fetchJson(`${CDP_BASE}/json/version`, { timeoutMs: 2500 });
  } catch {
    return null;
  }
}

async function listPageTargets() {
  const list = await fetchJson(`${CDP_BASE}/json/list`, { timeoutMs: 4000 });
  return list.filter((t) => t.type === "page");
}

async function createTarget(url = "about:blank") {
  const targetUrl = `${CDP_BASE}/json/new?${encodeURIComponent(url)}`;
  try {
    return await fetchJson(targetUrl, { method: "PUT", timeoutMs: 6000 });
  } catch {
    return await fetchJson(targetUrl, { method: "GET", timeoutMs: 6000 });
  }
}

async function closeTarget(id) {
  await fetch(`${CDP_BASE}/json/close/${encodeURIComponent(id)}`, {
    signal: AbortSignal.timeout(4000),
  });
}

async function ensureChromiumRunning() {
  const existing = await getVersion();
  if (existing) return existing;
  fs.mkdirSync(PROFILE_DIR, { recursive: true });
  const bin = process.env.EGO_CHROMIUM_BIN || "chromium-browser";
  const args = [
    "--headless=new",
    "--disable-gpu",
    "--disable-dev-shm-usage",
    "--mute-audio",
    "--disable-blink-features=AutomationControlled",
    ...(IS_ANDROID ? ["--no-sandbox"] : []),
    `--user-agent=${DEFAULT_UA}`,
    `--remote-debugging-address=127.0.0.1`,
    `--remote-debugging-port=${CDP_PORT}`,
    `--user-data-dir=${PROFILE_DIR}`,
    "--window-size=412,860",
    "about:blank",
  ];
  const child = spawn(bin, args, {
    detached: true,
    stdio: "ignore",
  });
  child.unref();
  for (let i = 0; i < 40; i++) {
    await new Promise((r) => setTimeout(r, 250));
    const v = await getVersion();
    if (v) return v;
  }
  throw new Error(`Chromium did not start on ${CDP_BASE} within 10s`);
}

class CdpSession {
  constructor(wsUrl) {
    this.wsUrl = wsUrl;
    this.nextId = 1;
    this.pending = new Map();
    this.ws = null;
  }

  async connect() {
    await new Promise((resolve, reject) => {
      const ws = new WebSocket(this.wsUrl);
      this.ws = ws;
      const timer = setTimeout(() => reject(new Error("CDP WS connect timeout")), 8000);
      ws.addEventListener("open", () => {
        clearTimeout(timer);
        resolve();
      });
      ws.addEventListener("error", (err) => {
        clearTimeout(timer);
        reject(new Error(`CDP WS error: ${err.message || err.type}`));
      });
      ws.addEventListener("message", (ev) => {
        try {
          const msg = JSON.parse(String(ev.data));
          if (msg.id && this.pending.has(msg.id)) {
            const { resolve: res, reject: rej, timer: t } = this.pending.get(msg.id);
            clearTimeout(t);
            this.pending.delete(msg.id);
            if (msg.error) rej(new Error(msg.error.message || JSON.stringify(msg.error)));
            else res(msg.result || {});
          }
        } catch {
          // ignore unparsed events
        }
      });
      ws.addEventListener("close", () => {
        for (const [, entry] of this.pending) {
          clearTimeout(entry.timer);
          entry.reject(new Error("CDP WS closed"));
        }
        this.pending.clear();
      });
    });
  }

  send(method, params = {}, timeoutMs = 15000) {
    const id = this.nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP timeout: ${method}`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  close() {
    try {
      this.ws?.close();
    } catch {
      // ignore
    }
  }
}

async function resolveSpaceTarget(spaceName = "default", createIfMissing = true) {
  await ensureChromiumRunning();
  const targets = await listPageTargets();
  const spaces = readSpaces();
  const existingId = spaces[spaceName];
  if (existingId) {
    const hit = targets.find((t) => t.id === existingId);
    if (hit) return hit;
  }
  if (!createIfMissing) return null;
  if (spaceName === "default" && targets.length > 0) {
    spaces[spaceName] = targets[0].id;
    writeSpaces(spaces);
    return targets[0];
  }
  const created = await createTarget("about:blank");
  spaces[spaceName] = created.id;
  writeSpaces(spaces);
  return created;
}

async function runWithSession(spaceName, fn) {
  const target = await resolveSpaceTarget(spaceName, true);
  const cdp = new CdpSession(target.webSocketDebuggerUrl);
  await cdp.connect();
  try {
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("DOM.enable");
    return await fn(cdp, target);
  } finally {
    cdp.close();
  }
}

async function evalJs(cdp, expression) {
  const res = await cdp.send("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    returnByValue: true,
  });
  if (res.exceptionDetails) {
    throw new Error(
      res.exceptionDetails.exception?.description ||
        res.exceptionDetails.text ||
        "JS evaluation error",
    );
  }
  return res.result?.value;
}

const SNAPSHOT_SCRIPT = `(() => {
  const refs = [];
  const lines = [];
  const seen = new Set();
  const interactive = 'a[href],button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="checkbox"],[role="tab"],[contenteditable="true"]';
  function walk(root, framePrefix) {
    const nodes = root.querySelectorAll(interactive);
    for (const el of nodes) {
      if (seen.has(el)) continue;
      seen.add(el);
      const rect = el.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) continue;
      const style = window.getComputedStyle(el);
      if (style.visibility === 'hidden' || style.display === 'none') continue;
      const idx = refs.length + 1;
      const ref = 'e' + idx;
      const role = el.getAttribute('role') || el.tagName.toLowerCase();
      const label = (
        el.getAttribute('aria-label') ||
        el.getAttribute('placeholder') ||
        el.innerText ||
        el.value ||
        el.getAttribute('title') ||
        el.getAttribute('href') ||
        ''
      ).replace(/\\s+/g, ' ').trim().slice(0, 90);
      const x = Math.round(rect.left + rect.width / 2);
      const y = Math.round(rect.top + rect.height / 2);
      refs.push({ ref, role, label, x, y, frame: framePrefix });
      lines.push('[' + ref + '] ' + role + (label ? ' "' + label + '"' : ''));
      if (refs.length >= 160) return;
    }
    for (const f of root.querySelectorAll('iframe')) {
      try {
        if (f.contentDocument) walk(f.contentDocument, framePrefix + 'iframe>');
      } catch {}
    }
  }
  walk(document, '');
  return {
    title: document.title || '',
    url: location.href,
    refs,
    content: lines.join('\\n'),
    textPreview: (document.body?.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 1200)
  };
})()`;

async function doSnapshot(cdp, spaceName) {
  const snap = await evalJs(cdp, SNAPSHOT_SCRIPT);
  const allRefs = readJson(REFS_FILE, {});
  allRefs[spaceName] = snap.refs || [];
  writeJson(REFS_FILE, allRefs);
  return snap;
}

async function resolveCoords(cdp, spaceName, refOrSelector) {
  const allRefs = readJson(REFS_FILE, {});
  const list = allRefs[spaceName] || [];
  const byRef = list.find((r) => r.ref === refOrSelector);
  if (byRef) return { x: byRef.x, y: byRef.y };
  const coords = await evalJs(
    cdp,
    `(() => {
      const el = document.querySelector(${JSON.stringify(refOrSelector)});
      if (!el) return null;
      el.scrollIntoView({ block: 'center', inline: 'center' });
      const r = el.getBoundingClientRect();
      return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) };
    })()`,
  );
  if (!coords) throw new Error(`Target not found: ${refOrSelector}`);
  return coords;
}

async function dispatchClick(cdp, x, y) {
  await cdp.send("Input.dispatchMouseEvent", {
    type: "mouseMoved",
    x,
    y,
    button: "none",
  });
  await cdp.send("Input.dispatchMouseEvent", {
    type: "mousePressed",
    x,
    y,
    button: "left",
    clickCount: 1,
  });
  await cdp.send("Input.dispatchMouseEvent", {
    type: "mouseReleased",
    x,
    y,
    button: "left",
    clickCount: 1,
  });
}

function parseFlag(args, flag, fallback) {
  const idx = args.indexOf(flag);
  if (idx !== -1 && idx + 1 < args.length) return args[idx + 1];
  return fallback;
}

function stripFlags(args) {
  const out = [];
  for (let i = 0; i < args.length; i++) {
    if (args[i] === "--space" || args[i] === "--out") {
      i++;
      continue;
    }
    out.push(args[i]);
  }
  return out;
}

async function main() {
  const argv = process.argv.slice(2);
  const cmd = argv[0] || "status";
  const space = parseFlag(argv, "--space", "default");
  const pos = stripFlags(argv.slice(1));

  if (cmd === "start") {
    const v = await ensureChromiumRunning();
    console.log(JSON.stringify({ ok: true, cdp: CDP_BASE, browser: v.Browser, profile: PROFILE_DIR }));
    return;
  }

  if (cmd === "status") {
    const v = await getVersion();
    const targets = v ? await listPageTargets() : [];
    const spaces = readSpaces();
    console.log(
      JSON.stringify(
        {
          ok: Boolean(v),
          cdp: CDP_BASE,
          browser: v?.Browser || null,
          profile: PROFILE_DIR,
          pages: targets.map((t) => ({ id: t.id, title: t.title, url: t.url })),
          spaces,
        },
        null,
        2,
      ),
    );
    return;
  }

  if (cmd === "tabs") {
    await ensureChromiumRunning();
    console.log(JSON.stringify(await listPageTargets(), null, 2));
    return;
  }

  if (cmd === "spaces") {
    console.log(JSON.stringify(readSpaces(), null, 2));
    return;
  }

  if (cmd === "space") {
    const sub = pos[0];
    const name = pos[1] || "agent-1";
    const spaces = readSpaces();
    if (sub === "new") {
      await ensureChromiumRunning();
      const created = await createTarget(pos[2] || "about:blank");
      spaces[name] = created.id;
      writeSpaces(spaces);
      console.log(JSON.stringify({ ok: true, space: name, targetId: created.id, url: created.url }));
      return;
    }
    if (sub === "close") {
      const id = spaces[name];
      if (id) {
        await closeTarget(id).catch(() => {});
        delete spaces[name];
        writeSpaces(spaces);
      }
      console.log(JSON.stringify({ ok: true, closed: name }));
      return;
    }
    throw new Error("Usage: ego-browser space <new|close> <name> [url]");
  }

  if (cmd === "open") {
    const url = pos[0];
    if (!url) throw new Error("Usage: ego-browser open <url> [--space <name>]");
    const fullUrl = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url) ? url : `https://${url}`;
    const res = await runWithSession(space, async (cdp) => {
      await cdp.send("Page.navigate", { url: fullUrl });
      await new Promise((r) => setTimeout(r, 1200));
      const snap = await doSnapshot(cdp, space);
      return { ok: true, space, title: snap.title, url: snap.url, refsCount: snap.refs.length };
    });
    console.log(JSON.stringify(res, null, 2));
    return;
  }

  if (cmd === "snapshot") {
    const snap = await runWithSession(space, (cdp) => doSnapshot(cdp, space));
    console.log(JSON.stringify(snap, null, 2));
    return;
  }

  if (cmd === "eval") {
    const code = pos.join(" ");
    if (!code) throw new Error("Usage: ego-browser eval \"<async js body>\" [--space <name>]");
    const out = await runWithSession(space, async (cdp) => {
      const api = {
        navigate: async (u) => {
          const full = /^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(u) ? u : `https://${u}`;
          await cdp.send("Page.navigate", { url: full });
          await new Promise((r) => setTimeout(r, 1000));
          return evalJs(cdp, "location.href");
        },
        snapshot: () => doSnapshot(cdp, space),
        click: async (target) => {
          const pt = await resolveCoords(cdp, space, target);
          await dispatchClick(cdp, pt.x, pt.y);
          return pt;
        },
        fill: async (target, value) => {
          const pt = await resolveCoords(cdp, space, target);
          await dispatchClick(cdp, pt.x, pt.y);
          await cdp.send("Input.insertText", { text: String(value) });
          return { ...pt, filled: true };
        },
        press: async (key) => {
          await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key });
          await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key });
        },
        wait: (ms = 500) => new Promise((r) => setTimeout(r, ms)),
        text: () => evalJs(cdp, "document.body?.innerText || ''"),
        js: (expr) => evalJs(cdp, expr),
        screenshot: async (outPath) => {
          const r = await cdp.send("Page.captureScreenshot", { format: "png" });
          const dest = outPath || path.join(STATE_DIR, `shot_${Date.now()}.png`);
          fs.writeFileSync(dest, Buffer.from(r.data, "base64"));
          return dest;
        },
      };
      const fn = new Function(
        "api",
        `const { navigate, snapshot, click, fill, press, wait, text, js, screenshot } = api; return (async () => { ${code} })();`,
      );
      return await fn(api);
    });
    console.log(JSON.stringify({ ok: true, space, result: out }, null, 2));
    return;
  }

  throw new Error(`Unknown command: ${cmd}. Use: start|status|open|snapshot|tabs|spaces|space|eval`);
}

main().catch((err) => {
  console.error(JSON.stringify({ ok: false, error: err.message || String(err) }));
  process.exit(1);
});
