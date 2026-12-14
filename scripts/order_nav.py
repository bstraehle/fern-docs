"""Order the API Reference navigation in fern/docs.yml like the Postman workspace.

Collections (one section each) are sorted A-Z as in the Postman sidebar. Inside each section,
folders and requests follow their order in the Postman collection. Sections start collapsed, and
the API Reference isn't flattened: Fern renders top-level sections as fixed headings that can't
collapse. The collection order is read from postman.com's public endpoint (no key needed), so
this works for public collections only.

  python scripts/order_nav.py           rewrite fern/docs.yml in place
  python scripts/order_nav.py --check   exit 1 if fern/docs.yml isn't ordered yet

Standard library only.
"""
import argparse
import json
import pathlib
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent.parent / "fern"
DOCS = ROOT / "docs.yml"
GENERATORS = ROOT / "apis" / "generative-ai-apis" / "generators.yml"
PROXY = "https://www.postman.com/_api/ws/proxy"
UID_RE = re.compile(r"(\d+-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})-overview\.mdx$")
SECTION_INDENT = "      - section: "
WORD_RE = re.compile(r"[A-Z]{2,}(?=[A-Z][a-z]+[0-9]*|\b|[^A-Za-z]|$)|[A-Z]?[a-z]+[0-9]*|[A-Z]+|[0-9]+"
                     r"|[^\sA-Za-z0-9_\-./()&,:+'\"{}]+")


def camel(name):
    """Fern's subpackage name for a folder ("Messages Batches" -> "messagesBatches", "{engine_id}" -> "engineId")."""
    words = WORD_RE.findall(name)
    return "".join(w.lower() if i == 0 else w[:1].upper() + w[1:].lower() for i, w in enumerate(words))


def squash(s):
    """Fern sometimes adds spaces to request names ("<id>" -> "< id>")."""
    return re.sub(r"\s+", "", s or "")


def q(s):
    return json.dumps(s, ensure_ascii=False)


