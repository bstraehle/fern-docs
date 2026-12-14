"""Split the Postman-generated API into one Fern API per collection, with the right base URLs.

Fern's Postman import puts all collections into one API (one namespace per collection) and writes
the same workspace-wide `servers` list (87 URLs, IBM's first) into every spec, so every endpoint
defaults to https://iam.cloud.ibm.com (https://github.com/fern-api/fern/issues/18983). Changing
servers inside that single API makes Fern hang, so this gives each collection its own API folder
(fern/apis/<namespace>/). Each Postman request URL is resolved with its collection's variables
(e.g. {{baseUrl}}); the base URLs become named URLs of the API's environment in generators.yml,
and each operation picks its own with `x-fern-server-name` (plain operation `servers` are ignored).
The sidebar layout from order_nav.py is kept, now as one `api` entry per collection.

Run after order_nav.py, on a fresh checkout: the publish workflow does this right before
`fern generate --docs`. It rewrites fern/docs.yml, fern/specs and fern/apis in place, so don't
commit the result; to preview locally, run it in a scratch copy of the repo.

Standard library only.
"""
import json
import re
import shutil
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from order_nav import DOCS, GENERATORS, ROOT, SECTION_INDENT, UID_RE, proxy_get, squash, url_key

API_START = "  - api: "
VAR_RE = re.compile(r"\{\{([^{}]+)\}\}")
VERBS = {"get", "put", "post", "delete", "patch", "head", "options", "trace"}


def resolve(url, variables):
    for _ in range(5):  # variables may reference other variables
        new = VAR_RE.sub(lambda m: variables.get(m[1], m[0]), url)
        if new == url:
            break
        url = new
    return url


def postman_requests(uid):
    """[(folder names, request name, HTTP method, resolved URL)] for one collection."""
    data = proxy_get(f"/collection/{uid}?populate=true")
    variables = {v["key"]: v.get("value") or "" for v in data.get("variables") or [] if v.get("key") and v.get("value")}
    folders = {f["id"]: f for f in data.get("folders") or []}

    def path(fid):
        names = []
        while fid:
            names.append(folders[fid]["name"])
            fid = folders[fid].get("folder")
        return tuple(reversed(names))

    return [(path(r.get("folder")), r["name"], (r.get("method") or "").upper(), resolve(r.get("url") or "", variables))
            for r in data.get("requests") or []]


def pick(requests, groups, name, verb, path):
    hits = [r for r in requests if r[0] == groups and r[1] == name] or \
        [r for r in requests if r[0] == groups and squash(r[1]) == squash(name)]
    for narrow in (lambda r: r[2] == verb, lambda r: url_key(r[3]).endswith(url_key(path))):
        if len(hits) > 1:
            hits = [r for r in hits if narrow(r)] or hits
    return hits[0] if hits else None


def segments(path):
    """Path segments with parameters (:id, {id}, {{id}}) as wildcards."""
    return ["*" if re.fullmatch(r":\w+|\{\{[^{}]+\}\}|\{[^{}]+\}", seg) else seg.lower()
            for seg in path.strip("/").split("/") if seg]


def base_url(url, path, servers):
    """The request URL minus the spec path; else the longest known server URL it starts with."""
    url = url.split("?")[0].rstrip("/")
    head, _, rest = url.partition("://")
    parts, want = rest.split("/"), segments(path)
    tail = segments("/".join(parts[1:]))
    if head and want and len(tail) >= len(want) and all(
            a == b or "*" in (a, b) for a, b in zip(tail[len(tail) - len(want):], want)):
        return f"{head}://" + "/".join(parts[:len(parts) - len(want)])
    hits = [s for s in servers if url.lower() == s.lower().rstrip("/") or url.lower().startswith(s.lower().rstrip("/") + "/")]
    return max(hits, key=len) if hits else None


def template(base):
    """Postman variables without a value stay visible as {name}, e.g. https://{resource}.openai.azure.com."""
    return VAR_RE.sub(lambda m: "{" + re.sub(r"\W", "_", m[1]) + "}", base)


def spec_blocks():
    """namespace -> [generators.yml lines for each of its specs, without the namespace line]."""
    lines = GENERATORS.read_text(encoding="utf-8").splitlines()
    starts = [i for i, l in enumerate(lines) if l.lstrip().startswith("- openapi:")]
    out = {}
    for a, b in zip(starts, starts[1:] + [len(lines)]):
        block = [l for l in lines[a:b] if l.strip()]
        ns = next(l.split(":", 1)[1].strip() for l in block if l.strip().startswith("namespace:"))
        out.setdefault(ns, []).append([l for l in block if not l.strip().startswith("namespace:")])
    return out


