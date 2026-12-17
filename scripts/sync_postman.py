"""Regenerate the API Reference sources in fern/ from the public Postman workspace.

Fern's own Postman import stopped updating this site once the GitHub repo was connected, so this
does the same job: it reads every public collection of the workspace (postman.com's public endpoint,
no key) and writes, in the format Fern's import used, so order_nav.py and split_apis.py keep working
and page URLs stay the same:

- fern/specs/<team>-<workspace>-<collection uid>[-part-N].json: OpenAPI 3.1, one operation per
  Postman request. Requests sharing a method and path go into separate parts (part N holds the N-th
  one), so none is merged away. Each operation carries the request name (`summary`), its folder path
  (`x-fern-sdk-group-name`) and a method name (`x-fern-sdk-method-name`) built like Fern's.
- fern/docs/pages/<...>-overview.mdx: the collection description (the section's overview page).
- fern/apis/generative-ai-apis/generators.yml: one spec entry per part, namespaced per collection.
- fern/docs.yml: the API Reference sections, one per collection (existing slugs and namespaces kept).

  python scripts/sync_postman.py            rewrite fern/ in place
  python scripts/sync_postman.py --check    exit 1 if fern/ would change

Then run order_nav.py and split_apis.py. Standard library only.
"""
import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

from order_nav import DOCS, GENERATORS, ROOT, SECTION_INDENT, UID_RE

WORKSPACE = "39776787-fc1a-4934-8039-ec1c0147df80"
PROXY = "https://www.postman.com/_api/ws/proxy"
SPECS, PAGES = ROOT / "specs", ROOT / "docs" / "pages"
VAR_RE = re.compile(r"\{\{([^{}]+)\}\}")
SKIP_HEADERS = {"content-type", "accept", "content-length"}
MAX_STRING = 4000  # longer example strings (base64 media) are cut, so specs stay small


