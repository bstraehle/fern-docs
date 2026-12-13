"""Order the API Reference navigation in fern/docs.yml like the Postman workspace.

Collections (one section each) are sorted A-Z as in the Postman sidebar. Inside each section,
folders and requests follow their order in the Postman collection. The collection order is read
from postman.com's public endpoint (no key needed), so this works for public collections only.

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
            if e.code != 429 or not delay:
                sys.exit(f"postman.com read failed ({e.code}) for {path}")
        except (urllib.error.URLError, TimeoutError) as e:
            if not delay:
                sys.exit(f"postman.com read failed for {path}: {e}")
        time.sleep(delay)


def postman_tree(uid):
    """[(folder_name, [children])] or [(None, request_name)] in Postman order."""
    data = proxy_get(f"/collection/{uid}?populate=true")
    folders = {f["id"]: f for f in data.get("folders") or []}
    requests = {r["id"]: r for r in data.get("requests") or []}

    def ordered(order, pool, parent):
        items = [pool[i] for i in order or [] if i in pool and pool[i].get("folder") == parent]
        seen = {x["id"] for x in items}
        return items + [x for x in pool.values() if x.get("folder") == parent and x["id"] not in seen]

    def walk(node, fid):
        out = [(f["name"], walk(f, f["id"])) for f in ordered(node.get("folders_order"), folders, fid)]
        return out + [(None, r["name"]) for r in ordered(node.get("order"), requests, fid)]

    return walk(data, None)


def spec_endpoints():
    """namespace -> {(folder names...): deque[(request name, method name)]} in spec order."""
    out = defaultdict(lambda: defaultdict(deque))
    spec = None
    for line in GENERATORS.read_text(encoding="utf-8").splitlines():
        if m := re.search(r"openapi:\s*(\S+\.json)", line):
            spec = (GENERATORS.parent / m[1]).resolve()
        elif (m := re.search(r"namespace:\s*(\S+)", line)) and spec:
            for path_item in json.loads(spec.read_text(encoding="utf-8"))["paths"].values():
                for op in path_item.values():
                    if isinstance(op, dict) and "x-fern-sdk-method-name" in op:
                        groups = tuple(op.get("x-fern-sdk-group-name") or ())
                        out[m[1]][groups].append((op.get("summary"), op["x-fern-sdk-method-name"]))
            spec = None
    return out


def contents_for(ns, tree, endpoints, warnings):
    def walk(nodes, groups):
        items = []
        for folder, child in nodes:
            if folder is None:
                queue = endpoints.get(groups, deque())
                hit = next((e for e in queue if e[0] == child), None) or                     next((e for e in queue if squash(e[0]) == squash(child)), None)
                if hit is None:
                    warnings.append(f"{ns}: no Fern endpoint for request {'/'.join(groups + (child,))!r}")
                    continue
                queue.remove(hit)
                items.append(("endpoint", ".".join([ns, *map(camel, groups), hit[1]])))
            else:
                sub = walk(child, groups + (folder,))
                if sub:
                    items.append(("package", ".".join([ns, *map(camel, groups + (folder,))]), sub))
        for name, method in endpoints.get(groups, ()):  # endpoints Postman didn't return: keep them, at the end
            warnings.append(f"{ns}: Fern endpoint {name!r} isn't in the Postman collection; appended")
            items.append(("endpoint", ".".join([ns, *map(camel, groups), method])))
        endpoints.pop(groups, None)
        return items

    items = walk(tree, ())
    for groups in list(endpoints):  # folders Postman didn't return
        warnings.append(f"{ns}: Fern folder {'/'.join(groups)!r} isn't in the Postman collection; appended")
        items += [("endpoint", ".".join([ns, *map(camel, groups), m])) for _, m in endpoints.pop(groups)]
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

    new = "\n".join(lines[:starts[0]] + out + lines[end:]) + "\n"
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