def proxy_get(path):
    body = json.dumps({"service": "sync", "method": "GET", "path": path}).encode()
    for delay in (2, 5, 15, 30, 0):
        req = urllib.request.Request(PROXY, data=body, method="POST", headers={
            "Content-Type": "application/json", "User-Agent": "fern-docs-order-nav/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return json.loads(r.read())["data"]
        except urllib.error.HTTPError as e:
            if (e.code != 429 and e.code < 500) or not delay:
                sys.exit(f"postman.com read failed ({e.code}) for {path}")
        except (urllib.error.URLError, TimeoutError) as e:
            if not delay:
                sys.exit(f"postman.com read failed for {path}: {e}")
        time.sleep(delay)


def postman_tree(uid):
    """[(folder_name, [children])] or [(None, (request name, HTTP method, url))] in Postman order."""
    data = proxy_get(f"/collection/{uid}?populate=true")
    folders = {f["id"]: f for f in data.get("folders") or []}
    requests = {r["id"]: r for r in data.get("requests") or []}

    def ordered(order, pool, parent):
        items = [pool[i] for i in order or [] if i in pool and pool[i].get("folder") == parent]
        seen = {x["id"] for x in items}
        return items + [x for x in pool.values() if x.get("folder") == parent and x["id"] not in seen]

    def walk(node, fid):
        out = [(f["name"], walk(f, f["id"])) for f in ordered(node.get("folders_order"), folders, fid)]
        return out + [(None, (r["name"], r.get("method"), r.get("url"))) for r in ordered(node.get("order"), requests, fid)]

    return walk(data, None)


def spec_endpoints():
    """namespace -> {(folder names...): deque[(request name, method name, HTTP method, path)]} in spec order."""
    out = defaultdict(lambda: defaultdict(deque))
    spec = None
    for line in GENERATORS.read_text(encoding="utf-8").splitlines():
        if m := re.search(r"openapi:\s*(\S+\.json)", line):
            spec = (GENERATORS.parent / m[1]).resolve()
        elif (m := re.search(r"namespace:\s*(\S+)", line)) and spec:
            for path, path_item in json.loads(spec.read_text(encoding="utf-8"))["paths"].items():
                for verb, op in path_item.items():
                    if isinstance(op, dict) and "x-fern-sdk-method-name" in op:
                        groups = tuple(op.get("x-fern-sdk-group-name") or ())
                        out[m[1]][groups].append((op.get("summary"), op["x-fern-sdk-method-name"], verb.upper(), path))
            spec = None
    return out


def url_key(url):
    """Comparable path: drops a leading {{baseUrl}}-style variable, braces and punctuation."""
    return re.sub(r"[^a-z0-9]", "", re.sub(r"^\{\{[^}]*\}\}", "", (url or "").lower()))


def match(queue, request):
    """The spec endpoint for a Postman request: same name, then same HTTP method, then same path."""
    name, verb, url = request
    hits = [e for e in queue if e[0] == name] or [e for e in queue if squash(e[0]) == squash(name)]
    for narrow in (lambda e: e[2] == verb, lambda e: url_key(url).endswith(url_key(e[3]))):
        if len(hits) > 1:
            hits = [e for e in hits if narrow(e)] or hits
    return hits[0] if hits else None


def contents_for(ns, tree, endpoints, warnings):
    def locator(groups, method=None):
        return ".".join([ns, *map(camel, groups), *([method] if method else [])])

    def walk(nodes, groups):
        items = []
        for folder, child in nodes:
            if folder is None:
                hit = match(endpoints.get(groups, ()), child)
                if hit is None:
                    warnings.append(f"{ns}: no Fern endpoint for request {'/'.join(groups + (child[0],))!r}")
                    continue
                endpoints[groups].remove(hit)
                items.append(("endpoint", locator(groups, hit[1])))
            elif sub := walk(child, groups + (folder,)):
                items.append(("package", locator(groups + (folder,)), sub))
        return items

    def insert(items, groups, method, depth=0):
        if depth == len(groups):
            items.append(("endpoint", locator(groups, method)))
            return
        loc = locator(groups[:depth + 1])
        pkg = next((i for i in items if i[0] == "package" and i[1] == loc), None)
        if pkg is None:
            pkg = ("package", loc, [])
            items.append(pkg)
        insert(pkg[2], groups, method, depth + 1)

    items = walk(tree, ())
    for groups, queue in endpoints.items():  # endpoints Postman didn't return: keep them under their folders, at the end
        for name, method, *_ in queue:
            warnings.append(f"{ns}: Fern endpoint {'/'.join(groups + (name,))!r} isn't in the Postman collection; appended")
            insert(items, groups, method)
    return items


def render(items, indent):
    lines = []
    for item in items:
        if item[0] == "endpoint":
            lines.append(f"{indent}- {q(item[1])}")
        else:
            lines.append(f"{indent}- {q(item[1])}:")
            lines += render(item[2], indent + "    ")
    return lines


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="exit 1 if fern/docs.yml would change")
    args = ap.parse_args()

    text = DOCS.read_text(encoding="utf-8")
    lines = text.splitlines()
    starts = [i for i, l in enumerate(lines) if l.startswith(SECTION_INDENT)]
    if not starts:
        sys.exit(f"no API Reference sections found in {DOCS}")
    end = starts[-1] + 1
    while end < len(lines) and (lines[end].startswith("        ") or not lines[end].strip()):
        end += 1
    while not lines[end - 1].strip():
        end -= 1

    sections = []
    for a, b in zip(starts, starts[1:] + [end]):
        block = lines[a:b]
        title = json.loads(block[0][len(SECTION_INDENT):]) if block[0][len(SECTION_INDENT):].startswith('"') \
            else block[0][len(SECTION_INDENT):].strip()
        summary = next((l.split(":", 1)[1].strip() for l in block if l.strip().startswith("summary:")), "")
        ns = next((block[i + 1].strip()[2:] for i, l in enumerate(block) if l.strip() == "referenced-packages:"), None)
        uid = UID_RE.search(summary)
        if not ns or not uid:
            sys.exit(f"section {title!r}: expected a summary named <collection-uid>-overview.mdx and referenced-packages")
        keep = []
        skipping = False
        for l in block:  # drop the old contents (a list nested deeper than the section keys)
            if l.startswith("        contents:"):
                skipping = True
                continue
            if skipping and (l.startswith("          ") or not l.strip()):
                continue
            skipping = False
            keep.append(l)
        keep = [l for l in keep if not l.startswith("        collapsed:")]
        keep.insert(1, "        collapsed: true")  # collections start collapsed
        sections.append({"title": title, "ns": ns, "uid": uid[1], "keep": keep})

    endpoints = spec_endpoints()
    with ThreadPoolExecutor(4) as ex:
        trees = list(ex.map(lambda s: postman_tree(s["uid"]), sections))

    warnings, out = [], []
    for s, tree in sorted(zip(sections, trees), key=lambda st: re.sub(r"^[^A-Za-z0-9]+", "", st[0]["title"]).casefold()):
        items = contents_for(s["ns"], tree, endpoints.pop(s["ns"], {}), warnings)
        out += s["keep"] + ["        contents:"] + render(items, "          ")
    for ns in endpoints:
        warnings.append(f"namespace {ns} has no section in docs.yml")

    head = [re.sub(r"^(    flattened:) true$", r"\1 false", l) for l in lines[:starts[0]]]
    new = "\n".join(head + out + lines[end:]) + "\n"
    for w in warnings:
        print("warning:", w, file=sys.stderr)
    if new == text:
        print("fern/docs.yml is already ordered")
        return
    if args.check:
        sys.exit("fern/docs.yml isn't ordered like Postman; run python scripts/order_nav.py")
    DOCS.write_text(new, encoding="utf-8", newline="\n")
    print(f"ordered {len(sections)} sections in fern/docs.yml")


if __name__ == "__main__":
    main()
