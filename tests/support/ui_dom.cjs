/* Minimal strict DOM and Fetch doubles for the zero-build pages. */
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

class Element {
  constructor(tag) {this.tagName = tag; this.children = []; this.events = {}; this.attributes = {}; this.textContent = ""; this.value = "";}
  set textContent(value) {this.text = String(value); this.children = [];}
  get textContent() {return this.text;}
  get dataset() {return this.data || (this.data = {});}
  get lastElementChild() {return this.children.at(-1);}
  setAttribute(key, value) {this.attributes[key] = String(value);}
  getAttribute(key) {return this.attributes[key] ?? null;}
  append(...nodes) {this.children.push(...nodes);}
  addEventListener(kind, handler) {this.events[kind] = handler;}
  showModal() {this.open = true;}
  close() {this.open = false;}
  scrollIntoView() {}
}

function stream(chunks) {
  const encoded = chunks.map(chunk => new TextEncoder().encode(chunk));
  return {ok: true, body: {getReader: () => ({read: async () => encoded.length
    ? {done: false, value: encoded.shift()} : {done: true}})}};
}

function makeBrowser(page, options = {}) {
  const project = path.resolve(__dirname, "../../demo/static");
  const file = {customer: "index", console: "console", trace: "trace"}[page];
  const html = fs.readFileSync(path.join(project, file + ".html"), "utf8");
  const ids = Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(([, id]) => [id, new Element(id)]));
  if (ids["stream-mode"]) ids["stream-mode"].checked = options.streaming ?? false;
  const replaced = [], requests = [], handlers = {};
  const location = new URL("http://127.0.0.1/" + ({customer: "demo", console: "console", trace: "dev/trace"}[page]) + (options.url || ""));
  const context = {TextDecoder, URLSearchParams, atob, location, window: options.window || {},
    history: {replaceState: (_state, _title, url) => {replaced.push(url); location.href = new URL(url, location.origin);}},
    addEventListener: (name, handler) => {handlers[name] = handler;},
    document: {body: {classList: {toggle: () => {}}}, createElement: tag => new Element(tag),
      getElementById: id => ids[id] || null},
    fetch: async (url, init) => {
      const call = {url, method: init?.method || "GET", authorization: init?.headers?.Authorization,
        body: init?.body ? JSON.parse(init.body) : undefined};
      requests.push(call);
      const result = await options.fetch?.(call);
      if (result instanceof Error) throw result;
      if (result?.stream) return stream(result.stream);
      const data = result?.httpStatus ? result.payload : result ?? {};
      return {ok: !result?.httpStatus, status: result?.httpStatus || 200,
        json: async () => data, text: async () => JSON.stringify(data)};
    }};
  for (const module of ["core", page]) vm.runInNewContext(
    fs.readFileSync(path.join(project, "app", module + ".js"), "utf8"), context, {filename: module + ".js"});
  return {...context, ids, requests, replaced, handlers};
}

function find(node, predicate) {
  if (predicate(node)) return node;
  for (const child of node.children) {const found = find(child, predicate); if (found) return found;}
  return undefined;
}

function text(node) {return [node.textContent, ...node.children.map(text)].join("\n");}
const attr = (node, key, value) => find(node, item => item.getAttribute(key) === value);
const tick = () => new Promise(resolve => setImmediate(resolve));
const frame = (event, data) => "event: " + event + "\ndata: " + JSON.stringify(data) + "\n\n";

module.exports = {makeBrowser, text, attr, tick, frame, find};