def proxy(service, path):
    body = json.dumps({"service": service, "method": "GET", "path": path}).encode()
    for delay in (2, 5, 15, 30, 60, 0):
        req = urllib.request.Request(PROXY, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "fern-docs-sync/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read())["data"]
        except urllib.error.HTTPError as e:
            if (e.code != 429 and e.code < 500) or not delay:
                sys.exit(f"postman.com read failed ({e.code}) for {service}{path}")
        except (urllib.error.URLError, TimeoutError) as e:
            if not delay:
                sys.exit(f"postman.com read failed for {service}{path}: {e}")
        time.sleep(delay)


def method_name(name):
    """Fern's method name for a request: `Messages (claude-opus-5-5)` -> `messagesClaudeOpus55`."""
    words = re.findall(r"[^\W_]+", name or "")
    if not words:
        return "endpoint"
    return words[0][0].lower() + words[0][1:] + "".join(w[0].upper() + w[1:] for w in words[1:])


def slugify(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def schema_of(value):
    if isinstance(value, dict):
        return {"type": "object", "properties": {k: schema_of(v) for k, v in value.items()}}
    if isinstance(value, list):
        return {"type": "array", "items": schema_of(value[0]) if value else {}}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, int):
        return {"type": "integer"}
    if isinstance(value, float):
        return {"type": "number"}
    return {"type": "string"} if isinstance(value, str) else {}


def trim(value):
    if isinstance(value, dict):
        return {k: trim(v) for k, v in value.items()}
    if isinstance(value, list):
        return [trim(v) for v in value]
    if isinstance(value, str) and len(value) > MAX_STRING:
        return value[:200] + f"... ({len(value):,} characters)"
    return value


def scalar(text):
    """Header values as typed examples, like Fern's import (`10000000` -> integer)."""
    return int(text) if re.fullmatch(r"-?\d{1,15}", text or "") else text


def split_url(url, variables):
    """(base URL, OpenAPI path, query params) for a Postman request URL."""
    url = (url or "").strip()
    url, _, query = url.partition("?")
    if m := re.match(r"^\{\{([^{}]+)\}\}(.*)$", url):
        base, rest = variables.get(m[1]) or "{" + m[1] + "}", m[2]
    elif m := re.match(r"^(https?://[^/]+)(.*)$", url):
        base, rest = m[1], m[2]
    else:
        base, rest = "", url
    path = "/" + rest.strip("/")
    path = re.sub(r"/:([A-Za-z_][\w.-]*)", r"/{\1}", path)
    path = VAR_RE.sub(lambda v: "{" + v[1] + "}", path)
    params = [p.split("=", 1) + [""] for p in query.split("&") if p] if query else []
    return VAR_RE.sub(lambda v: "{" + v[1] + "}", base), path, [(p[0], p[1]) for p in params]


def request_body(req):
    mode = req.get("dataMode")
    if req.get("dataDisabled") or req.get("method", "GET").upper() == "GET" and not req.get("rawModeData"):
        return None
    if mode == "raw" and req.get("rawModeData"):
        raw = req["rawModeData"]
        try:
            value = json.loads(raw)
            return {"content": {"application/json": {"schema": schema_of(value), "example": trim(value)}}}
        except ValueError:
            lang = ((req.get("dataOptions") or {}).get("raw") or {}).get("language")
            ctype = "application/json" if lang == "json" else "text/plain"
            return {"content": {ctype: {"schema": {"type": "string"}, "example": trim(raw)}}}
    if mode in ("params", "urlencoded") and req.get("data"):
        props, example = {}, {}
        for f in req["data"]:
            if f.get("enabled") is False or not f.get("key"):
                continue
            if f.get("type") == "file":
                props[f["key"]] = {"type": "string", "format": "binary"}
            else:
                props[f["key"]] = {"type": "string", "example": f.get("value") or ""}
                example[f["key"]] = f.get("value") or ""
        ctype = "multipart/form-data" if mode == "params" else "application/x-www-form-urlencoded"
        return {"content": {ctype: {"schema": {"type": "object", "properties": props}, "example": example}}}
    if mode in ("binary", "file"):
        return {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}
    return None


def responses(req):
    out = {}
    by_id = {r["id"]: r for r in req.get("responses") or []}
    for r in [by_id[i] for i in req.get("responses_order") or [] if i in by_id] or list(by_id.values()):
        code = str((r.get("responseCode") or {}).get("code") or 200)
        if code in out:
            continue
        entry = {"description": (r.get("responseCode") or {}).get("name") or r.get("name") or "Response"}
        headers = {h["key"]: {"schema": schema_of(scalar(h.get("value"))), "example": scalar(h.get("value"))}
                   for h in r.get("headers") or [] if h.get("key") and h["key"].lower() != "set-cookie"}
        if headers:
            entry["headers"] = headers
        text = r.get("text")
        if text:
            try:
                value = json.loads(text)
                entry["content"] = {"application/json": {"schema": schema_of(value), "example": trim(value)}}
            except ValueError:
                entry["content"] = {r.get("mime") or "text/plain": {"schema": {"type": "string"}, "example": trim(text)}}
        out[code] = entry
    return out


def operation(req, groups, name_counts, variables):
    base, path, query = split_url(req.get("url"), variables)
    params = [{"name": k, "in": "query", "schema": {"type": "string"}, "example": v} for k, v in query]
    for h in req.get("headerData") or []:
        if h.get("enabled") is not False and h.get("key") and h["key"].lower() not in SKIP_HEADERS:
            params.append({"name": h["key"], "in": "header", "schema": {"type": "string"}, "example": h.get("value") or ""})
    op = {"summary": re.sub(r"<(?=[A-Za-z/])", "< ", req["name"])}  # `<id>` would read as an MDX tag
    if req.get("description"):
        op["description"] = req["description"]
    if params:
        op["parameters"] = params
    op["responses"] = responses(req)
    if body := request_body(req):
        op["requestBody"] = body
    name = method_name(req["name"])
    name_counts[(groups, name)] += 1
    op["x-fern-sdk-method-name"] = name + (str(name_counts[(groups, name)]) if name_counts[(groups, name)] > 1 else "")
    if groups:
        op["x-fern-sdk-group-name"] = list(groups)
    return base, path, req.get("method", "GET").lower(), op


def collection_specs(data):
    """[(file suffix, spec)] for one collection: part N holds the N-th request of each method + path."""
    variables = {v["key"]: v.get("value") for v in data.get("variables") or [] if v.get("key") and v.get("value")}
    folders = {f["id"]: f for f in data.get("folders") or []}
    requests = {r["id"]: r for r in data.get("requests") or []}

    def ordered(order, pool, parent):
        items = [pool[i] for i in order or [] if i in pool and pool[i].get("folder") == parent]
        seen = {x["id"] for x in items}
        return items + [x for x in pool.values() if x.get("folder") == parent and x["id"] not in seen]

    flat = []

    def walk(node, fid, groups):
        for r in ordered(node.get("order"), requests, fid):
            flat.append((r, groups))
        for f in ordered(node.get("folders_order"), folders, fid):
            walk(f, f["id"], groups + (f["name"],))

    walk(data, None, ())
    parts, seen, names, bases = [], Counter(), Counter(), Counter()
    for req, groups in flat:
        base, path, verb, op = operation(req, groups, names, variables)
        if base:
            bases[base] += 1
        seen[(verb, path)] += 1
        k = seen[(verb, path)]
        while len(parts) < k:
            parts.append({})
        parts[k - 1].setdefault(path, {})[verb] = op
    info = {"title": data["name"], "version": "1.0.0"}
    if data.get("description"):
        info["description"] = data["description"]
    servers = [{"url": b} for b, _ in bases.most_common()]
    return [("" if i == 0 else f"-part-{i + 1}",
             {"openapi": "3.1.0", "info": info, "servers": servers, "paths": paths}) for i, paths in enumerate(parts)]


def dump(path, text, changed, check):
    old = path.read_text(encoding="utf-8").replace("\r\n", "\n") if path.exists() else None
    if old != text:
        changed.append(path)
        if not check:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="exit 1 if fern/ would change")
    args = ap.parse_args()

    uids = proxy("workspaces", f"/workspaces/{WORKSPACE}?include=elements")["elements"].get("collections") or []
    with ThreadPoolExecutor(4) as ex:
        cols = list(ex.map(lambda u: proxy("sync", f"/collection/{u}?populate=true"), uids))
    lines = DOCS.read_text(encoding="utf-8").splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith(SECTION_INDENT)]
    if not starts:
        sys.exit(f"no API Reference sections in {DOCS}")
    end = starts[-1] + 1
    while end < len(lines) and (lines[end].startswith("        ") or not lines[end].strip()):
        end += 1
    while not lines[end - 1].strip():
        end -= 1
    known, blocks = {}, {}  # collection uid -> (slug, namespace) so URLs don't change, and its section block
    for a, b in zip(starts, starts[1:] + [end]):
        block = lines[a:b]
        summary = next((l.split(":", 1)[1].strip() for l in block if l.strip().startswith("summary:")), "")
        slug = next((l.split(":", 1)[1].strip() for l in block if l.strip().startswith("slug:")), "")
        ns = next((block[i + 1].strip()[2:] for i, l in enumerate(block) if l.strip() == "referenced-packages:"), None)
        if (m := UID_RE.search(summary)) and ns:
            known[m[1]], blocks[m[1]] = (slug, ns), block

    changed, keep, sections, gens = [], set(), [], ["api:", "  specs:"]
    for uid, data in zip(uids, cols):
        prefix = f"{data.get('team') or data['owner']}-{WORKSPACE}-{uid}"
        slug, ns = known.get(uid) or (slugify(data["name"]),) * 2
        for suffix, spec in collection_specs(data):
            path = SPECS / f"{prefix}{suffix}.json"
            keep.add(path.name)
            dump(path, json.dumps(spec, indent=2, ensure_ascii=False) + "\n", changed, args.check)
            gens += [f"    - openapi: ../../specs/{path.name}", f"      namespace: {ns}", "      settings:",
                     "        ignore-tags: true"]
        page = PAGES / f"{prefix}-overview.mdx"
        keep.add(page.name)
        dump(page, f"---\ntitle: {json.dumps(data['name'], ensure_ascii=False)}\n---\n\n{data.get('description') or ''}\n",
             changed, args.check)
        title = f"{SECTION_INDENT}{json.dumps(data['name'], ensure_ascii=False)}"
        if blocks.get(uid, [""])[0] == title:  # keep the section as is (order_nav.py owns its contents)
            sections.append((list(blocks).index(uid), blocks[uid]))
        else:
            sections.append((len(blocks), [title, f"        slug: {slug}", f"        summary: docs/pages/{page.name}",
                                           "        collapsed: true", "        referenced-packages:", f"          - {ns}",
                                           "        contents: []"]))
    dump(GENERATORS, "\n".join(gens) + "\n", changed, args.check)
    section_lines = [line for _, block in sorted(sections, key=lambda s: s[0]) for line in block]
    dump(DOCS, "\n".join(lines[:starts[0]] + section_lines + lines[end:]) + "\n", changed, args.check)
    stale = [p for p in list(SPECS.glob("*.json")) + list(PAGES.glob("*-overview.mdx")) if p.name not in keep]
    for p in stale:
        changed.append(p)
        if not args.check:
            p.unlink()
    ops = sum(len(v) for p in SPECS.glob("*.json") if p.name in keep
              for v in json.loads(p.read_text(encoding="utf-8"))["paths"].values()) if not args.check else None
    print(f"{len(cols)} collections; {len(changed)} files {'would change' if args.check else 'changed'}"
          + (f" ({len(stale)} removed)" if stale else "") + (f"; {ops} operations" if ops is not None else ""))
    if args.check and changed:
        sys.exit(1)


if __name__ == "__main__":
    main()