def server_name(url):
    """Environment URL name, e.g. https://api.anthropic.com/v1 -> api_anthropic_com_v1."""
    return re.sub(r"\W+", "_", url.split("://", 1)[-1]).strip("_").lower() or "default"


def fix_collection(paths, requests):
    """Name each operation's server (x-fern-server-name); return {name: url}, most used first."""
    specs, used, urls = [], Counter(), {}
    for path in paths:
        spec = json.loads(path.read_text(encoding="utf-8"))
        known = [s["url"] for s in spec.get("servers") or [] if s.get("url")]
        for route, item in spec.get("paths", {}).items():
            for verb, op in item.items():
                if verb not in VERBS or not isinstance(op, dict):
                    continue
                req = pick(requests, tuple(op.get("x-fern-sdk-group-name") or ()), op.get("summary"), verb.upper(), route)
                if not req or req[3].startswith("{{"):  # no request, or a URL taken from an earlier response
                    continue
                base = base_url(req[3], route, known)
                if base:
                    url = template(base)
                    name = server_name(url)
                    urls[name] = url
                    op["x-fern-server-name"] = name
                    used[name] += 1
        specs.append((path, spec))
    envs = {name: urls[name] for name, _ in used.most_common()}
    for path, spec in specs:
        if envs:
            spec["servers"] = [{"url": u, "x-fern-server-name": n} for n, u in envs.items()]
        path.write_text(json.dumps(spec, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    return envs


def main():
    if not GENERATORS.exists():
        sys.exit(f"{GENERATORS} not found: already split? Run this on a fresh checkout.")
    lines = DOCS.read_text(encoding="utf-8").splitlines()
    api = next((i for i, l in enumerate(lines) if l.startswith(API_START)), None)
    starts = [i for i, l in enumerate(lines) if l.startswith(SECTION_INDENT)]
    if api is None or not starts:
        sys.exit(f"no API Reference with sections in {DOCS}")
    end = starts[-1] + 1
    while end < len(lines) and (lines[end].startswith("        ") or not lines[end].strip()):
        end += 1
    while not lines[end - 1].strip():
        end -= 1

    sections = []
    for a, b in zip(starts, starts[1:] + [end]):
        block = lines[a:b]
        get = lambda key: next((l.split(":", 1)[1].strip() for l in block if l.startswith(f"        {key}:")), None)
        ns = next(block[i + 1].strip()[2:] for i, l in enumerate(block) if l.strip() == "referenced-packages:")
        i = block.index("        contents:")
        contents = [re.sub(rf'^(\s*- )"{re.escape(ns)}\.', r'\1"', l) for l in block[i + 1:] if l.strip()]
        sections.append({"title": block[0][len(SECTION_INDENT):], "ns": ns, "slug": get("slug"),
                         "summary": get("summary"), "contents": contents})

    blocks = spec_blocks()
    specs_of = {ns: [(GENERATORS.parent / re.search(r"openapi:\s*(\S+)", b[0])[1]).resolve() for b in bl]
                for ns, bl in blocks.items()}
    uid_of = {ns: UID_RE.search(s["summary"] or "")[1] for s in sections for ns in [s["ns"]]}
    with ThreadPoolExecutor(4) as ex:
        requests = dict(zip(uid_of, ex.map(postman_requests, uid_of.values())))

    for s in sections:
        folder = ROOT / "apis" / s["ns"]
        folder.mkdir(parents=True, exist_ok=True)
        envs = fix_collection(specs_of[s["ns"]], requests[s["ns"]])
        body = ["api:"]
        if envs:  # one environment with named URLs; operations pick theirs with x-fern-server-name
            body += ["  default-environment: Production", f"  default-url: {next(iter(envs))}",
                     "  environments:", "    Production:", "      urls:"] + [f"        {n}: {json.dumps(u)}" for n, u in envs.items()]
        body += ["  specs:"] + [l for b in blocks[s["ns"]] for l in b]
        (folder / "generators.yml").write_text("\n".join(body) + "\n", encoding="utf-8", newline="\n")
        print(f"{s['ns']}: {len(specs_of[s['ns']])} specs, servers {', '.join(envs.values()) or '(unchanged)'}")
    shutil.rmtree(GENERATORS.parent)

    nav = ["  - section: API Reference", "    skip-slug: true", "    contents:"]
    for s in sections:
        nav += [f"      - api: {s['title']}", f"        api-name: {s['ns']}", f"        slug: {s['slug']}",
                f"        summary: {s['summary']}", "        layout:"] + s["contents"]
    DOCS.write_text("\n".join(lines[:api] + nav + lines[end:]) + "\n", encoding="utf-8", newline="\n")
    print(f"split {len(sections)} collections into separate APIs")


if __name__ == "__main__":
    main()
