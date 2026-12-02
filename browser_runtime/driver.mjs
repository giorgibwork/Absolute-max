import { Window } from "happy-dom";

let raw = "";
for await (const chunk of process.stdin) raw += chunk;
const req = JSON.parse(raw || "{}");

const enableJs = Boolean(req.enable_js);
const win = new Window({
  url: req.url || "https://example.com",
  settings: {
    enableJavaScriptEvaluation: enableJs,
    disableJavaScriptFileLoading: true,
    disableCSSFileLoading: true,
    disableIframePageLoading: true,
    suppressInsecureJavaScriptEnvironmentWarning: true,
  },
});

const doc = win.document;
doc.open();
doc.write(req.html || "");
doc.close();

const actions = [];
// Fill inputs: req.fills = [{selector, value}]
for (const f of req.fills || []) {
  const el = doc.querySelector(f.selector);
  if (el) {
    el.value = String(f.value ?? "");
    el.setAttribute("value", String(f.value ?? ""));
    actions.push({ op: "fill", selector: f.selector, ok: true });
  } else {
    actions.push({ op: "fill", selector: f.selector, ok: false, error: "not_found" });
  }
}

let nav_request = null;

// Click element
if (req.click) {
  const el = doc.querySelector(req.click);
  if (el) {
    el.click();
    const href = el.getAttribute("href");
    if (href) {
      nav_request = { method: "GET", url: new URL(href, win.location.href).href, data: null };
    }
    actions.push({ op: "click", selector: req.click, ok: true, text: (el.textContent || "").trim().slice(0, 120) });
  } else {
    actions.push({ op: "click", selector: req.click, ok: false, error: "not_found" });
  }
}

// Submit form -> resolve method, action URL, and encoded fields for curl_cffi execution
if (req.submit) {
  const form = doc.querySelector(req.submit);
  if (form) {
    const method = (form.getAttribute("method") || "GET").toUpperCase();
    const actionUrl = new URL(form.getAttribute("action") || win.location.href, win.location.href).href;
    const data = {};
    for (const inp of form.querySelectorAll("input, textarea, select")) {
      const name = inp.getAttribute("name");
      if (!name) continue;
      const type = (inp.getAttribute("type") || "text").toLowerCase();
      if ((type === "checkbox" || type === "radio") && !inp.checked) continue;
      data[name] = inp.value ?? inp.getAttribute("value") ?? "";
    }
    nav_request = { method, url: actionUrl, data };
    actions.push({ op: "submit", selector: req.submit, ok: true, method, url: actionUrl, fields: Object.keys(data) });
  } else {
    actions.push({ op: "submit", selector: req.submit, ok: false, error: "form_not_found" });
  }
}

// Optional JS eval inside Happy-DOM V8 context
let eval_result = null;
if (req.eval_js && enableJs) {
  try {
    eval_result = win.eval(req.eval_js);
  } catch (e) {
    eval_result = { error: String(e) };
  }
}

// Extract CSS matches
let extracted = [];
if (req.extract) {
  for (const el of Array.from(doc.querySelectorAll(req.extract)).slice(0, 40)) {
    extracted.push({
      tag: el.tagName.toLowerCase(),
      text: (el.textContent || "").trim().slice(0, 300),
      href: el.getAttribute("href") || undefined,
    });
  }
}

// Auto-extract SPA hydration state (__NEXT_DATA__, LD+JSON, API endpoints)
const spa_state = {};
const nextEl = doc.querySelector("script#__NEXT_DATA__");
if (nextEl) {
  try { spa_state.next_data = JSON.parse(nextEl.textContent || "{}"); } catch {}
}
const ldJson = [];
for (const s of doc.querySelectorAll('script[type="application/ld+json"]')) {
  try { ldJson.push(JSON.parse(s.textContent || "{}")); } catch {}
}
if (ldJson.length) spa_state.ld_json = ldJson.slice(0, 5);

const forms = req.list_forms ? Array.from(doc.querySelectorAll("form")).slice(0, 15).map((f, i) => ({
  index: i,
  id: f.getAttribute("id") || "",
  method: (f.getAttribute("method") || "GET").toUpperCase(),
  action: f.getAttribute("action") || "",
  inputs: Array.from(f.querySelectorAll("input,select,textarea")).slice(0, 20).map(x => ({
    name: x.getAttribute("name") || "",
    type: x.getAttribute("type") || x.tagName.toLowerCase(),
  })),
})) : undefined;

const links = req.list_links ? Array.from(doc.querySelectorAll("a[href]")).slice(0, 40).map(a => ({
  text: (a.textContent || "").trim().slice(0, 80),
  href: new URL(a.getAttribute("href"), win.location.href).href,
})) : undefined;

const bodyText = (doc.body?.textContent || "").replace(/\s+/g, " ").trim().slice(0, 4000);
const out = {
  ok: true,
  title: doc.title || "",
  url: win.location.href,
  actions,
  nav_request,
  eval_result,
  extracted,
  spa_state,
  forms,
  links,
  text_preview: bodyText,
  html_len: (doc.documentElement?.outerHTML || "").length,
};
win.close();
process.stdout.write(JSON.stringify(out));
