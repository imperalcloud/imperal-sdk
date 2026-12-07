"""Code index: one code file -> its symbols, imports, references and contracts.

Moved from the Webbee Code client (webbee/intel/models.py, contracts.py, indexer.py,
2026-10-20) so the client and the Imperal kernel share ONE extractor
(spec: docs/superpowers/specs/2026-10-19-code-graph-everywhere-design.md, ipw-repo).
tree-sitter is imported lazily: install the ``code-index`` extra to parse code.
"""
from __future__ import annotations

import ast
import base64
import hashlib
import os
import fnmatch
import re
import dataclasses
from dataclasses import asdict, dataclass, field
from typing import Iterable

from imperal_sdk.secret_mask import SECRET_FILES


# ---- models (from webbee/intel/models.py) ----

@dataclass(frozen=True)
class Symbol:
    name: str
    kind: str            # "function" | "class" | "method" | "symbol"
    path: str            # workspace-relative
    start_line: int
    end_line: int
    signature: str = ""
    doc: str = ""        # its docstring / the comment above it (from scope_facts) -- search answers carry it


@dataclass
class FileIndex:
    path: str
    lang: str            # "python" | "typescript" | "javascript" | "other"
    symbols: list[Symbol] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)   # imported module/path strings
    refs: list[str] = field(default_factory=list)      # referenced identifier names (for the graph)
    content_hash: str = ""
    endpoints: list[dict] = field(default_factory=list)
    schemas: list[dict] = field(default_factory=list)
    kind: str = "code"   # code | config | document | data | mail | image (universal index, 2026-11-04)


@dataclass
class ProjectIndex:
    files: dict[str, FileIndex] = field(default_factory=dict)
    git_ref: str = ""


# The scope graph of one file version (a blob), built from that file alone (spec 4.6.1):
# what it defines, the names it brings in (with their aliases) and every qualified use.

@dataclass(frozen=True)
class Def:
    name: str
    qualname: str        # inside the file: Class.method, outer.inner
    kind: str            # function | class | method | variable | type
    start_line: int
    end_line: int
    signature: str = ""
    exported: bool = False
    doc: str = ""        # its docstring or the comment above it, first paragraph (``DOC_CHARS``) -- what it does,
                         # in the index without its body (owner 2026-11-04: the vault holds the index, never the code)


@dataclass(frozen=True)
class Binding:
    local_name: str      # the name as used in this file (the alias); "*" for a star import
    module: str          # the specifier as written (a.b, .svc, ./a, @/lib/x)
    imported: str | None  # the original name; None = the module itself
    kind: str            # import | reexport | star
    line: int


@dataclass(frozen=True)
class Ref:
    head: str            # first name of the chain (ss, self, this, User)
    chain: str           # the rest, dotted (cancel / client.send); "" for a bare name
    in_def: str | None   # qualname of the enclosing definition; None at module level
    kind: str            # call | read | type | inherit | decorate
    line: int


@dataclass(frozen=True)
class StringKey:
    domain: str          # activity | workflow | signal | query | route | event | queue | schema
    key: str             # dispatch_local_tool | GET /v1/memory/repos
    role: str            # provides | uses
    in_def: str | None
    line: int


@dataclass
class BlobFacts:
    lang: str
    lines: int
    defs: list[Def] = field(default_factory=list)
    bindings: list[Binding] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    strings: list[StringKey] = field(default_factory=list)
    doc: str = ""        # the file's own description: a module docstring or its header comment (``FILE_DOC_CHARS``)
    names: list[str] = field(default_factory=list)   # every distinct identifier and identifier-like string in the
                         # file (``NAMES_PER_FILE``): "is this name in the code" without the code (owner 2026-11-04)

    def to_dict(self) -> dict:
        return {"lang": self.lang, "lines": self.lines, "doc": self.doc, "names": list(self.names),
                "defs": [asdict(d) for d in self.defs], "bindings": [asdict(b) for b in self.bindings],
                "refs": [asdict(r) for r in self.refs], "strings": [asdict(s) for s in self.strings]}

    @classmethod
    def from_dict(cls, d: dict) -> "BlobFacts":
        return cls(lang=str(d.get("lang") or ""), lines=int(d.get("lines") or 0),
                   defs=[Def(**x) for x in d.get("defs") or []],
                   bindings=[Binding(**x) for x in d.get("bindings") or []],
                   refs=[Ref(**x) for x in d.get("refs") or []],
                   strings=[StringKey(**x) for x in d.get("strings") or []], doc=str(d.get("doc") or ""),
                   names=[str(x) for x in d.get("names") or []])


# ---- contracts (from webbee/intel/contracts.py) ----

"""Deterministic endpoint/schema evidence extraction.

This is deliberately a projection over source snapshots, not a second source
of truth. Every record carries file+line provenance and is rebuilt from the
content-addressed repository index. Unsupported syntax is simply absent; no
LLM inference is stored as fact.
"""


_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "options", "head"})


@dataclass(frozen=True)
class EndpointEvidence:
    method: str
    route: str
    handler: str
    path: str
    line: int
    schema_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class SchemaEvidence:
    name: str
    schema_kind: str
    path: str
    line: int
    fields: tuple[str, ...] = ()
    storage_name: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _name(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        left = _name(node.value)
        return f"{left}.{node.attr}" if left else node.attr
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    return ""


def _literal_string(node) -> str:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""


def _annotation_names(node) -> set[str]:
    if node is None:
        return set()
    names = set()
    for part in ast.walk(node):
        n = _name(part)
        if n and n.split(".")[-1][:1].isupper():
            names.add(n.split(".")[-1])
    return names


_ROUTER_CTORS = frozenset({"APIRouter", "Blueprint", "FastAPI", "Flask"})


def _router_prefixes(tree) -> dict:
    """``name -> prefix`` of the routers this module builds (``router = APIRouter(prefix="/api")``,
    ``Blueprint("x", __name__, url_prefix="/x")``): a route is the router's prefix + its path."""
    out = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) \
                and _name(node.value.func).split(".")[-1] in _ROUTER_CTORS:
            prefix = next((_literal_string(k.value) for k in node.value.keywords
                           if k.arg in ("prefix", "url_prefix")), "")
            for t in node.targets:
                if isinstance(t, ast.Name):
                    out[t.id] = prefix
    return out


def _route_of(prefixes: dict, owner: str, route: str) -> str:
    """The full route (the router's prefix + the path; a FastAPI router path may be "" under a
    prefix), or "" when it is not a route."""
    full = prefixes.get(owner, "") + route
    return full if full.startswith("/") else ""


def _methods_kw(call) -> list:
    for kw in call.keywords:
        if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
            return [m.lower() for m in (_literal_string(e) for e in kw.value.elts) if m]
    return []


def _endpoint_refs(fn, call) -> tuple:
    refs = set()
    if fn is not None:
        for arg in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs):
            refs.update(_annotation_names(arg.annotation))
        refs.update(_annotation_names(fn.returns))
    for kw in call.keywords:
        if kw.arg in {"response_model", "request_model", "model"}:
            refs.update(_annotation_names(kw.value))
    return tuple(sorted(refs))


def _known_route_decorator(dec: "ast.Call") -> bool:
    """@x.get / @x.route / @x.api_route: the frameworks' own route decorators (read below by their verb)."""
    return isinstance(dec.func, ast.Attribute) and (dec.func.attr.lower() in _HTTP_METHODS
                                                     or dec.func.attr.lower() in ("route", "api_route"))


def _decorator_path(dec: "ast.Call") -> str:
    """The URL path a decorator call declares: its first argument or path= / route= / rule=, when it starts with
    "/" ("" for any decorator that names no path -- @lru_cache(128), @retry("x"))."""
    cand = [dec.args[0]] if dec.args else []
    cand += [k.value for k in dec.keywords if k.arg in ("path", "route", "rule")]
    for c in cand:
        got = _literal_string(c)
        if isinstance(got, str) and got.startswith("/") and len(got) > 1 and " " not in got:
            return got
    return ""


def _method_kw(dec: "ast.Call") -> list:
    """method="POST" as one keyword (the plural methods=[...] is _methods_kw's)."""
    for k in dec.keywords:
        if k.arg == "method":
            got = _literal_string(k.value)
            return [got.lower()] if got else []
    return []


def _python_contracts(path: str, text: str):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return [], []
    prefixes = _router_prefixes(tree)
    funcs = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    endpoints, schemas = [], []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                and node.func.attr == "add_api_route" and len(node.args) >= 2:
            # router.add_api_route("/x", handler, methods=["GET"])
            owner, route = _name(node.func.value), _literal_string(node.args[0])
            full, handler = _route_of(prefixes, owner, route), _name(node.args[1])
            for method in (_methods_kw(node) or ["get"]):
                if full and method in _HTTP_METHODS:
                    endpoints.append(EndpointEvidence(method.upper(), full, handler.split(".")[-1], path,
                                                      node.lineno, _endpoint_refs(funcs.get(handler), node)))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if isinstance(dec, ast.Call) and not _known_route_decorator(dec):
                    # any other decorator that names a path is the project's own route declarer (live 2026-11-13:
                    # the gateway's @door("/v1/panel/redirect", methods=["GET"]) had no endpoint)
                    route = _decorator_path(dec)
                    if route:
                        for method in (_methods_kw(dec) or _method_kw(dec) or ["get"]):
                            if method in _HTTP_METHODS:
                                endpoints.append(EndpointEvidence(
                                    method.upper(), _route_of(prefixes, "", route), node.name, path,
                                    getattr(dec, "lineno", node.lineno), _endpoint_refs(node, dec)))
                    continue
                if not isinstance(dec, ast.Call) or not isinstance(dec.func, ast.Attribute):
                    continue
                verb = dec.func.attr.lower()
                route = _literal_string(dec.args[0]) if dec.args else ""
                full = _route_of(prefixes, _name(dec.func.value), route)
                # @router.get(...), and @app.route / @router.api_route(..., methods=[...])
                methods = [verb] if verb in _HTTP_METHODS else (
                    _methods_kw(dec) or ["get"] if verb in ("route", "api_route") else [])
                for method in methods:
                    if not full or method not in _HTTP_METHODS:
                        continue
                    endpoints.append(EndpointEvidence(
                        method.upper(), full, node.name, path,
                        getattr(dec, "lineno", node.lineno), _endpoint_refs(node, dec)))
        elif isinstance(node, ast.ClassDef):
            bases = {_name(b).split(".")[-1] for b in node.bases}
            is_model = bool(bases & {"BaseModel", "TypedDict", "Schema", "Serializer"})
            is_table = bool(bases & {"Base", "DeclarativeBase", "Model"})
            if not (is_model or is_table):
                continue
            fields, storage = set(), ""
            for stmt in node.body:
                if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    fields.add(stmt.target.id)
                elif isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            if target.id == "__tablename__":
                                storage = _literal_string(stmt.value)
                            elif isinstance(stmt.value, ast.Call):
                                call = _name(stmt.value.func).split(".")[-1]
                                if call in {"Column", "mapped_column", "Field"}:
                                    fields.add(target.id)
            schemas.append(SchemaEvidence(
                node.name, "table" if is_table else "model", path, node.lineno,
                tuple(sorted(fields)), storage))
    return endpoints, schemas


_TS_ENDPOINT = re.compile(
    r"(?m)\b(?:app|router|server)\s*\.\s*(get|post|put|patch|delete|options|head)"
    r"\s*\(\s*([\"'])(/[^\"']*)\2\s*,\s*([A-Za-z_$][\w$]*)"
)
_TS_SCHEMA = re.compile(
    r"(?ms)\b(?:export\s+)?(?:interface|type|class)\s+([A-Za-z_$][\w$]*)"
    r"(?:\s+extends[^\{=]{1,500})?\s*(?:\{|=\s*\{)([^}]{0,20000})\}"
)
_TS_FIELD = re.compile(r"(?m)^\s*([A-Za-z_$][\w$]*)\s*\??\s*:")


def _typescript_contracts(path: str, text: str):
    endpoints = [EndpointEvidence(
        m.group(1).upper(), m.group(3), m.group(4), path,
        text.count("\n", 0, m.start()) + 1)
        for m in _TS_ENDPOINT.finditer(text)]
    schemas = []
    for m in _TS_SCHEMA.finditer(text):
        schemas.append(SchemaEvidence(
            m.group(1), "model", path, text.count("\n", 0, m.start()) + 1,
            tuple(sorted(set(_TS_FIELD.findall(m.group(2)))))))
    return endpoints, schemas


_NEXT_HANDLER = re.compile(
    r"(?m)^\s*export\s+(?:async\s+)?(?:function\s+|const\s+)(GET|POST|PUT|PATCH|DELETE|OPTIONS|HEAD)\b")
_NEXT_APP_ROUTE = re.compile(r"(?:^|/)app/(.*?)/?route\.(?:ts|tsx|js|jsx|mjs)$")
_NEXT_PAGES_API = re.compile(r"(?:^|/)pages/(api(?:/.*?)?)(?:/index)?\.(?:ts|tsx|js|jsx)$")


def _next_route(segments: str) -> str:
    """A Next.js file route: route groups ``(x)`` and parallel slots ``@x`` vanish."""
    parts = [p for p in segments.split("/") if p and not (p.startswith("(") and p.endswith(")"))
             and not p.startswith("@")]
    return "/" + "/".join(parts)


def _next_contracts(path: str, text: str):
    """Next.js route handlers: ``app/**/route.ts`` exporting GET/POST/..., and ``pages/api/**``."""
    p = path.replace("\\", "/")
    m = _NEXT_APP_ROUTE.search(p)
    if m:
        route = _next_route(m.group(1))
        return [EndpointEvidence(h.group(1), route, h.group(1), path, text.count("\n", 0, h.start()) + 1)
                for h in _NEXT_HANDLER.finditer(text)]
    m = _NEXT_PAGES_API.search(p)
    if m and re.search(r"(?m)^\s*export\s+default\b", text):
        return [EndpointEvidence("ANY", _next_route(m.group(1)), "default", path, 1)]
    return []


def extract_contracts(path: str, text: str, lang: str):
    if lang == "python":
        return _python_contracts(path, text)
    if lang in {"typescript", "tsx", "javascript"}:
        endpoints, schemas = _typescript_contracts(path, text)
        return endpoints + _next_contracts(path, text), schemas
    return [], []


def match_contracts(repos: Iterable[dict]) -> list[dict]:
    """Build deterministic cross-repo links from exact contract identities.

    Endpoint route+method and schema names are intentionally exact. Semantic
    guesses belong in retrieval ranking, never in the evidence graph.
    """
    repos = sorted(repos, key=lambda r: r.get("repo_key", ""))
    out = []
    for i, left in enumerate(repos):
        for right in repos[i + 1:]:
            lk, rk = left.get("repo_key", ""), right.get("repo_key", "")
            le = {(x.method, x.route): x for x in left.get("endpoints", ())}
            re_ = {(x.method, x.route): x for x in right.get("endpoints", ())}
            for key in sorted(le.keys() & re_.keys()):
                out.append({"relation": "endpoint_identity", "source_repo": lk,
                            "target_repo": rk, "identity": f"{key[0]} {key[1]}"})
            # A schema contract can be declared as a concrete model/table OR
            # referenced by an endpoint annotation/response_model. Both are
            # deterministic source evidence; including references lets a
            # producer endpoint link to a consumer's shared DTO even when the
            # producer imports that DTO from another package.
            def schema_names(repo):
                names = {x.name for x in repo.get("schemas", ())}
                for endpoint in repo.get("endpoints", ()):
                    names.update(endpoint.schema_refs)
                return names

            for name in sorted(schema_names(left) & schema_names(right)):
                source, target = sorted((lk, rk))
                out.append({"relation": "schema_name_match", "source_repo": source,
                            "target_repo": target, "identity": name})
    return out


# ---- string keys (spec 4.6.2): links by string, recognised on the syntax tree ----
# activity / workflow / signal / query: Temporal's names; route: an HTTP route provided by a
# decorator, a router or a Next.js file and used by a client call with a literal path; event /
# queue: a publish / subscribe with a literal channel. Generalises the kernel's registry rule
# (``execute_activity("<name>"`` -> the workflow that schedules it) to every language rule here.

_ACTIVITY_USES = frozenset({"execute_activity", "execute_local_activity", "start_activity", "start_local_activity"})
_WORKFLOW_USES = frozenset({"start_workflow", "execute_workflow", "start_child_workflow", "execute_child_workflow"})
_EVENT_USES, _EVENT_PROVIDES = frozenset({"publish"}), frozenset({"subscribe", "psubscribe"})
_QUEUE_USES, _QUEUE_PROVIDES = frozenset({"lpush", "rpush", "xadd"}), frozenset({"blpop", "brpop"})
_SERVER_OBJECTS = frozenset({"app", "router", "server", "api_router", "bp", "blueprint"})
_PLACEHOLDER = re.compile(r"\{[^{}]*\}|\[[^\[\]]+\]|(?<=/):[A-Za-z_]\w*")


def route_key(method: str, route: str) -> str:
    """``METHOD /normalised/path`` -- one spelling of a route for its provider and its users:
    no scheme / host / query, placeholders (``{id}``, ``${x}``, ``[id]``, ``:id``) as ``{}``,
    no doubled or trailing slash."""
    p = str(route or "").strip()
    if "://" in p:
        p = "/" + p.split("://", 1)[1].partition("/")[2]
    p = p.split("?", 1)[0].split("#", 1)[0]
    p = _PLACEHOLDER.sub("{}", p)
    p = re.sub(r"/{2,}", "/", p)
    if len(p) > 1:
        p = p.rstrip("/")
    return f"{str(method or 'GET').upper()} {p or '/'}"


def _in_def(defs: list, line: int) -> str | None:
    """The innermost definition holding ``line`` (its qualname), None at module level."""
    best = None
    for d in defs or []:
        if d.start_line <= line <= d.end_line and (best is None or d.end_line - d.start_line
                                                    <= best.end_line - best.start_line):
            best = d
    return best.qualname if best else None


def _py_literal_path(node) -> str | None:
    """A literal path (``"/v1/x"``, ``f"/v1/x/{i}"`` -> ``/v1/x/{}``), else None."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        s = node.value
    elif isinstance(node, ast.JoinedStr):
        s = "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{}"
                    for v in node.values)
    else:
        return None
    return s if s.startswith("/") and len(s) > 1 or "://" in s else None


def _python_string_keys(path: str, text: str, defs: list) -> list:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    out: list = []
    decorator_calls: set = set()

    def add(domain, key, role, line, in_def=None):
        if key:
            out.append(StringKey(domain, str(key), role, in_def if in_def is not None else _in_def(defs, line), line))

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            for dec in node.decorator_list:
                call = dec if isinstance(dec, ast.Call) else None
                if call is not None:
                    decorator_calls.add(id(call))
                fn = _name(call.func if call is not None else dec)
                owner, _, verb = fn.rpartition(".")
                named = next((_literal_string(k.value) for k in (call.keywords if call is not None else [])
                              if k.arg == "name"), "")
                domain = ({("activity", "defn"): "activity", ("workflow", "defn"): "workflow",
                           ("workflow", "signal"): "signal", ("workflow", "query"): "query"}
                          .get((owner.rsplit(".", 1)[-1], verb)))
                if domain:
                    add(domain, named or node.name, "provides", getattr(dec, "lineno", node.lineno),
                        _in_def(defs, node.lineno))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or id(node) in decorator_calls:
            continue
        fn = _name(node.func)
        last = fn.rsplit(".", 1)[-1]
        first = node.args[0] if node.args else None
        lit = _literal_string(first) if first is not None else ""
        if last in _ACTIVITY_USES and lit:
            add("activity", lit, "uses", node.lineno)
        elif last in _WORKFLOW_USES and lit:
            add("workflow", lit, "uses", node.lineno)
        elif last == "signal" and isinstance(node.func, ast.Attribute) and lit:
            add("signal", lit, "uses", node.lineno)
        elif last in _EVENT_USES | _EVENT_PROVIDES and lit:
            add("event", lit, "uses" if last in _EVENT_USES else "provides", node.lineno)
        elif last in _QUEUE_USES | _QUEUE_PROVIDES and lit:
            add("queue", lit, "uses" if last in _QUEUE_USES else "provides", node.lineno)
        elif isinstance(node.func, ast.Attribute) and last in _HTTP_METHODS and first is not None \
                and last != "add_api_route":
            route = _py_literal_path(first)
            if route:
                add("route", route_key(last, route), "uses", node.lineno)
        elif isinstance(node.func, ast.Attribute) and last == "request" and len(node.args) >= 2 \
                and _literal_string(node.args[0]).lower() in _HTTP_METHODS:
            route = _py_literal_path(node.args[1])
            if route:
                add("route", route_key(_literal_string(node.args[0]), route), "uses", node.lineno)
    endpoints, _schemas = _python_contracts(path, text)
    for e in endpoints:
        add("route", route_key(e.method, e.route), "provides", e.line, _in_def(defs, e.line) or e.handler)
    return out


def _ts_text(src: bytes, node) -> str:
    return src[node.start_byte:node.end_byte].decode("utf-8", "replace")


def _ts_literal_path(src: bytes, node) -> str | None:
    """A literal string / template (``${x}`` -> ``{}``) that is a path or a URL, else None."""
    if node is None:
        return None
    if node.type == "string":
        s = "".join(_ts_text(src, c) for c in node.children if c.type == "string_fragment")
    elif node.type == "template_string":
        s = "".join(_ts_text(src, c) if c.type == "string_fragment" else "{}"
                    for c in node.children if c.type in ("string_fragment", "template_substitution"))
    else:
        return None
    return s if s.startswith("/") and len(s) > 1 or "://" in s else None


def _ts_literal(src: bytes, node) -> str:
    if node is None or node.type != "string":
        return ""
    return "".join(_ts_text(src, c) for c in node.children if c.type == "string_fragment")


def _ts_string_keys(path: str, text: str, tree, src: bytes, defs: list) -> list:
    out: list = []

    def add(domain, key, role, line, in_def=None):
        if key:
            out.append(StringKey(domain, str(key), role, in_def if in_def is not None else _in_def(defs, line), line))

    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.type != "call_expression":
            continue
        fn = node.child_by_field_name("function")
        args = node.child_by_field_name("arguments")
        argv = [c for c in (args.named_children if args is not None else []) if c.type != "comment"]
        if fn is None or not argv:
            continue
        line = node.start_point[0] + 1
        if fn.type == "identifier":
            name, obj = _ts_text(src, fn), ""
        elif fn.type == "member_expression":
            prop = fn.child_by_field_name("property")
            o = fn.child_by_field_name("object")
            name, obj = (_ts_text(src, prop) if prop is not None else ""), (_ts_text(src, o) if o is not None else "")
        else:
            continue
        if name == "fetch":
            route = _ts_literal_path(src, argv[0])
            method = "GET"
            if route and len(argv) > 1 and argv[1].type == "object":
                for pair in argv[1].named_children:
                    k = pair.child_by_field_name("key") if pair.type == "pair" else None
                    if k is not None and _ts_text(src, k).strip("'\"") == "method":
                        method = _ts_literal(src, pair.child_by_field_name("value")) or method
            if route:
                add("route", route_key(method, route), "uses", line)
        elif fn.type == "member_expression" and name in _HTTP_METHODS:
            route = _ts_literal_path(src, argv[0])
            # app.get("/x", handler) / router.post(...) define a route (the endpoint rules); a client calls
            if route and not (obj.rsplit(".", 1)[-1] in _SERVER_OBJECTS and len(argv) > 1):
                add("route", route_key(name, route), "uses", line)
        elif name in _EVENT_USES | _EVENT_PROVIDES and _ts_literal(src, argv[0]):
            add("event", _ts_literal(src, argv[0]), "uses" if name in _EVENT_USES else "provides", line)
    endpoints, _schemas = extract_contracts(path, text, "typescript")
    for e in endpoints:
        add("route", route_key(e.method, e.route), "provides", e.line, _in_def(defs, e.line))
    return out


def string_keys(lang: str, tree, text: str, defs: list, path: str = "") -> list[StringKey]:
    """Every string-keyed link the file provides or uses (``StringKey`` rows). ``tree`` is the
    file's tree-sitter tree (TS/JS rules walk it); Python's rules read its ``ast``."""
    if lang == "python":
        return _python_string_keys(path, text, defs) + _schema_keys(lang, path, text, defs)
    if lang in ("typescript", "tsx", "javascript") and tree is not None:
        return _ts_string_keys(path, text, tree, text.encode("utf-8", "replace"), defs) \
            + _schema_keys(lang, path, text, defs)
    return []


def _schema_keys(lang: str, path: str, text: str, defs: list) -> list:
    """The contract evidence (``extract_contracts``) as string keys of domain ``schema``: a model /
    table provides its name; an endpoint uses the schemas it references, under its handler -- what
    the account graph's ``schema`` nodes and ``endpoint_schema_ref`` edges are built from."""
    try:
        endpoints, schemas = extract_contracts(path, text, lang)
    except Exception:
        return []
    out = [StringKey("schema", s.name, "provides", _in_def(defs, s.line), s.line) for s in schemas]
    for e in endpoints:
        handler = next((d.qualname for d in defs or [] if d.name == e.handler), None) or _in_def(defs, e.line)
        out += [StringKey("schema", name, "uses", handler, e.line) for name in e.schema_refs]
    return out


# ---- indexer (from webbee/intel/indexer.py; the language table of the kernel's code_outline) ----

# ONE language table for the client and the kernel: .tsx is TSX (JSX parses), .mjs / .cjs are JavaScript.
LANG_BY_EXT = {".py": "python", ".pyi": "python", ".ts": "typescript", ".tsx": "tsx", ".mts": "typescript",
               ".cts": "typescript", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
               ".cjs": "javascript"}
# single-file components: their <script> blocks are TS/JS, their template uses components (``sfc_facts``)
SFC_EXT = (".vue", ".svelte", ".astro")

# tree-sitter Language handles are lazy-loaded + cached (import cost is real).
_LANG_CACHE: dict = {}


def language(lang: str):
    """The tree-sitter Language of ``lang`` (``tsx`` uses the TSX grammar), or None when the
    parser is not installed (the ``code-index`` extra) or the language is not one it knows."""
    if lang in _LANG_CACHE:
        return _LANG_CACHE[lang]
    try:
        from tree_sitter import Language
        if lang == "python":
            import tree_sitter_python as ts_py
            obj = Language(ts_py.language())
        elif lang in ("typescript", "tsx"):
            import tree_sitter_typescript as ts_ts
            obj = Language(ts_ts.language_tsx() if lang == "tsx" else ts_ts.language_typescript())
        elif lang == "javascript":
            import tree_sitter_javascript as ts_js
            obj = Language(ts_js.language())
        else:
            # every other language through one grammar pack (the ``universal-index`` extra), universal index phase 2
            import tree_sitter_language_pack as tslp
            obj = tslp.get_language(lang)
    except Exception:
        obj = None
    _LANG_CACHE[lang] = obj
    return obj


_get_language = language          # the client imported the private name


# Minimal per-language node-type -> symbol-kind maps (clean-room; NOT the AGPL
# package's queries). We walk the tree once and pick definition nodes; this is
# syntax-level extraction, exactly what tree-sitter guarantees.
DEF_NODES = {
    "python": {"function_definition": "function", "class_definition": "class"},
    "typescript": {"function_declaration": "function", "class_declaration": "class", "method_definition": "method",
                   "interface_declaration": "class", "type_alias_declaration": "type", "enum_declaration": "class"},
    "javascript": {"function_declaration": "function", "class_declaration": "class", "method_definition": "method"},
}
DEF_NODES["tsx"] = DEF_NODES["typescript"]
# universal index phase 2: the definitions of the grammar pack's languages (node types read off each grammar)
DEF_NODES.update({
    "kotlin": {"class_declaration": "class", "object_declaration": "class", "function_declaration": "function"},
    "java": {"class_declaration": "class", "interface_declaration": "class", "enum_declaration": "class",
             "record_declaration": "class", "method_declaration": "method", "constructor_declaration": "method"},
    "go": {"function_declaration": "function", "method_declaration": "method", "type_spec": "type"},
    "rust": {"function_item": "function", "struct_item": "class", "enum_item": "class", "trait_item": "class",
             "mod_item": "class"},
    "swift": {"class_declaration": "class", "protocol_declaration": "class", "function_declaration": "function"},
    "csharp": {"class_declaration": "class", "interface_declaration": "class", "struct_declaration": "class",
               "enum_declaration": "class", "record_declaration": "class", "method_declaration": "method"},
    "ruby": {"class": "class", "module": "class", "method": "method", "singleton_method": "method"},
    "php": {"class_declaration": "class", "interface_declaration": "class", "function_definition": "function",
            "method_declaration": "method"},
    "dart": {"class_definition": "class", "function_signature": "function", "method_signature": "method"},
    "scala": {"class_definition": "class", "object_definition": "class", "trait_definition": "class",
              "function_definition": "function"},
    "c": {"function_definition": "function", "struct_specifier": "class"},
    "cpp": {"function_definition": "function", "class_specifier": "class", "struct_specifier": "class"},
    "lua": {"function_declaration": "function"},
    "bash": {"function_definition": "function"},
})
_DEF_NODES = DEF_NODES


def _lang_for(path: str) -> str:
    ext = os.path.splitext(path)[1].lower()
    if ext in LANG_BY_EXT:
        return LANG_BY_EXT[ext]          # the vault's languages: unchanged
    from imperal_sdk.universal.kinds import CODE_LANGS, CODE_NAMES
    name = os.path.basename(path).lower()
    return CODE_LANGS.get(ext) or CODE_NAMES.get(name) or ("dockerfile" if name.startswith("dockerfile.") else "other")


# ---- what any source may index (spec 4.2: one list, enforced by every source, refused by the vault) ----

# 3 (2026-11-04): a blob is sent without its text -- facts with descriptions (``Def.doc``, ``BlobFacts.doc``), its
# line hashes and size; a config as its parsed keys. The vault asks every version of an older extractor again, so the
# text it held is replaced by the index (owner 2026-11-04: the vault holds the index, never the code)
EXTRACTOR_VERSION = "6"
# 4 (2026-11-06): Go, Rust, Java, Kotlin, C#, PHP, Ruby carry imports and references (``code_langs``); TS/JS default
# exports, CommonJS exports, dynamic import(); Vue / Svelte / Astro components -- every older blob is asked again
# 5 (2026-11-13): a function held by a const inside a function (an arrow handler in a React component) is a
# definition with its doc; a bare route decorator (@door("/x")) declares an endpoint
# 6 (2026-11-15): a version's line count is line_count (`wc -l` plus a last line without a newline) -- versions
# 1-5 said one line more for every file ending with a newline (field test 2026-11-14 Н3)
MAX_FILE_BYTES = 10 * 1024 * 1024     # one file in the code index (Cloud OS: shared vault, many users)
MAX_REPO_FILES = 20_000
INDEXABLE_EXT = (".py", ".pyi", ".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte",
                 ".astro", ".go", ".rs", ".java", ".kt", ".kts", ".cs", ".php", ".rb")
# the resolution configs (read and stored parsed); setup.py is code to execute -- never read
CONFIG_NAMES = ("pyproject.toml", "setup.cfg", "jsconfig.json", "package.json", "go.mod", "cargo.toml")
_TSCONFIG = re.compile(r"^tsconfig(?:\.[\w.-]+)?\.json$")
# what no source indexes: every secret file (imperal_sdk.secret_mask, the one owner) and a repository's own .git
SKIP_PATTERNS = SECRET_FILES + (".git/",)
# the client's ``service.skipped_dir`` (every dotted directory, dependency caches) and the kernel's
# vendored-tree filter (``marathon_graph_feed._VENDOR``) merged: never the project's own code
SKIP_DIRS = frozenset({"node_modules", "site-packages", "dist-packages", "__pycache__", "venv", "virtualenv",
                       "dist", "build", "out", "coverage", "vendor", "third_party", "bower_components",
                       "AppData", "Library", "secrets"})


def normalise_text(raw: bytes) -> str | None:
    """The text of a file as every source hashes and parses it: UTF-8 (with or without BOM) or
    UTF-16 LE/BE with a BOM, CRLF / CR -> LF. None for anything else (binary, skipped)."""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    raw = bytes(raw)
    try:
        if raw.startswith(b"\xef\xbb\xbf"):
            text = raw[3:].decode("utf-8")
        elif raw.startswith(b"\xff\xfe"):
            text = raw[2:].decode("utf-16-le")
        elif raw.startswith(b"\xfe\xff"):
            text = raw[2:].decode("utf-16-be")
        else:
            text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "\x00" in text:
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


def text_lines(text: str) -> list:
    """A text's lines as `wc -l` and an editor see them -- the one definition every tool uses (outline, read_symbol,
    read_file, the index's facts and line hashes): a last line without a newline is a line, a final newline opens
    none, a Unicode line separator is no line break. CRLF is one break (normalise_text gives LF; a raw CRLF keeps its
    "\r" on the line)."""
    text = str(text or "")
    parts = text.split("\n")
    return parts[:-1] if parts and parts[-1] == "" else parts


def _braces(glob: str) -> list:
    """``src/{a,b}/*.py`` -> ``src/a/*.py``, ``src/b/*.py`` (nested braces too; an unmatched brace stays literal)."""
    depth, start = 0, -1
    for i, c in enumerate(glob):
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}" and depth:
            depth -= 1
            if depth == 0:
                parts, d, cur = [], 0, ""
                for ch in glob[start + 1:i]:
                    if ch == "," and d == 0:
                        parts.append(cur)
                        cur = ""
                        continue
                    d += (ch == "{") - (ch == "}")
                    cur += ch
                parts.append(cur)
                return [x for part in parts for x in _braces(glob[:start] + part + glob[i + 1:])]
    return [glob]


def path_matches(path: str, glob: str) -> bool:
    """Does a repository path match a path glob as every tool reads it -- the one rule (gate 2026-11-15: five copies over
    fnmatch, which knows no ``{a,b}`` and lets ``src/**/*.py`` miss ``src/a.py``). ``{a,b}`` alternatives; ``**/`` any
    depth, none included; ``*`` and ``?`` as fnmatch (``*.py`` matches at any depth); case-blind like the vault."""
    p = str(path or "").replace("\\", "/").lower()
    p = p[2:] if p.startswith("./") else p
    for alt in _braces(str(glob or "").replace("\\", "/").lower()):
        alt = alt[2:] if alt.startswith("./") else alt
        forms = {alt}
        while any("**/" in f for f in forms):
            forms = {g for f in forms for g in ((f.replace("**/", "", 1), f.replace("**/", "*/", 1)) if "**/" in f else (f,))}
        if any(fnmatch.fnmatchcase(p, f) or fnmatch.fnmatchcase(p, "*/" + f) for f in forms if f):
            return True
    return False


def line_count(text: str) -> int:
    """How many lines ``text_lines`` sees (0 for an empty text)."""
    return len(text_lines(text))


def blob_hash(text: str) -> str:
    """A file version's id: SHA-256 of its normalised text."""
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


_DRIVE = re.compile(r"^/?([A-Za-z]):(?=/|$)")


def _slashes(path: str) -> str:
    """Forward slashes, one leading ``/`` before a drive (``C:\\x`` and ``/C:/x`` -> ``/C:/x``),
    no doubled slashes, no ``.`` parts, ``..`` resolved."""
    import posixpath
    p = str(path or "").replace("\\", "/")
    m = _DRIVE.match(p)
    drive = ""
    if m:
        drive, p = f"/{m.group(1).upper()}:", p[m.end():] or "/"
    absolute = p.startswith("/") or bool(drive)
    p = posixpath.normpath(p) if p else ""
    if p in (".", ""):
        p = "/" if absolute else ""
    if absolute and not p.startswith("/"):
        p = "/" + p
    return (drive + p).rstrip("/") if drive else (p if p == "/" else p.rstrip("/"))


def canonical_path(path: str, root: str, windows: bool = False) -> str:
    """One spelling of a file path: forward slashes, relative to ``root`` (a Windows drive path
    as SFTP reports it -- ``/C:/...`` -- or as Windows writes it, ``C:\\...``), the file's own
    case kept. On a Windows repo the root is matched case-blind; the vault matches any spelling
    of a path case-blind when no exact path exists (owner, 2026-10-20: any form, any system)."""
    p, r = _slashes(path), _slashes(root)
    if r and r != "/":
        same = (p.lower() == r.lower()) if windows else p == r
        under = (p.lower().startswith(r.lower() + "/")) if windows else p.startswith(r + "/")
        if same:
            return ""
        if under:
            return p[len(r) + 1:]
    elif r == "/" and p.startswith("/"):
        return p[1:]
    return p


def indexable(rel_path: str) -> str | None:
    """``"code"``, ``"config"`` (a resolution config) or None (never read: secrets, setup.py, a
    dependency / build / dotted tree, anything that is not code)."""
    import fnmatch
    parts = [x for x in _slashes(rel_path).split("/") if x]
    if not parts or (parts and _DRIVE.match(parts[0])):
        parts = parts[1:] if parts else parts
    if not parts:
        return None
    dirs, name = parts[:-1], parts[-1]
    for d in dirs:
        if d.startswith(".") or d in SKIP_DIRS or d.startswith("Program Files"):
            return None
    low = name.lower()
    if any(fnmatch.fnmatchcase(low, pat) for pat in SECRET_FILES if not pat.endswith("/")):
        return None
    if low == "setup.py":
        return None
    if low in CONFIG_NAMES or _TSCONFIG.match(low):
        return "config"
    return "code" if os.path.splitext(low)[1] in INDEXABLE_EXT else None


def excluded_code_path(rel_path: str) -> bool:
    """True when ``rel_path`` is a code or resolution-config file in an indexable directory that
    ``indexable()`` skips because of its filename (``SECRET_FILES`` or ``setup.py``) -- reported so
    callers know why those source files are absent from the code map without listing binaries or .env."""
    if indexable(rel_path) is not None:
        return False
    parts = [x for x in _slashes(rel_path).split("/") if x]
    if not parts or (parts and _DRIVE.match(parts[0])):
        parts = parts[1:] if parts else parts
    if not parts:
        return False
    dirs, name = parts[:-1], parts[-1]
    for d in dirs:
        if d.startswith(".") or d in SKIP_DIRS or d.startswith("Program Files"):
            return False
    low = name.lower()
    if low == "setup.py":
        return True
    if low in CONFIG_NAMES or _TSCONFIG.match(low):
        return True
    return os.path.splitext(low)[1] in INDEXABLE_EXT


# ---- resolution configs: the ONE reader (the vault's stores/repos.py carries a literal copy) ----

def strip_jsonc(text: str) -> str:
    """JSON with comments (tsconfig, jsconfig) as plain JSON: ``//`` and ``/* */`` comments and trailing
    commas removed OUTSIDE strings only. ``"@/*"`` or ``"**/*.ts"`` is text, never a comment (live 2026-11-03:
    a regex stripper read imperal.io's tsconfig from ``"@/*"`` to ``"**/*.ts"`` as one comment, the JSON
    broke, ``paths`` was lost and every ``@/`` import fell out of the vault graph)."""
    n = len(text)

    def skip(i: int) -> int:
        """The index past whitespace and comments from ``i`` (outside strings)."""
        while i < n:
            if text[i] in " \t\r\n":
                i += 1
            elif text.startswith("//", i):
                j = text.find("\n", i)
                i = n if j < 0 else j
            elif text.startswith("/*", i):
                j = text.find("*/", i + 2)
                i = n if j < 0 else j + 2
            else:
                break
        return i

    out: list = []
    i = 0
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i) or text.startswith("/*", i):
            i = skip(i)
            out.append(" ")
        elif c == "," and skip(i + 1) < n and text[skip(i + 1)] in "}]":
            i += 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def parse_jsonc(text: str) -> dict:
    """A JSON-with-comments object, or ``{}`` when it is not one."""
    import json
    try:
        data = json.loads(strip_jsonc(text))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def parse_config(path: str, text: str) -> tuple:
    """``(kind, data)`` of a resolution config: tsconfig / jsconfig (JSON with comments), pyproject.toml,
    setup.cfg, package.json. What the linker needs, nothing else."""
    import posixpath
    name = posixpath.basename(_slashes(path)).lower()
    if name == "pyproject.toml":
        try:
            import tomllib
            data = tomllib.loads(text)
        except Exception:
            data = {}
        st = (data.get("tool") or {}).get("setuptools") or {}
        find = (st.get("packages") or {}).get("find") if isinstance(st.get("packages"), dict) else None
        return "pyproject", {"where": list((find or {}).get("where") or []),
                             "package_dir": dict(st.get("package-dir") or {}),
                             "name": str((data.get("project") or {}).get("name") or "")}
    if name == "setup.cfg":
        import configparser
        cp = configparser.ConfigParser()
        try:
            cp.read_string(text)
            raw = cp.get("options", "package_dir", fallback="")
        except Exception:
            raw = ""
        pdir = {}
        for line in raw.replace(";", "\n").splitlines():
            k, sep, v = line.partition("=")
            if sep:
                pdir[k.strip()] = v.strip()
        return "setup_cfg", {"package_dir": pdir}
    data = parse_jsonc(text)
    if name == "package.json":
        return "package_json", {"name": str(data.get("name") or ""), "main": str(data.get("main") or "")}
    co = data.get("compilerOptions") or {}
    return ("jsconfig" if name == "jsconfig.json" else "tsconfig"), {
        "baseUrl": str(co.get("baseUrl") or ""),
        "paths": {str(k): [str(x) for x in v or []] for k, v in (co.get("paths") or {}).items() if isinstance(v, list)}}


# ---- the scope graph of one file (spec 4.6.1): defs, bindings with aliases, reference chains ----

_CHAIN_PARTS = 6
_PY_BUILTINS = frozenset(dir(__import__("builtins"))) - {"self", "cls"}
_JS_GLOBALS = frozenset({
    "console", "window", "document", "globalThis", "Math", "JSON", "Object", "Array", "Promise", "String",
    "Number", "Boolean", "Date", "Error", "TypeError", "Symbol", "Map", "Set", "WeakMap", "WeakSet", "RegExp",
    "parseInt", "parseFloat", "isNaN", "setTimeout", "clearTimeout", "setInterval", "clearInterval", "require",
    "module", "exports", "process", "undefined", "NaN", "Infinity", "fetch", "URL", "URLSearchParams",
    "Response", "Request", "Headers", "Buffer", "Intl", "Reflect", "Proxy", "BigInt", "arguments", "super",
    "Record", "Partial", "Required", "Readonly", "Pick", "Omit", "ReturnType", "Parameters", "Awaited",
    "Exclude", "Extract", "NonNullable", "InstanceType", "Uint8Array", "ArrayBuffer", "AbortController",
    "localStorage", "sessionStorage", "navigator", "location", "history", "crypto", "TextEncoder", "TextDecoder",
    "structuredClone", "queueMicrotask", "requestAnimationFrame", "Event", "CustomEvent", "FormData", "Blob",
})


_TYPE_LEAVES = frozenset({"type_identifier", "identifier", "name", "constant"})
_TYPE_PATHS = frozenset({"nested_type_identifier", "qualified_type", "scoped_type_identifier", "qualified_name",
                         "scoped_identifier", "nested_identifier"})
_TYPE_NEVER = frozenset({"type_arguments", "type_parameters", "type_projection", "type_argument_list",
                         "predefined_type", "primitive_type", "integral_type", "floating_point_type", "void_type",
                         "boolean_type", "array_type", "tuple_type", "function_type", "union_type", "literal_type"})
_IDENT_SHAPE = re.compile(r"^[A-Za-z_$][\w$]*$")


def _type_chain(src: bytes, node, depth: int = 0) -> list | None:
    """The named type a declaration carries (``Repo``, ``db.Conn``, ``Map<K, V>`` -> ``Map``, ``*Server`` ->
    ``Server``, ``Repo?`` -> ``Repo``) as a chain, or None (a primitive, a union, an array, a function type)."""
    if node is None or depth > 6 or node.type in _TYPE_NEVER:
        return None
    t = node.type
    if t in _TYPE_LEAVES or t in _TYPE_PATHS:
        txt = src[node.start_byte:node.end_byte].decode("utf-8", "replace")
        parts = [x for x in re.split(r"(?:\.|::|\\)+", txt) if x]
        return parts if parts and all(_IDENT_SHAPE.match(x) for x in parts) else None
    if t == "user_type":                        # kotlin: a.b.C
        parts = [src[c.start_byte:c.end_byte].decode("utf-8", "replace") for c in node.named_children
                 if c.type == "type_identifier"]
        return parts or None
    for c in node.named_children:
        got = _type_chain(src, c, depth + 1)
        if got:
            return got
    return None


def _retype(parts: list, in_def, typed: dict, fields: dict, local: set, implicit: bool) -> list:
    """A chain on a typed local / parameter / field, as a chain on its type: ``s.load`` with ``s = new Store()`` ->
    ``Store.load``; ``this.svc.run`` with ``svc: Svc`` -> ``Svc.run``; with ``implicit`` (Java, C#, Kotlin) a bare
    field ``repo.save`` too. Untyped chains stay as they are."""
    if not in_def or len(parts) < 2:
        return parts
    q = in_def.split(".")
    if parts[0] in ("self", "this", "cls"):
        if len(parts) >= 3:
            for k in range(len(q) - 1, 0, -1):
                f = fields.get(".".join(q[:k]))
                if f and parts[1] in f:
                    return f[parts[1]] + parts[2:]
        return parts
    if parts[0] in local:
        for k in range(len(q), 0, -1):
            t = typed.get(".".join(q[:k]))
            if t and parts[0] in t:
                return t[parts[0]] + parts[1:]
        return parts
    if implicit:
        for k in range(len(q) - 1, 0, -1):
            f = fields.get(".".join(q[:k]))
            if f and parts[0] in f:
                return f[parts[0]] + parts[1:]
    return parts


class _Scope:
    """What one walk collects: the file's defs, bindings and refs, and the locals of each def."""

    def __init__(self, src: bytes):
        self.src = src
        self.defs: list = []
        self.bindings: list = []
        self.refs: list = []
        self._seen: set = set()
        self.typed: dict = {}       # def qualname -> {local: type chain}
        self.fields: dict = {}      # class qualname -> {field: type chain}

    def text(self, node) -> str:
        return self.src[node.start_byte:node.end_byte].decode("utf-8", "replace")

    def ref(self, parts: list, in_def, kind: str, line: int, local: set) -> None:
        if parts and (self.typed or self.fields):
            parts = _retype(parts, in_def, self.typed, self.fields, local, False)
        if not parts or (parts[0] in local and parts[0] not in ("self", "cls")):
            return
        r = Ref(parts[0], ".".join(parts[1:_CHAIN_PARTS]), in_def, kind, line)
        if r not in self._seen:
            self._seen.add(r)
            self.refs.append(r)


def _line_of(node) -> int:
    return node.start_point[0] + 1


def _first_line(text: str, n: int = 200) -> str:
    return " ".join(text.split("\n", 1)[0].split())[:n]


# Python ------------------------------------------------------------------------------------------

def _py_chain(sc: _Scope, node) -> list | None:
    if node.type == "identifier":
        return [sc.text(node)]
    if node.type == "attribute":
        left = _py_chain(sc, node.child_by_field_name("object"))
        attr = node.child_by_field_name("attribute")
        return left + [sc.text(attr)] if left is not None and attr is not None else None
    return None


def _py_targets(sc: _Scope, node, out: set) -> None:
    """The plain names an assignment / loop / with / except target binds."""
    if node is None:
        return
    if node.type == "identifier":
        out.add(sc.text(node))
    elif node.type in ("pattern_list", "tuple_pattern", "list_pattern", "list_splat_pattern", "tuple", "list",
                       "as_pattern_target"):
        for c in node.named_children:
            _py_targets(sc, c, out)


def _py_locals(sc: _Scope, fn) -> set:
    """The names a function binds itself (parameters, assignments, loop / with / except targets) --
    a use of one of them is not a reference to the outside."""
    out: set = set()
    params = fn.child_by_field_name("parameters")
    for p in (params.named_children if params is not None else []):
        if p.type == "identifier":
            out.add(sc.text(p))
        else:
            n = p.child_by_field_name("name")
            if n is not None and n.type == "identifier":
                out.add(sc.text(n))
            for c in p.named_children:
                if c.type == "identifier" and p.type in ("typed_parameter", "list_splat_pattern",
                                                         "dictionary_splat_pattern"):
                    out.add(sc.text(c))
                    break
    stack = list((fn.child_by_field_name("body") or fn).children)
    while stack:
        n = stack.pop()
        if n.type in ("function_definition", "class_definition", "lambda"):
            continue
        if n.type in ("assignment", "augmented_assignment"):
            _py_targets(sc, n.child_by_field_name("left"), out)
        elif n.type in ("for_statement", "for_in_clause"):
            _py_targets(sc, n.child_by_field_name("left"), out)
        elif n.type == "as_pattern":
            _py_targets(sc, n.child_by_field_name("alias"), out)
        elif n.type in ("global_statement", "nonlocal_statement"):
            for c in n.named_children:
                out.discard(sc.text(c))
        stack.extend(n.children)
    return out


def _py_all(sc: _Scope, root) -> set | None:
    for st in root.named_children:
        node = st.named_children[0] if st.type == "expression_statement" and st.named_children else None
        if node is not None and node.type == "assignment":
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            if left is not None and sc.text(left) == "__all__" and right is not None:
                return {sc.text(s).strip("'\"") for s in right.named_children if s.type == "string"}
    return None


def _py_import(sc: _Scope, node, is_init: bool) -> None:
    line = _line_of(node)
    if node.type == "import_statement":
        for c in node.named_children:
            if c.type == "aliased_import":
                mod, alias = c.child_by_field_name("name"), c.child_by_field_name("alias")
                sc.bindings.append(Binding(sc.text(alias), sc.text(mod), None, "import", line))
            elif c.type == "dotted_name":
                m = sc.text(c)
                sc.bindings.append(Binding(m.split(".", 1)[0], m.split(".", 1)[0] if "." in m else m, None,
                                           "import", line))
        return
    mod_node = node.child_by_field_name("module_name")
    module = sc.text(mod_node).replace(" ", "") if mod_node is not None else ""
    if module == "__future__":
        return
    kind = "reexport" if is_init else "import"
    for c in node.named_children:
        if c.type == "wildcard_import":
            sc.bindings.append(Binding("*", module, None, "star", line))
    for c in node.children_by_field_name("name"):
        if c.type == "aliased_import":
            name, alias = c.child_by_field_name("name"), c.child_by_field_name("alias")
            sc.bindings.append(Binding(sc.text(alias), module, sc.text(name), kind, line))
        elif c.type == "dotted_name":
            sc.bindings.append(Binding(sc.text(c), module, sc.text(c), kind, line))


def _py_walk(sc: _Scope, node, scope: list, ctx: str, local: set, exported_names, is_init: bool) -> None:
    t = node.type
    in_def = scope[-1][0] if scope else None
    if t in ("import_statement", "import_from_statement"):
        _py_import(sc, node, is_init)
        return
    if t == "future_import_statement":
        return
    if t == "decorated_definition":
        definition = node.child_by_field_name("definition")
        for c in node.children:
            if c.type == "decorator":
                for e in c.named_children:
                    _py_walk(sc, e, scope, "decorate", local, exported_names, is_init)
        if definition is not None:
            _py_def(sc, definition, node, scope, local, exported_names, is_init)
        return
    if t in ("function_definition", "class_definition"):
        _py_def(sc, node, node, scope, local, exported_names, is_init)
        return
    if t == "call":
        fn = node.child_by_field_name("function")
        chain = _py_chain(sc, fn) if fn is not None else None
        if chain:
            sc.ref(chain, in_def, "decorate" if ctx == "decorate" else "call", _line_of(node), local)
        elif fn is not None:
            _py_walk(sc, fn, scope, ctx, local, exported_names, is_init)
        args = node.child_by_field_name("arguments")
        if args is not None:
            _py_walk(sc, args, scope, "read" if ctx != "inherit" else ctx, local, exported_names, is_init)
        return
    if t in ("identifier", "attribute"):
        chain = _py_chain(sc, node)
        if chain:
            kind = ctx if ctx in ("decorate", "inherit", "type") else "read"
            sc.ref(chain, in_def, kind, _line_of(node), local)
            return
    if t == "type":
        for c in node.named_children:
            _py_walk(sc, c, scope, "type", local, exported_names, is_init)
        return
    if t == "keyword_argument":
        value = node.child_by_field_name("value")
        if value is not None:
            _py_walk(sc, value, scope, ctx, local, exported_names, is_init)
        return
    if t in ("assignment", "augmented_assignment"):
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        typ = node.child_by_field_name("type")
        if not scope and left is not None and left.type == "identifier" and t == "assignment":
            name = sc.text(left)
            if name != "__all__":
                exp = (name in exported_names) if exported_names is not None else not name.startswith("_")
                sc.defs.append(Def(name, name, "variable", _line_of(node), node.end_point[0] + 1,
                                   _first_line(sc.text(node)), exp))
        elif left is not None and left.type in ("attribute", "subscript"):
            _py_walk(sc, left, scope, ctx, local, exported_names, is_init)
        for part in (typ, right):
            if part is not None:
                _py_walk(sc, part, scope, "type" if part is typ else ctx, local, exported_names, is_init)
        return
    if t in ("parameters", "lambda_parameters"):
        for p in node.named_children:
            for f in ("type", "value"):
                v = p.child_by_field_name(f)
                if v is not None:
                    _py_walk(sc, v, scope, "type" if f == "type" else "read", local, exported_names, is_init)
        return
    if t == "string":
        for c in node.named_children:
            if c.type == "interpolation":
                _py_walk(sc, c, scope, ctx, local, exported_names, is_init)
        return
    for c in node.children:
        _py_walk(sc, c, scope, ctx, local, exported_names, is_init)


def _py_type(sc: _Scope, node) -> list | None:
    """A Python annotation as a chain: ``Repo``, ``db.Conn``, ``Optional[Repo]`` / ``Repo | None`` -> the class;
    a builtin generic (``list[X]``, ``dict``) or anything else -> None."""
    if node is None:
        return None
    if node.type == "type" and node.named_children:
        node = node.named_children[0]
    if node.type in ("identifier", "attribute"):
        parts = sc.text(node).replace(" ", "").split(".")
        return parts if all(_IDENT_SHAPE.match(x) for x in parts) and parts[-1] not in _PY_BUILTINS else None
    if node.type == "binary_operator":                       # X | None
        for side in ("left", "right"):
            got = _py_type(sc, node.child_by_field_name(side))
            if got and got != ["None"]:
                return got
        return None
    if node.type in ("subscript", "generic_type"):          # Optional[X], Annotated[X, ...]
        head = node.child_by_field_name("value") or (node.named_children[0] if node.named_children else None)
        if head is not None and sc.text(head).rsplit(".", 1)[-1] in ("Optional", "Annotated"):
            inner = [c for c in node.named_children if c is not None and c.start_byte != head.start_byte]
            if inner and inner[0].type == "type_parameter":
                inner = list(inner[0].named_children)
            return _py_type(sc, inner[0]) if inner else None
        return None
    if node.type == "string":                                # a forward reference: 'Repo'
        body = "".join(sc.text(c) for c in node.named_children if c.type == "string_content").strip()
        parts = body.split(".")
        return parts if body and all(_IDENT_SHAPE.match(x) for x in parts) else None
    return None


def _py_value_type(sc: _Scope, value) -> list | None:
    """``Repo(...)`` / ``db.Conn(...)`` -> the class (a capitalized callee); ``make_repo(...)`` -> ``[make_repo, "()"]``
    (the value its declared return type names -- resolved through its ``returns`` binding)."""
    if value is None:
        return None
    if value.type == "await" and value.named_children:
        value = value.named_children[0]
    if value.type != "call":
        return None
    fn = value.child_by_field_name("function")
    chain = _py_chain(sc, fn) if fn is not None else None
    if not chain or chain[0] in _PY_BUILTINS:
        return None
    return chain if chain[-1][:1].isupper() else chain + ["()"]


def _py_typed(sc: _Scope, fn) -> dict:
    """``{local: type chain}`` of a Python function: annotated parameters, ``x: T = ...``, ``x = T(...)``,
    ``x = make()`` (through make's return annotation)."""
    out: dict = {}
    params = fn.child_by_field_name("parameters")
    for p in (params.named_children if params is not None else []):
        if p.type in ("typed_parameter", "typed_default_parameter"):
            n = p.child_by_field_name("name") or next((c for c in p.named_children if c.type == "identifier"), None)
            ch = _py_type(sc, p.child_by_field_name("type"))
            if n is not None and ch:
                out[sc.text(n)] = ch
    stack = list((fn.child_by_field_name("body") or fn).children)
    while stack:
        n = stack.pop()
        if n.type in ("function_definition", "class_definition", "lambda"):
            continue
        if n.type == "assignment":
            left = n.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                ch = _py_type(sc, n.child_by_field_name("type")) or _py_value_type(sc, n.child_by_field_name("right"))
                if ch:
                    out[sc.text(left)] = ch
        stack.extend(n.children)
    return out


def _py_fields(sc: _Scope, cls) -> dict:
    """``{attribute: type chain}`` of a Python class: annotated class attributes (dataclasses, pydantic) and
    ``self.x = T(...)`` / ``self.x: T`` / ``self.x = param`` (a typed parameter) in its methods."""
    out: dict = {}
    body = cls.child_by_field_name("body")
    for st in (body.named_children if body is not None else []):
        expr = st.named_children[0] if st.type == "expression_statement" and st.named_children else st
        if expr.type == "assignment":
            left = expr.child_by_field_name("left")
            ch = _py_type(sc, expr.child_by_field_name("type")) or _py_value_type(sc, expr.child_by_field_name("right"))
            if left is not None and left.type == "identifier" and ch:
                out[sc.text(left)] = ch
        fn = st.child_by_field_name("definition") if st.type == "decorated_definition" else st
        if fn is None or fn.type != "function_definition":
            continue
        params = _py_typed(sc, fn)
        stack = list((fn.child_by_field_name("body") or fn).children)
        while stack:
            n = stack.pop()
            if n.type in ("function_definition", "class_definition", "lambda"):
                continue
            if n.type == "assignment":
                left = n.child_by_field_name("left")
                if left is not None and left.type == "attribute" and sc.text(left).startswith("self."):
                    attr = sc.text(left)[5:]
                    right = n.child_by_field_name("right")
                    ch = (_py_type(sc, n.child_by_field_name("type")) or _py_value_type(sc, right)
                          or (params.get(sc.text(right)) if right is not None and right.type == "identifier" else None))
                    if ch and "." not in attr:
                        out.setdefault(attr, ch)
            stack.extend(n.children)
    return out


def _py_def(sc: _Scope, node, outer, scope: list, local: set, exported_names, is_init: bool) -> None:
    name_node = node.child_by_field_name("name")
    if name_node is None:
        return
    name = sc.text(name_node)
    parent = scope[-1] if scope else None
    is_class = node.type == "class_definition"
    kind = "class" if is_class else ("method" if parent and parent[1] == "class" else "function")
    qual = f"{parent[0]}.{name}" if parent else name
    if parent is None:
        exp = (name in exported_names) if exported_names is not None else not name.startswith("_")
    else:
        exp = bool(parent[2]) and parent[1] == "class" and not name.startswith("_")
    sc.defs.append(Def(name, qual, kind, _line_of(outer), node.end_point[0] + 1,
                       _first_line(sc.text(node)), exp))
    if is_class:
        fields = _py_fields(sc, node)
        if fields:
            sc.fields[qual] = fields
    else:
        typed = _py_typed(sc, node)
        if typed:
            sc.typed[qual] = typed
        rch = _py_type(sc, node.child_by_field_name("return_type"))
        if rch:
            sc.bindings.append(Binding(qual + "()", "", ".".join(rch), "returns", _line_of(outer)))
    inner = (qual, "class" if is_class else "function", exp)
    sup = node.child_by_field_name("superclasses")
    if sup is not None:
        for c in sup.named_children:
            _py_walk(sc, c, scope, "inherit", local, exported_names, is_init)
    for f, ctx in (("parameters", "read"), ("return_type", "type")):
        part = node.child_by_field_name(f)
        if part is not None:
            _py_walk(sc, part, scope, ctx, local, exported_names, is_init)
    body = node.child_by_field_name("body")
    if body is not None:
        mine = local if is_class else _py_locals(sc, node)
        _py_walk(sc, body, scope + [inner], "read", mine, exported_names, is_init)


# TypeScript / JavaScript -------------------------------------------------------------------------

_TS_DEFS = {"function_declaration": "function", "generator_function_declaration": "function",
            "class_declaration": "class", "abstract_class_declaration": "class", "method_definition": "method",
            "interface_declaration": "type", "type_alias_declaration": "type", "enum_declaration": "type"}
_TS_FUNCTION_VALUES = frozenset({"arrow_function", "function_expression", "function", "generator_function"})


def _ts_chain(sc: _Scope, node) -> list | None:
    if node.type in ("identifier", "this", "type_identifier", "shorthand_property_identifier"):
        return [sc.text(node)]
    if node.type in ("member_expression", "nested_type_identifier", "nested_identifier"):
        obj = node.child_by_field_name("object") or node.child_by_field_name("module") or \
            (node.named_children[0] if node.named_children else None)
        prop = node.child_by_field_name("property") or node.child_by_field_name("name") or \
            (node.named_children[-1] if len(node.named_children) > 1 else None)
        left = _ts_chain(sc, obj) if obj is not None else None
        if left is None or prop is None or prop.type == "private_property_identifier":
            return None
        return left + [sc.text(prop)]
    return None


def _ts_string(sc: _Scope, node) -> str:
    return "".join(sc.text(c) for c in node.children if c.type == "string_fragment") if node is not None else ""


def _ts_typed(sc: _Scope, fn) -> dict:
    """``{local: type chain}`` of a function: typed parameters, ``const x: T``, ``const x = new T()``."""
    out: dict = {}
    stack = list(fn.children)
    while stack:
        n = stack.pop()
        if n.type in ("required_parameter", "optional_parameter"):
            pat = n.child_by_field_name("pattern")
            ch = _type_chain(sc.src, n.child_by_field_name("type"))
            if pat is not None and pat.type == "identifier" and ch:
                out[sc.text(pat)] = ch
        elif n.type == "variable_declarator":
            name = n.child_by_field_name("name")
            ch = _type_chain(sc.src, n.child_by_field_name("type"))
            value = n.child_by_field_name("value")
            if value is not None and value.type == "await_expression" and value.named_children:
                value = value.named_children[0]
            if not ch and value is not None and value.type == "new_expression":
                ctor = value.child_by_field_name("constructor")
                ch = _ts_chain(sc, ctor) if ctor is not None else None
            if not ch and value is not None and value.type == "call_expression" \
                    and not _ts_module_value(sc, value):
                fnode = value.child_by_field_name("function")
                callee = _ts_chain(sc, fnode) if fnode is not None else None
                ch = callee + ["()"] if callee and callee[0] not in _JS_GLOBALS else None
            if name is not None and name.type == "identifier" and ch:
                out[sc.text(name)] = ch
        if n.type in _TS_DEFS and n is not fn:
            continue
        stack.extend(n.children)
    return out


def _ts_fields(sc: _Scope, cls) -> dict:
    """``{field: type chain}`` of a class: typed fields, ``x = new T()`` fields, constructor parameter properties
    (``constructor(private svc: Svc)`` -- the dependency-injection form)."""
    out: dict = {}
    body = cls.child_by_field_name("body")
    for m in (body.named_children if body is not None else []):
        if m.type in ("public_field_definition", "field_definition"):
            name = m.child_by_field_name("name") or m.child_by_field_name("property")
            ch = _type_chain(sc.src, m.child_by_field_name("type"))
            value = m.child_by_field_name("value")
            if not ch and value is not None and value.type == "new_expression":
                ctor = value.child_by_field_name("constructor")
                ch = _ts_chain(sc, ctor) if ctor is not None else None
            if name is not None and ch:
                out[sc.text(name)] = ch
        elif m.type == "method_definition":
            name = m.child_by_field_name("name")
            if name is None or sc.text(name) != "constructor":
                continue
            params = m.child_by_field_name("parameters")
            for prm in (params.named_children if params is not None else []):
                if prm.type in ("required_parameter", "optional_parameter") and any(
                        c.type in ("accessibility_modifier", "readonly", "override_modifier") or sc.text(c) == "readonly"
                        for c in prm.children):
                    pat = prm.child_by_field_name("pattern")
                    ch = _type_chain(sc.src, prm.child_by_field_name("type"))
                    if pat is not None and ch:
                        out[sc.text(pat)] = ch
    return out


def _ts_module_value(sc: _Scope, value) -> bool:
    """``require("./x")`` / ``await import("./x")``: the declarator binds a module (``_ts_require``)."""
    if value is not None and value.type == "await_expression" and value.named_children:
        value = value.named_children[0]
    if value is None or value.type != "call_expression":
        return False
    fn = value.child_by_field_name("function")
    return fn is not None and sc.text(fn) in ("require", "import")


def _ts_locals(sc: _Scope, fn) -> set:
    out: set = set()
    stack = list(fn.children)
    while stack:
        n = stack.pop()
        if n.type in ("required_parameter", "optional_parameter"):
            pat = n.child_by_field_name("pattern")
            if pat is not None and pat.type == "identifier":
                out.add(sc.text(pat))
        elif n.type == "formal_parameters":
            for c in n.named_children:
                if c.type == "identifier":
                    out.add(sc.text(c))
        elif n.type == "variable_declarator" and not _ts_module_value(sc, n.child_by_field_name("value")):
            name = n.child_by_field_name("name")
            if name is not None and name.type == "identifier":
                out.add(sc.text(name))
        elif n.type in ("for_in_statement",):
            left = n.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                out.add(sc.text(left))
        elif n.type == "catch_clause":
            p = n.child_by_field_name("parameter")
            if p is not None and p.type == "identifier":
                out.add(sc.text(p))
        if n.type in _TS_DEFS and n is not fn:
            continue
        stack.extend(n.children)
    return out


def _ts_import(sc: _Scope, node) -> None:
    src_node = node.child_by_field_name("source")
    module = _ts_string(sc, src_node)
    line = _line_of(node)
    if node.type == "import_statement":
        for clause in (c for c in node.named_children if c.type == "import_clause"):
            for c in clause.named_children:
                if c.type == "identifier":
                    sc.bindings.append(Binding(sc.text(c), module, "default", "import", line))
                elif c.type == "namespace_import":
                    ident = next((x for x in c.named_children if x.type == "identifier"), None)
                    if ident is not None:
                        sc.bindings.append(Binding(sc.text(ident), module, None, "import", line))
                elif c.type == "named_imports":
                    for spec in (x for x in c.named_children if x.type == "import_specifier"):
                        name, alias = spec.child_by_field_name("name"), spec.child_by_field_name("alias")
                        if name is not None:
                            sc.bindings.append(Binding(sc.text(alias or name), module, sc.text(name), "import", line))
        return
    # export ... from "<module>"
    clause = next((c for c in node.named_children if c.type == "export_clause"), None)
    ns = next((c for c in node.named_children if c.type == "namespace_export"), None)
    if clause is not None:
        for spec in (x for x in clause.named_children if x.type == "export_specifier"):
            name, alias = spec.child_by_field_name("name"), spec.child_by_field_name("alias")
            if name is not None:
                sc.bindings.append(Binding(sc.text(alias or name), module, sc.text(name), "reexport", line))
    elif ns is not None:
        ident = next((x for x in ns.named_children if x.type in ("identifier", "string")), None)
        sc.bindings.append(Binding(sc.text(ident) if ident is not None else "*", module, None, "reexport", line))
    else:
        sc.bindings.append(Binding("*", module, None, "star", line))


def _ts_require(sc: _Scope, decl) -> bool:
    """``const x = require("./a")`` / ``const {a: b, c} = require("./a")``: bindings like an import."""
    value = decl.child_by_field_name("value")
    if value is not None and value.type == "await_expression" and value.named_children:
        value = value.named_children[0]              # ``const m = await import("./x")``
    if value is None or value.type != "call_expression":
        return False
    fn, args = value.child_by_field_name("function"), value.child_by_field_name("arguments")
    if fn is None or sc.text(fn) not in ("require", "import") or args is None or not args.named_children \
            or args.named_children[0].type != "string":
        return False
    module, line = _ts_string(sc, args.named_children[0]), _line_of(decl)
    name = decl.child_by_field_name("name")
    if name is not None and name.type == "identifier":
        sc.bindings.append(Binding(sc.text(name), module, None, "import", line))
    elif name is not None and name.type == "object_pattern":
        for p in name.named_children:
            if p.type == "shorthand_property_identifier_pattern":
                sc.bindings.append(Binding(sc.text(p), module, sc.text(p), "import", line))
            elif p.type == "pair_pattern":
                k, v = p.child_by_field_name("key"), p.child_by_field_name("value")
                if k is not None and v is not None and v.type == "identifier":
                    sc.bindings.append(Binding(sc.text(v), module, sc.text(k), "import", line))
    return True


def _ts_cjs_export(sc: _Scope, assign, named_exports: set) -> bool:
    """CommonJS exports: ``exports.x = ...`` / ``module.exports.x = ...`` define ``x``; ``module.exports = {a, b: fn}``
    defines its function members; ``module.exports = X`` is the default export."""
    left, right = assign.child_by_field_name("left"), assign.child_by_field_name("right")
    if left is None or right is None:
        return False
    target = sc.text(left).replace(" ", "")
    line = _line_of(assign)
    name = ""
    if target.startswith("exports.") and target.count(".") == 1:
        name = target.split(".", 1)[1]
    elif target.startswith("module.exports.") and target.count(".") == 2:
        name = target.rsplit(".", 1)[1]
    elif target == "module.exports":
        if right.type == "identifier":
            sc.bindings.append(Binding("default", "", sc.text(right), "default", line))
            return True
        if right.type == "object":
            for p in right.named_children:
                if p.type == "shorthand_property_identifier":
                    named_exports.add(sc.text(p))
                    continue
                if p.type == "method_definition":
                    k, v = p.child_by_field_name("name"), p
                elif p.type == "pair":
                    k, v = p.child_by_field_name("key"), p.child_by_field_name("value")
                else:
                    continue
                if k is None or v is None:
                    continue
                if p.type == "method_definition" or v.type in _TS_FUNCTION_VALUES:
                    _ts_define(sc, sc.text(k), v, _line_of(p))
                else:
                    _ts_walk(sc, v, [], "read", set(), False, named_exports)
            return True
        named = right.child_by_field_name("name") if right.type in _TS_FUNCTION_VALUES | {"class"} else None
        if named is not None:
            sc.bindings.append(Binding("default", "", sc.text(named), "default", line))
            _ts_define(sc, sc.text(named), right, line)
            return True
        return False
    if not name or not name.replace("$", "_").isidentifier():
        return False
    if right.type in _TS_FUNCTION_VALUES or right.type == "class":
        _ts_define(sc, name, right, line)
    elif right.type == "identifier":
        named_exports.add(sc.text(right))
        if sc.text(right) != name:
            sc.bindings.append(Binding(name, "", sc.text(right), "default", line))
    else:
        sc.defs.append(Def(name, name, "variable", line, assign.end_point[0] + 1, _first_line(sc.text(assign)), True))
        _ts_walk(sc, right, [], "read", set(), False, named_exports)
    return True


def _ts_define(sc: _Scope, name: str, value, line: int) -> None:
    kind = "class" if value.type == "class" else "function"
    sc.defs.append(Def(name, name, kind, line, value.end_point[0] + 1, _first_line(sc.text(value)), True))
    for c in value.children:
        _ts_walk(sc, c, [(name, kind, True)], "read", _ts_locals(sc, value), False, set())


def _ts_walk(sc: _Scope, node, scope: list, ctx: str, local: set, exported: bool, named_exports: set) -> None:
    t = node.type
    in_def = scope[-1][0] if scope else None
    if t == "import_statement":
        _ts_import(sc, node)
        return
    if t == "export_statement":
        if node.child_by_field_name("source") is not None:
            _ts_import(sc, node)
            return
        if any(c.type == "default" for c in node.children) and not scope:
            value = node.child_by_field_name("value")
            decl = node.child_by_field_name("declaration")
            named = decl.child_by_field_name("name") if decl is not None else None
            if value is not None and value.type == "identifier":
                sc.bindings.append(Binding("default", "", sc.text(value), "default", _line_of(node)))
            elif named is not None:
                sc.bindings.append(Binding("default", "", sc.text(named), "default", _line_of(node)))
        for c in node.named_children:
            if c.type == "export_clause":
                for spec in (x for x in c.named_children if x.type == "export_specifier"):
                    n = spec.child_by_field_name("name")
                    if n is not None:
                        named_exports.add(sc.text(n))
                        a = spec.child_by_field_name("alias")
                        if a is not None and sc.text(a) == "default":
                            sc.bindings.append(Binding("default", "", sc.text(n), "default", _line_of(spec)))
            elif c.type == "identifier" and node.child_by_field_name("value") is not None:
                named_exports.add(sc.text(c))
            elif c.type == "decorator":
                for e in c.named_children:
                    _ts_walk(sc, e, scope, "decorate", local, False, named_exports)
            else:
                _ts_walk(sc, c, scope, ctx, local, True, named_exports)
        return
    if t in _TS_DEFS:
        name_node = node.child_by_field_name("name")
        if name_node is None:
            for c in node.children:
                _ts_walk(sc, c, scope, ctx, local, exported, named_exports)
            return
        name = sc.text(name_node)
        parent = scope[-1] if scope else None
        kind = _TS_DEFS[t]
        qual = f"{parent[0]}.{name}" if parent else name
        exp = exported if parent is None else (bool(parent[2]) and parent[1] == "class")
        sc.defs.append(Def(name, qual, kind, _line_of(node), node.end_point[0] + 1, _first_line(sc.text(node)), exp))
        rch = _type_chain(sc.src, node.child_by_field_name("return_type")) if kind in ("function", "method") else None
        if rch:
            sc.bindings.append(Binding(qual + "()", "", ".".join(rch), "returns", _line_of(node)))
        inner = (qual, "class" if kind == "class" else "function", exp)
        mine = local | (_ts_locals(sc, node) if kind in ("function", "method") else set())
        if kind in ("function", "method"):
            typed = _ts_typed(sc, node)
            if typed:
                sc.typed[qual] = typed
        elif kind == "class":
            fields = _ts_fields(sc, node)
            if fields:
                sc.fields[qual] = fields
        for c in node.children:
            if c.type in ("class_heritage", "extends_clause", "implements_clause", "extends_type_clause"):
                _ts_walk(sc, c, scope, "inherit", local, False, named_exports)
            elif c.type == "decorator":
                for e in c.named_children:
                    _ts_walk(sc, e, scope, "decorate", local, False, named_exports)
            elif not (name_node.start_byte == c.start_byte and name_node.end_byte == c.end_byte):
                _ts_walk(sc, c, scope + [inner], ctx if c.type != "type_annotation" else "type", mine, False,
                         named_exports)
        return
    if t in ("lexical_declaration", "variable_declaration"):
        for decl in (c for c in node.named_children if c.type == "variable_declarator"):
            if _ts_require(sc, decl):
                continue
            name, value = decl.child_by_field_name("name"), decl.child_by_field_name("value")
            typ = decl.child_by_field_name("type")
            fn_value = value is not None and value.type in _TS_FUNCTION_VALUES
            # a function held by a const INSIDE a function is a definition too (live 2026-11-13: completeSignIn and
            # handleLogin inside a React component were never found by search_code, outline saw them)
            if name is not None and name.type == "identifier" and (not scope or scope[-1][1] == "class" or fn_value):
                if not scope or fn_value:
                    nm = sc.text(name)
                    parent = scope[-1] if scope else None
                    qual = f"{parent[0]}.{nm}" if parent else nm
                    sc.defs.append(Def(nm, qual, "function" if fn_value else "variable", _line_of(decl),
                                       decl.end_point[0] + 1, _first_line(sc.text(decl)), exported and not scope))
                    if fn_value:
                        mine = local | _ts_locals(sc, value)
                        typed = _ts_typed(sc, value)
                        if typed:
                            sc.typed[qual] = typed
                        _ts_walk(sc, value, scope + [(qual, "function", exported)], "read", mine, False, named_exports)
                        continue
            if typ is not None:
                _ts_walk(sc, typ, scope, "type", local, False, named_exports)
            if value is not None:
                _ts_walk(sc, value, scope, "read", local, False, named_exports)
        return
    if t == "public_field_definition" and scope and scope[-1][1] == "class":
        name, value = node.child_by_field_name("name"), node.child_by_field_name("value")
        if name is not None and value is not None and value.type in _TS_FUNCTION_VALUES:
            qual = f"{scope[-1][0]}.{sc.text(name)}"
            sc.defs.append(Def(sc.text(name), qual, "method", _line_of(node), node.end_point[0] + 1,
                               _first_line(sc.text(node)), bool(scope[-1][2])))
            _ts_walk(sc, value, scope + [(qual, "function", False)], "read", local | _ts_locals(sc, value), False,
                     named_exports)
            return
    if t in ("call_expression", "new_expression"):
        fn = node.child_by_field_name("function") or node.child_by_field_name("constructor")
        chain = _ts_chain(sc, fn) if fn is not None else None
        if chain and chain[0] not in _JS_GLOBALS:
            sc.ref(chain, in_def, "decorate" if ctx == "decorate" else "call", _line_of(node), local)
        elif fn is not None and not chain:
            _ts_walk(sc, fn, scope, ctx, local, False, named_exports)
        for c in node.children:
            if c.type in ("arguments", "type_arguments", "template_string"):
                _ts_walk(sc, c, scope, "read" if ctx != "inherit" else ctx, local, False, named_exports)
        return
    if t in ("identifier", "this", "member_expression", "type_identifier", "nested_type_identifier",
             "nested_identifier", "shorthand_property_identifier"):
        chain = _ts_chain(sc, node)
        if chain:
            if chain[0] not in _JS_GLOBALS:
                kind = ctx if ctx in ("decorate", "inherit", "type") else (
                    "type" if t in ("type_identifier", "nested_type_identifier") else "read")
                sc.ref(chain, in_def, kind, _line_of(node), local)
            return
    if t in ("type_annotation", "type_arguments", "type_parameters"):
        for c in node.named_children:
            _ts_walk(sc, c, scope, "type", local, False, named_exports)
        return
    if t in ("jsx_opening_element", "jsx_self_closing_element"):
        name = node.child_by_field_name("name")
        chain = _ts_chain(sc, name) if name is not None else None
        if chain and chain[0][:1].isupper():
            sc.ref(chain, in_def, "call", _line_of(node), local)
        for c in node.named_children:
            if name is None or c.start_byte != name.start_byte:
                _ts_walk(sc, c, scope, ctx, local, False, named_exports)
        return
    if t in ("pair",):
        value = node.child_by_field_name("value")
        if value is not None:
            _ts_walk(sc, value, scope, ctx, local, False, named_exports)
        return
    if t == "expression_statement" and not scope and node.named_children \
            and node.named_children[0].type == "assignment_expression" \
            and _ts_cjs_export(sc, node.named_children[0], named_exports):
        return
    if t in ("property_identifier", "string", "comment", "jsx_text", "regex", "number", "jsx_closing_element"):
        return
    for c in node.children:
        _ts_walk(sc, c, scope, ctx, local, False, named_exports)


# ---- the index without the code: descriptions, line hashes, config keys (owner 2026-11-04) ----

DOC_CHARS = 300             # one definition's description
FILE_DOC_CHARS = 500        # the file's description
_COMMENT_MARKS = ("///", "//!", "//", "#", "--", ";;")
_LICENSE_WORDS = ("copyright", "licensed under", "license", "spdx-license", "all rights reserved")


def _doc_text(parts: list, cap: int) -> str:
    """The first paragraph of a description, whitespace collapsed, at most ``cap`` characters."""
    para: list = []
    for ln in parts:
        if not ln.strip():
            if para:
                break
            continue
        para.append(ln.strip())
    out = " ".join(" ".join(para).split())
    return out if len(out) <= cap else out[:cap - 3].rstrip() + "..."


def _comment_above(lines: list, idx: int, cap: int = DOC_CHARS) -> str:
    """The comment block right above line ``idx`` (0-based), decorators and annotations stepped over."""
    i = idx - 1
    while i >= 0 and lines[i].strip().startswith("@"):
        i -= 1
    if i < 0:
        return ""
    if lines[i].strip().endswith("*/"):
        j = i
        while j >= 0 and "/*" not in lines[j]:
            j -= 1
        if j < 0:
            return ""
        body = []
        for ln in lines[j:i + 1]:
            t = ln.strip()
            for mark in ("/**", "/*!", "/*", "*/"):
                t = t.replace(mark, "")
            body.append(t.lstrip("*").strip())
        return _doc_text(body, cap)
    block: list = []
    while i >= 0:
        t = lines[i].strip()
        mark = next((m for m in _COMMENT_MARKS if t.startswith(m)), None)
        if mark is None or t.startswith("#!"):
            break
        block.insert(0, t[len(mark):].strip())
        i -= 1
    return _doc_text(block, cap)


def _string_doc(lines: list, k: int, cap: int) -> str:
    """A Python docstring starting at line ``k`` (0-based), or ""."""
    if k >= len(lines):
        return ""
    t = lines[k].strip()
    while t[:1].lower() in ("r", "u", "b", "f") and t[1:2] in ("'", '"'):
        t = t[1:]
    for q in ('"""', "'''", '"', "'"):
        if t.startswith(q):
            rest = t[len(q):]
            if q in rest:
                return _doc_text([rest.split(q, 1)[0]], cap)
            if len(q) == 1:
                return ""
            body = [rest]
            for ln in lines[k + 1:k + 200]:
                if q in ln:
                    body.append(ln.split(q, 1)[0])
                    break
                body.append(ln)
            return _doc_text(body, cap)
    return ""


def _py_def_doc(lines: list, idx: int) -> str:
    j = idx
    while j < min(len(lines), idx + 30) and not lines[j].split("#", 1)[0].rstrip().endswith(":"):
        j += 1
    k = j + 1
    while k < len(lines) and not lines[k].strip():
        k += 1
    return _string_doc(lines, k, DOC_CHARS)


def _file_doc(lang: str, lines: list) -> str:
    """A module docstring, else the first comment block at the top that is not a license header."""
    k = 0
    while k < len(lines) and (not lines[k].strip() or lines[k].startswith("#!") or "coding" in lines[k][:30]
                              and lines[k].lstrip().startswith("#")):
        k += 1
    if lang == "python":
        # comments before the docstring (a license header) are stepped over
        m = k
        while m < len(lines) and (not lines[m].strip() or lines[m].lstrip().startswith("#")):
            m += 1
        got = _string_doc(lines, m, FILE_DOC_CHARS)
        if got:
            return got
    blocks: list = []
    cur: list = []
    for ln in lines[k:k + 80]:
        t = ln.strip()
        if not t:                          # a blank line closes a block: one followed by code belongs to that code
            if cur:
                blocks.append(cur)
                cur = []
            continue
        mark = next((mk for mk in _COMMENT_MARKS if t.startswith(mk)), None)
        if t.startswith(("/*", "*", "*/")) or mark:
            for mk in ("/**", "/*!", "/*", "*/"):
                t = t.replace(mk, "")
            t = t.lstrip("*").strip() if not mark else t[len(mark):].strip()
            if t:
                cur.append(t)              # an empty comment line (``*/``, ``//``) stays inside its block
            continue
        cur = []                           # glued to the code below it: that code's description, not the file's
        break
    if cur:
        blocks.append(cur)
    for b in blocks:
        joined = " ".join(b).lower()
        if not any(w in joined for w in _LICENSE_WORDS):
            return _doc_text(b, FILE_DOC_CHARS)
    return ""


def _with_docs(lang: str, text: str, defs: list) -> tuple:
    """``(defs with their descriptions, the file's description)``."""
    lines = str(text).split("\n")
    out = []
    for d in defs:
        idx = max(0, int(d.start_line) - 1)
        doc = _py_def_doc(lines, idx) if lang == "python" and d.kind in ("function", "method", "class") else ""
        doc = doc or _comment_above(lines, idx)
        out.append(Def(d.name, d.qualname, d.kind, d.start_line, d.end_line, d.signature, d.exported, doc))
    return out, _file_doc(lang, lines)


NAMES_PER_FILE = 5000      # distinct names one file adds to the index
NAME_MAX_CHARS = 80
_NAME_SHAPE = re.compile(r"^[A-Za-z_$][\w$.\-]{0,79}$")      # an identifier, a dotted key, a kebab key (mechanical)


def _names_of(tree, src: bytes) -> list:
    """Every distinct identifier of a parse tree (any grammar's ``*identifier`` / ``name`` / ``constant`` leaves) and
    every string literal shaped like a name (a dict key, a route name, a flag) -- sorted, at most ``NAMES_PER_FILE``."""
    seen: set = set()
    cur = tree.walk()
    stack_done = False
    while not stack_done:
        node = cur.node
        t = node.type
        if node.child_count == 0 or t in ("string_content", "string_fragment"):
            if t.endswith("identifier") or t in ("name", "constant", "word") or t in ("string_content",
                                                                                    "string_fragment"):
                txt = src[node.start_byte:node.end_byte].decode("utf-8", "replace")
                if len(txt) <= NAME_MAX_CHARS and _NAME_SHAPE.match(txt):
                    seen.add(txt)
            elif t == "string" and node.end_byte - node.start_byte <= NAME_MAX_CHARS + 2:
                txt = src[node.start_byte:node.end_byte].decode("utf-8", "replace").strip("\"'`")
                if _NAME_SHAPE.match(txt):
                    seen.add(txt)
        if cur.goto_first_child():
            continue
        while not cur.goto_next_sibling():
            if not cur.goto_parent():
                stack_done = True
                break
    return sorted(seen)[:NAMES_PER_FILE]


def _norm_line(line: str) -> str:
    return " ".join(str(line).split())


def line_hash(line: str) -> str:
    """One line's hash as the index keeps it (whitespace collapsed; 8 hex): a quoted line is checked against a
    file's ``line_hashes`` without the file's text."""
    s = _norm_line(line)
    return hashlib.blake2b(s.encode("utf-8", "replace"), digest_size=4).hexdigest() if s else "-" * 8


def line_hashes(text: str) -> str:
    """Every line's ``line_hash``, concatenated (8 characters per line, ``--------`` for a blank one)."""
    return "".join(line_hash(ln) for ln in text_lines(text))


def parse_config(path: str, text: str) -> tuple:
    """``(kind, data)`` of a resolution config -- only the keys module resolution needs (tsconfig / jsconfig
    ``baseUrl`` + ``paths``; ``package.json`` name + main; ``pyproject.toml`` package dirs + name; ``setup.cfg``
    package_dir). Parsed here so the vault gets the keys, never the file (the vault parsed the text until 2026-11-04;
    the same rules)."""
    name = os.path.basename(str(path).replace("\\", "/")).lower()
    if name == "pyproject.toml":
        data: dict = {}
        try:
            try:
                import tomllib as _toml
            except ImportError:            # Python < 3.11
                import tomli as _toml      # type: ignore
            data = _toml.loads(text)
        except Exception:
            data = {}
        tool = data.get("tool") or {}
        st = tool.get("setuptools") or {}
        find = (st.get("packages") or {}).get("find") if isinstance(st.get("packages"), dict) else None
        return "pyproject", {"where": [str(x) for x in (find or {}).get("where") or []],
                             "package_dir": {str(k): str(v) for k, v in dict(st.get("package-dir") or {}).items()},
                             "name": str((data.get("project") or {}).get("name") or "")}
    if name == "setup.cfg":
        import configparser
        cp = configparser.ConfigParser()
        try:
            cp.read_string(text)
            raw = cp.get("options", "package_dir", fallback="")
        except Exception:
            raw = ""
        pdir = {}
        for line in raw.replace(";", "\n").splitlines():
            k, sep, v = line.partition("=")
            if sep:
                pdir[k.strip()] = v.strip()
        return "setup_cfg", {"package_dir": pdir}
    if name == "go.mod":
        mod = ""
        for line in text.splitlines():
            parts = line.split("//", 1)[0].split()
            if len(parts) >= 2 and parts[0] == "module":
                mod = parts[1].strip('"`')
                break
        return "go_mod", {"module": mod}
    if name == "cargo.toml":
        data = {}
        try:
            try:
                import tomllib as _toml
            except ImportError:            # Python < 3.11
                import tomli as _toml      # type: ignore
            data = _toml.loads(text)
        except Exception:
            data = {}
        return "cargo", {"name": str((data.get("package") or {}).get("name") or ""),
                         "lib": str((data.get("lib") or {}).get("path") or "")}
    data = parse_jsonc(text)
    if name == "package.json":
        return "package_json", {"name": str(data.get("name") or ""), "main": str(data.get("main") or ""),
                                "module": str(data.get("module") or ""), "source": str(data.get("source") or ""),
                                "types": str(data.get("types") or data.get("typings") or ""),
                                "exports": _package_exports(data.get("exports"))}
    co = data.get("compilerOptions") or {}
    ext = data.get("extends")
    return ("jsconfig" if name == "jsconfig.json" else "tsconfig"), {
        "baseUrl": str(co.get("baseUrl") or ""),
        "paths": {str(k): [str(x) for x in v or []] for k, v in (co.get("paths") or {}).items() if isinstance(v, list)},
        "extends": [str(x) for x in (ext if isinstance(ext, list) else [ext] if ext else [])]}


_EXPORT_CONDITIONS = ("source", "types", "import", "module", "default", "require", "node", "browser")


def _package_exports(exp) -> dict:
    """package.json ``exports`` as ``{subpath: [file, ...]}`` (``"."``, ``"./button"``, ``"./*"``), each subpath's
    condition targets in resolution order (sources and types first: the repo holds the sources, not the build)."""
    def targets(v) -> list:
        if isinstance(v, str):
            return [v]
        if isinstance(v, list):
            return [t for x in v for t in targets(x)]
        if isinstance(v, dict):
            keys = sorted(v, key=lambda k: _EXPORT_CONDITIONS.index(k) if k in _EXPORT_CONDITIONS else 99)
            return [t for k in keys for t in targets(v[k])]
        return []
    if exp is None:
        return {}
    if isinstance(exp, (str, list)) or (isinstance(exp, dict) and not any(str(k).startswith(".") for k in exp)):
        return {".": targets(exp)[:8]}
    return {str(k): targets(v)[:8] for k, v in list(exp.items())[:200] if str(k).startswith(".")}


def has_scope_facts(path: str) -> bool:
    """Whether ``scope_facts`` reads this file's imports and references (the clients' one test -- never a list of
    their own): Python, TS/JS (``.ts .tsx .mts .cts .js .jsx .mjs .cjs``), Vue / Svelte / Astro, Go, Rust, Java,
    Kotlin, C#, PHP, Ruby."""
    ext = os.path.splitext(str(path))[1].lower()
    return ext in LANG_BY_EXT or ext in SFC_EXT or _lang_for(str(path)) in _scope_langs()


# a project's root: what each ecosystem keeps there (names compared case-blind; ``*.csproj`` / ``*.sln`` by suffix)
PROJECT_MANIFESTS = frozenset(CONFIG_NAMES) | {
    "setup.py", "requirements.txt", "pipfile", "tsconfig.json", "deno.json", "deno.jsonc", "go.work",
    "pom.xml", "build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts", "composer.json",
    "gemfile", "mix.exs", "pubspec.yaml", "package.swift", "cmakelists.txt", "makefile", "build.sbt"}
_PROJECT_SUFFIXES = (".csproj", ".fsproj", ".vbproj", ".sln")


def is_project_root(names) -> bool:
    """A folder whose entries ``names`` make it a project: version control or any ecosystem's manifest."""
    for n in names:
        low = str(n).lower()
        if low == ".git" or low in PROJECT_MANIFESTS or low.endswith(_PROJECT_SUFFIXES):
            return True
    return False


def is_resolution_config(path: str) -> bool:
    """A file the linker reads as a resolution config (``parse_config``): pyproject.toml, setup.cfg, package.json,
    tsconfig*.json, jsconfig.json, go.mod, Cargo.toml."""
    low = os.path.basename(_slashes(str(path))).lower()
    return low in CONFIG_NAMES or bool(_TSCONFIG.match(low))


def _scope_langs() -> frozenset:
    from imperal_sdk.code_langs import LANGS
    return LANGS


# mechanical formats of single-file components (tag boundaries, never meaning)
_SFC_SCRIPT = re.compile(r"<script\b([^>]*)>(.*?)</script\s*>", re.S | re.I)
_SFC_STYLE = re.compile(r"<style\b[^>]*>.*?</style\s*>", re.S | re.I)
_SFC_LANG = re.compile(r"""\blang\s*=\s*["']?(tsx|ts|typescript|jsx)\b""", re.I)
_SFC_FRONTMATTER = re.compile(r"\A\s*---\r?\n(.*?)\r?\n---", re.S)
_SFC_TAG = re.compile(r"<([A-Z][\w$]*(?:\.[\w$]+)*|[a-z][\w]*(?:-[\w]+)+)(?=[\s/>])")
_SFC_COMMENT = re.compile(r"<!--.*?-->", re.S)


def _pascal(name: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in re.split(r"[-_.\s]+", name) if p)


def sfc_facts(path: str, text: str) -> BlobFacts | None:
    """A Vue / Svelte / Astro component: its ``<script>`` blocks (and Astro's frontmatter) are TS/JS with their own
    lines; the component itself is a definition named after the file (``user-card.vue`` -> ``UserCard``), the
    module's default export; every component its template uses (``<UserCard>``, ``<user-card>``, ``<ui.Button>``) is
    a reference from it."""
    text = str(text)
    ext = os.path.splitext(path)[1].lower()
    comp = _pascal(os.path.splitext(os.path.basename(_slashes(path)))[0]) or "Component"
    blocks = []
    if ext == ".astro":
        m = _SFC_FRONTMATTER.match(text)
        if m:
            blocks.append(("typescript", m.start(1), m.group(1)))
    for m in _SFC_SCRIPT.finditer(text):
        attrs = m.group(1)
        lm = _SFC_LANG.search(attrs)
        lang = {"ts": "typescript", "typescript": "typescript", "tsx": "tsx", "jsx": "tsx"}.get(
            lm.group(1).lower() if lm else "", "typescript" if ext in (".svelte", ".astro") else "javascript")
        if re.search(r"\bsrc\s*=", attrs):
            continue
        blocks.append((lang, m.start(2), m.group(2)))
    total = line_count(text)
    defs = [Def(comp, comp, "class", 1, total, _first_line(text), True)]
    bindings = [Binding("default", "", comp, "default", 1)]
    refs: list = []
    names: set = {comp}
    seen: set = set()
    local_names: set = set()
    for lang, start, body in blocks:
        off = text.count("\n", 0, start)
        fake = {"typescript": "c.ts", "tsx": "c.tsx", "javascript": "c.js"}[lang]
        fx = scope_facts(fake, body)
        if fx is None:
            continue
        defs += [Def(d.name, d.qualname, d.kind, d.start_line + off, d.end_line + off, d.signature, d.exported, d.doc)
                 for d in fx.defs]
        bindings += [Binding(b.local_name, b.module, b.imported, b.kind, b.line + off) for b in fx.bindings
                     if not (b.kind == "default" and b.local_name == "default")]
        for r in fx.refs:
            nr = Ref(r.head, r.chain, r.in_def or comp, r.kind, r.line + off)
            if nr not in seen:
                seen.add(nr)
                refs.append(nr)
        names |= set(fx.names)
        local_names |= {b.local_name for b in fx.bindings} | {d.name for d in fx.defs}
    # the template: script / style / comments blanked line-for-line, then every component tag
    tpl = text
    for rx in (_SFC_SCRIPT, _SFC_STYLE, _SFC_COMMENT):
        tpl = rx.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), tpl)
    if ext == ".astro":
        fm = _SFC_FRONTMATTER.match(tpl)
        if fm:
            tpl = re.sub(r"[^\n]", " ", tpl[:fm.end()]) + tpl[fm.end():]
    for m in _SFC_TAG.finditer(tpl):
        tag = m.group(1)
        if "-" in tag:
            if ext != ".vue":
                continue                     # a custom element, not a component
            tag = _pascal(tag)
            if tag not in local_names:
                continue
        parts = tag.split(".")
        r = Ref(parts[0], ".".join(parts[1:6]), comp, "call", tpl.count("\n", 0, m.start()) + 1)
        if r not in seen:
            seen.add(r)
            refs.append(r)
        names.add(tag)
    defs.sort(key=lambda d: (d.start_line, d.qualname))
    return BlobFacts(lang=ext[1:], lines=total, defs=defs, bindings=bindings, refs=refs, strings=[],
                     doc=_first_line(text), names=sorted(names)[:NAMES_PER_FILE])


def scope_facts(path: str, text: str) -> BlobFacts | None:
    """The file's scope graph (its defs, bindings with aliases, reference chains) and string keys,
    from this file alone. None when it is not code the parser knows (or the parser is absent)."""
    if os.path.splitext(str(path))[1].lower() in SFC_EXT:
        try:
            return sfc_facts(path, text) if language("typescript") is not None else None
        except Exception:
            return None
    lang = _lang_for(path)
    lang_obj = language(lang) if lang != "other" else None
    if lang_obj is None:
        return None
    try:
        from tree_sitter import Parser
        src = str(text).encode("utf-8", "replace")
        tree = Parser(lang_obj).parse(src)
        sc = _Scope(src)
        if lang == "python":
            is_init = os.path.basename(str(path).replace("\\", "/")) == "__init__.py"
            exported_names = _py_all(sc, tree.root_node)
            for c in tree.root_node.children:
                _py_walk(sc, c, [], "read", set(), exported_names, is_init)
        elif lang in _scope_langs():
            from imperal_sdk.code_langs import walk_facts
            sc.defs, sc.bindings, sc.refs = walk_facts(lang, tree, src)
        else:
            named: set = set()
            for c in tree.root_node.children:
                _ts_walk(sc, c, [], "read", set(), False, named)
            if named:
                sc.defs = [Def(d.name, d.qualname, d.kind, d.start_line, d.end_line, d.signature, True)
                           if (d.qualname in named and "." not in d.qualname) else d for d in sc.defs]
        defs = sorted(sc.defs, key=lambda d: (d.start_line, d.qualname))
        strings = string_keys(lang, tree, str(text), defs, path)
        defs, file_doc = _with_docs(lang, str(text), defs)
        facts = BlobFacts(lang=lang, lines=line_count(str(text)), defs=defs, bindings=sc.bindings,
                          refs=sc.refs, strings=strings, doc=file_doc, names=_names_of(tree, src))
        return facts
    except Exception:
        return None


_NAME_CHILDREN = ("type_identifier", "simple_identifier", "identifier", "constant", "name")


def _name_of(node, src_bytes: bytes) -> str:
    n = node.child_by_field_name("name")
    if n is None and node.type not in ("class", "function"):
        # a grammar without a ``name`` field (kotlin): the definition's first name-shaped child
        n = next((c for c in node.children if c.type in _NAME_CHILDREN), None)
    if n is not None:
        return src_bytes[n.start_byte:n.end_byte].decode("utf-8", "replace")
    return ""


def parse_file(path: str, text: str) -> FileIndex | None:
    lang = _lang_for(path)
    fi = FileIndex(path=path, lang=lang, content_hash=hashlib.sha256(text.encode("utf-8", "replace")).hexdigest())
    endpoints, schemas = extract_contracts(path, text, lang)
    fi.endpoints = [x.to_dict() for x in endpoints]
    fi.schemas = [x.to_dict() for x in schemas]
    if os.path.splitext(path)[1].lower() in SFC_EXT:
        # a component: its definitions (the component, the script's functions) and the components it uses
        fx = scope_facts(path, text)
        if fx is not None:
            lines = text.split("\n")
            fi.lang = fx.lang
            fi.symbols = [Symbol(name=d.name, kind=d.kind, path=path, start_line=d.start_line, end_line=d.end_line,
                                 signature=(lines[d.start_line - 1] if 0 < d.start_line <= len(lines) else "")[:200])
                          for d in fx.defs]
            fi.refs = [r.head for r in fx.refs]
        return fi
    if lang == "other":
        return fi  # line-only fallback (no symbols) — never crash
    L = _get_language(lang)
    if L is None:
        return fi
    try:
        from tree_sitter import Parser
        parser = Parser(L)
        src = text.encode("utf-8", "replace")
        tree = parser.parse(src)
        defmap = _DEF_NODES.get(lang, {})
        stack = [tree.root_node]
        while stack:
            node = stack.pop()
            kind = defmap.get(node.type)
            if kind:
                # A def/class node's own name-identifier must NOT be walked
                # as a generic child -- otherwise it lands in `refs` too,
                # making the defining file its own "caller"/"dependent".
                # Nested defs (methods, inner functions) are still reached:
                # every other child is still pushed onto the stack.
                # NOTE: tree-sitter Node objects are re-wrapped on each
                # access, so `is`/`is not` identity checks don't hold across
                # two separate child_by_field_name/children calls -- compare
                # by (start_byte, end_byte) span instead.
                name_node = node.child_by_field_name("name")
                name_span = (name_node.start_byte, name_node.end_byte) if name_node is not None else None
                nm = _name_of(node, src)
                if nm:
                    sig = src[node.start_byte:min(node.end_byte, node.start_byte + 200)].decode("utf-8", "replace").split("\n", 1)[0]
                    fi.symbols.append(Symbol(name=nm, kind=kind, path=path,
                                             start_line=node.start_point[0] + 1,
                                             end_line=node.end_point[0] + 1, signature=sig))
                for ch in node.children:
                    if name_span is None or (ch.start_byte, ch.end_byte) != name_span:
                        stack.append(ch)
                continue
            if node.type in ("identifier", "call", "call_expression"):
                fi.refs.append(src[node.start_byte:node.end_byte].decode("utf-8", "replace").split("(")[0].strip())
            stack.extend(node.children)
    except Exception:
        return fi  # parse error -> line-only, fail-soft
    if lang in _SCOPE_FACT_LANGS:
        _with_scope_defs(fi, path, text)
    return fi


# the languages scope_facts reads: their symbols also take its definitions (nested arrow functions, module constants)
# and descriptions, so the local index and the vault's index are one extractor's (2026-11-13)
_SCOPE_FACT_LANGS = frozenset({"python", "typescript", "tsx", "javascript"})
_SCOPE_DEF_KINDS = frozenset({"function", "method", "class", "type"})


def _with_scope_defs(fi: "FileIndex", path: str, text: str) -> None:
    try:
        fx = scope_facts(path, text)
    except Exception:
        return
    if fx is None:
        return
    lines = text.split("\n")
    have = {(s.name, s.start_line): i for i, s in enumerate(fi.symbols)}
    for d in fx.defs:
        at = have.get((d.name, d.start_line))
        if at is not None:
            if d.doc and not fi.symbols[at].doc:
                fi.symbols[at] = dataclasses.replace(fi.symbols[at], doc=d.doc)
            continue
        # a module-level constant is a definition worth finding (PANEL_ORIGIN); a local variable is not
        if d.kind in _SCOPE_DEF_KINDS or (d.kind == "variable" and d.qualname == d.name):
            sig = (lines[d.start_line - 1] if 0 < d.start_line <= len(lines) else "")[:200]
            fi.symbols.append(Symbol(name=d.name, kind=d.kind, path=path, start_line=d.start_line,
                                     end_line=d.end_line, signature=sig, doc=d.doc))
            have[(d.name, d.start_line)] = len(fi.symbols) - 1


def build_index(root: str, files: list[str]) -> ProjectIndex:
    from imperal_sdk.paths import is_within
    idx = ProjectIndex()
    base = os.path.realpath(root)
    for rel in files:
        path = os.path.join(base, rel)
        real = os.path.realpath(path)
        # stay inside the root: no absolute or ``..`` escapes, no symlink leaving it (or crossing drives on Windows)
        if os.path.isabs(rel) or os.path.islink(path) or not is_within(real, base):
            continue
        from imperal_sdk.universal.index import RAW_CAP, is_placeholder, readable_file
        from imperal_sdk.universal.kinds import kind_of, never_read_at
        if never_read_at(base, rel):
            continue                       # a secret is never read: by its name, its real path, where a link leads
        kind = kind_of(rel)
        try:
            st = os.stat(real)
        except OSError:
            continue
        # never a FIFO or device (a hung build), never a cloud placeholder (a download), never a file over its kind's
        # cap read whole (final review 2026-11-04: one 200 MB .sql dump took 8 GB in the parser)
        if not readable_file(st) or is_placeholder(rel, st) or st.st_size > RAW_CAP.get(kind or "code", RAW_CAP["code"]):
            continue
        if kind not in ("code", "config") and os.path.splitext(rel)[1].lower() not in INDEXABLE_EXT:
            # any other kind through its view (universal index): sections, links, its text for search
            from imperal_sdk.universal.index import parse_view, read_view
            view = read_view(base, rel)
            if view is not None and not view.skipped:
                idx.files[rel] = parse_view(rel, view)
            continue
        try:
            with open(real, "r", encoding="utf-8") as f:
                text = f.read(RAW_CAP["code"] + 1)
        except (OSError, UnicodeDecodeError):
            continue
        fi = parse_file(rel, text)
        if fi is not None:
            if kind == "config":
                fi.kind = "config"
            idx.files[rel] = fi
    return idx


# ---- repo identity read from git's own files (no git binary, no exec: plain bytes read over SFTP) ----

_HEAD_REF = re.compile(r"ref:\s*refs/heads/(\S+)")
_SHA = re.compile(r"^[0-9a-f]{40}$")
def clean_remote(url) -> str:
    """A git remote without any credentials: a URL is rebuilt from scheme, host, port and path (the userinfo
    split on its LAST ``@`` and dropped, query and fragment dropped); an scp-like ``user@host:path`` keeps a
    plain user and drops a ``user:secret``; a value that does not parse is ``""``. Shared word for word
    by the vault (``stores/repos.clean_remote``)."""
    from urllib.parse import urlsplit, urlunsplit
    u = str(url or "").strip().strip('"').strip("'").strip()
    if not u or any(c.isspace() for c in u):
        return ""
    if "://" in u:
        try:
            parts = urlsplit(u)
            host, port = parts.hostname or "", parts.port
        except ValueError:
            return ""
        if not parts.scheme or (not host and parts.scheme != "file"):
            return ""
        netloc = (f"[{host}]" if ":" in host else host) + (f":{port}" if port else "")
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    user, at, rest = u.rpartition("@")
    if at and ":" in user:
        return rest                 # "user:secret@host:path": the secret never leaves
    return u


def _meta_text(meta: dict, key: str) -> str:
    v = (meta or {}).get(key)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return str(v or "")


def git_identity(meta: dict) -> dict:
    """``{"remote", "branch", "commit"}`` from a repo's ``.git/HEAD``, ``.git/config``, its loose ref and
    ``.git/packed-refs`` (``meta`` = ``{".git/HEAD": bytes, ...}``) -- the origin URL without any
    credentials it carries; "" for what the files do not say."""
    head = _meta_text(meta, ".git/HEAD").strip()
    branch, commit = "", ""
    m = _HEAD_REF.match(head)
    if m:
        branch = m.group(1)
        commit = _meta_text(meta, f".git/refs/heads/{branch}").strip()
        if not _SHA.match(commit):
            commit = ""
            for line in _meta_text(meta, ".git/packed-refs").splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[1] == f"refs/heads/{branch}" and _SHA.match(parts[0]):
                    commit = parts[0]
                    break
    elif _SHA.match(head):
        commit = head
    remote, first, section = "", "", ""
    for line in _meta_text(meta, ".git/config").splitlines():
        s = line.strip()
        if s.startswith("["):
            section = s.replace(" ", "").lower()
        elif section.startswith("[remote") and s.lower().startswith("url"):
            url = s.split("=", 1)[1].strip() if "=" in s else ""
            first = first or url
            if section == '[remote"origin"]':
                remote = url
    remote = clean_remote(remote or first)
    return {"remote": remote, "branch": branch, "commit": commit}


# ---- chunks and their vectors (moved from webbee/intel/chunker.py and embed.py) ----

_CHUNK_MAX_LINES = 60      # a symbol longer than this is split into windows
_WINDOW_LINES = 60
_WINDOW_OVERLAP = 10


@dataclass(frozen=True)
class Chunk:
    id: str
    symbol: str            # symbol name, or "" for a windowed/gap chunk
    kind: str              # "function" | "class" | "chunk"
    path: str
    start_line: int
    end_line: int
    text: str
    content_hash: str


def _chunk_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _mk(path: str, symbol: str, kind: str, s: int, e: int, lines: list) -> Chunk:
    """One chunk. The id is unique across a file's chunks: path + line span + kind + symbol (a window
    of a long symbol can land on exactly the span of a nested one; kind alone is not enough either)."""
    text = "\n".join(lines[s - 1:e])
    return Chunk(id=f"{path}#{s}-{e}:{kind}:{symbol}", symbol=symbol, kind=kind, path=path,
                 start_line=s, end_line=e, text=text, content_hash=_chunk_hash(text))


def _windows(path: str, symbol: str, s: int, e: int, lines: list) -> list:
    out, cur = [], s
    while cur <= e:
        end = min(cur + _WINDOW_LINES - 1, e)
        out.append(_mk(path, symbol, "chunk", cur, end, lines))
        if end >= e:
            break
        cur = end - _WINDOW_OVERLAP + 1
    return out


def chunk_text(path: str, text: str, spans: list) -> list:
    """The chunks of one file's text: each symbol span ``(name, kind, start, end)`` whole (windowed
    when longer than 60 lines) and the lines no symbol covers in windows."""
    lines = str(text or "").split("\n")
    n = len(lines)
    out: list = []
    covered = [False] * (n + 2)
    for name, kind, s0, e0 in sorted(spans or [], key=lambda x: x[2]):
        s, e = max(1, int(s0)), min(n, int(e0))
        if e < s:
            continue
        if e - s + 1 > _CHUNK_MAX_LINES:
            out.extend(_windows(path, name, s, e, lines))
        else:
            out.append(_mk(path, name, kind, s, e, lines))
        for ln in range(s, e + 1):
            covered[ln] = True
    ln = 1
    while ln <= n:
        if covered[ln] or not lines[ln - 1].strip():
            ln += 1
            continue
        gs = ln
        while ln <= n and not covered[ln]:
            ln += 1
        out.extend(_windows(path, "", gs, ln - 1, lines))
    return out


def chunk_file(root: str, fi: FileIndex) -> list:
    """The client index's chunks of one file (read from ``root``): a document, sheet, message or other non-code file
    is chunked over its view's text -- the same lines its sections point at (universal index)."""
    if getattr(fi, "kind", "code") not in ("code", "config"):
        from imperal_sdk.universal.index import read_view
        view = read_view(root, fi.path)
        if view is None or view.skipped or not view.text:
            return []
        return chunk_text(fi.path, view.text, [(s.name, s.kind, s.start_line, s.end_line) for s in fi.symbols])
    from imperal_sdk.universal.index import RAW_CAP
    try:
        with open(os.path.join(root, fi.path), "r", encoding="utf-8") as f:
            text = f.read(RAW_CAP["code"] + 1)          # the file may have grown since it was indexed
    except (OSError, UnicodeDecodeError):
        return []
    return chunk_text(fi.path, text, [(s.name, s.kind, s.start_line, s.end_line) for s in fi.symbols])


def chunk_index(root: str, index: ProjectIndex) -> list:
    out: list = []
    for fi in index.files.values():
        out.extend(chunk_file(root, fi))
    return out


def chunk_blob(facts: "BlobFacts | dict | None", text: str) -> list:
    """The chunks of one file version for the vault (phase 4): ``[{def_qualname, start_line, end_line,
    text}]`` -- its top definitions whole (windowed when long) and the uncovered lines in windows. The
    source embeds ``text`` and sends ``{blob, def_qualname, start_line, end_line, vector}``."""
    defs = facts.defs if isinstance(facts, BlobFacts) else [Def(**d) for d in (facts or {}).get("defs") or []]
    top = [d for d in defs if "." not in d.qualname or d.kind in ("method",)]
    chunks = chunk_text("", text, [(d.qualname, d.kind, d.start_line, d.end_line) for d in top])
    return [{"def_qualname": c.symbol, "start_line": c.start_line, "end_line": c.end_line, "text": c.text}
            for c in chunks if c.text.strip()]


# The one embedder, run by the vault only (owner 2026-11-15, variant A): multilingual, int8 -- measured on Russian and
# English code queries: top-1 8/8 vs 6/8 for potion-base-8M, 128 MB vs 512 MB float32, 0.1 ms a query
_MODEL2VEC_MODEL = "minishlab/potion-multilingual-128M"
_MODEL2VEC_QUANT = "int8"
_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"        # 384-dim, ONNX


def _embeddable(text) -> str:
    """A text the embedder can encode: a lone surrogate (a file read with ``surrogateescape``, a broken emoji) made
    one replacement char -- before, ONE such char in any file failed the whole index's vectors with no file named
    (06.11 report)."""
    t = str(text if text is not None else "")
    try:
        t.encode("utf-8")
        return t
    except UnicodeEncodeError:
        return t.encode("utf-8", "replace").decode("utf-8")


class Model2VecBackend:
    def __init__(self, model) -> None:
        self._m = model
        self.model_id = f"model2vec:{_MODEL2VEC_MODEL}:{_MODEL2VEC_QUANT}"     # vectors are keyed by it: never mixed
        self.dim = int(model.dim) if hasattr(model, "dim") else int(model.encode(["x"]).shape[1])

    def embed(self, texts: list):
        import numpy as np
        return np.asarray(self._m.encode([_embeddable(t) for t in texts]), dtype=np.float32)

    def embed_query(self, text: str):
        import numpy as np
        return np.asarray(self._m.encode([_embeddable(text)]), dtype=np.float32)[0]


class FastEmbedBackend:
    def __init__(self, model) -> None:
        self._m = model
        self.model_id = f"fastembed:{_FASTEMBED_MODEL}"
        self.dim = int(next(iter(model.embed(["x"]))).shape[0])

    def embed(self, texts: list):
        import numpy as np
        return np.asarray(list(self._m.embed([_embeddable(t) for t in texts])), dtype=np.float32)

    def embed_query(self, text: str):
        import numpy as np
        return np.asarray(next(iter(self._m.query_embed([_embeddable(text)]))), dtype=np.float32)


def _try_model2vec():
    try:
        from model2vec import StaticModel
        return Model2VecBackend(StaticModel.from_pretrained(_MODEL2VEC_MODEL, quantize_to=_MODEL2VEC_QUANT))
    except Exception:
        return None


def _fastembed_unsupported() -> bool:
    import platform
    import sys
    # PyPI-verified: onnxruntime has no wheel satisfying cp314 AND macOS-x86_64.
    return (sys.version_info >= (3, 14)
            and sys.platform == "darwin" and platform.machine() in ("x86_64", "i386"))


def _try_fastembed():
    if _fastembed_unsupported():
        return None
    try:
        from fastembed import TextEmbedding
        return FastEmbedBackend(TextEmbedding(model_name=_FASTEMBED_MODEL))
    except Exception:
        return None


def load_backend():
    """model2vec (pure-numpy, installs everywhere) preferred; fastembed opt-in; None -> no vectors
    (search answers by BM25 and says ``semantic: off``)."""
    return _try_model2vec() or _try_fastembed()


_BACKEND: list = []


def _backend():
    if not _BACKEND:
        _BACKEND.append(load_backend())
    return _BACKEND[0]


def embed(texts: list) -> list:
    """Each text's vector as float32 bytes (the ``code-index-embed`` extra); [] when no embedder."""
    b = _backend()
    if b is None or not texts:
        return []
    return [row.tobytes() for row in b.embed(list(texts))]


def embed_query(text: str) -> bytes:
    """A search query's vector as float32 bytes; b"" when no embedder."""
    b = _backend()
    return b.embed_query(str(text or "")).tobytes() if b is not None else b""


# ---- every source's sync (code graph spec §4.2-4.4): one algorithm, whoever delivers the bytes ----
# The kernel (a panel connection, through the gateway broker) and the client (the user's own SSH, the
# local workspace) run the SAME sync: the vault plans against a listing, only changed paths are read,
# normalised and hashed, only blobs the repo does not hold are extracted (and their chunks embedded),
# and the apply goes in size-bounded parts -- the last one stitches the links.

APPLY_BATCH_BYTES = 10_000_000     # one apply body as sent (JSON); the vault and nginx take 32 MiB on sync/apply --
#                                    a part holds one file alone when that file is bigger (up to MAX_FILE_BYTES as text)
APPLY_BATCH_FILES = 20             # and at most this many new file versions per apply
READ_BATCH = 200


def _sent_size(blob: dict, chunks) -> int:
    """A blob's size as an apply sends it: the blob's facts and line hashes, and its chunks with their vectors."""
    import json as _json
    return len(_json.dumps(blob, default=str).encode("utf-8")) + sum(
        len(_json.dumps(c, default=str).encode("utf-8")) for c in chunks or ())


def apply_batches(files: list, blobs: list, chunks: list, limit: int = APPLY_BATCH_BYTES,
                  max_blobs: int = APPLY_BATCH_FILES) -> list:
    """One sync's apply split by size (a big first sync never goes as one HTTP body): each part carries
    its blobs, the files that point at them and their chunks; files of blobs the repo already holds go
    first. ``[{files, blobs, chunks}]`` -- the last part stitches."""
    parts: list = [{"files": [], "blobs": [], "chunks": []}]
    where: dict = {}
    size = 0
    by_blob: dict = {}
    for c in chunks:
        by_blob.setdefault(c.get("blob"), []).append(c)
    for b in blobs:
        n = _sent_size(b, by_blob.get(b["hash"], ()))
        if parts[-1]["blobs"] and (size + n > limit or len(parts[-1]["blobs"]) >= max_blobs):
            parts.append({"files": [], "blobs": [], "chunks": []})
            size = 0
        parts[-1]["blobs"].append(b)
        where[b["hash"]] = len(parts) - 1
        size += n
    for f in files:
        parts[where.get(f["blob"], 0)]["files"].append(f)
    for c in chunks:
        parts[where.get(c.get("blob"), 0)]["chunks"].append(c)
    return parts


def chunks_for(blob: str, facts, text: str) -> list:
    """A blob's chunks for the vault, each with its TEXT and no vector: the vault is the one embedder (owner 2026-11-15,
    variant A -- one multilingual model in one place; the vault masks the text, embeds it and keeps only the vector,
    never the text). [] when the blob has no chunks."""
    try:
        chunks = chunk_blob(facts, text)
    except Exception:
        return []
    return [{"blob": blob, "def_qualname": c["def_qualname"], "start_line": c["start_line"],
             "end_line": c["end_line"], "text": c["text"]} for c in chunks]


async def sync_source(plan, apply, meta: dict, listing: list, read, *, embed_chunks: bool = True) -> dict:
    """One sync of one repo from any source. ``plan(listing, meta)`` and ``apply(**payload)`` are the
    vault's (async; direct or through the gateway), ``read(paths) -> {path: bytes}`` the source's
    batched reader. Over-cap and unreadable files are skipped and named in ``partial_reason``. Returns
    ``{repo_key?, listed, changed, read_bytes, new_blobs, extract_ms, files, removed, links_added,
    links_removed, unresolved, applied, partial_reason}``."""
    import time as _time
    meta = dict(meta or {})
    meta["extractor_version"] = EXTRACTOR_VERSION
    meta.setdefault("listed_at", _time.time())
    # a source that sends its chunks' texts says so (wire name "embeds"): the vault embeds them itself (variant A,
    # 2026-11-15) and asks, once, for the versions it holds without vectors. No model is needed here any more -- the
    # condition "this client has an embedder" kept every base install's code out of the vault's semantic search
    embed_chunks = bool(embed_chunks)
    if embed_chunks:
        meta["embeds"] = True
    partial: list = []
    excluded: list = []
    items: list = []
    for it in listing or []:
        p = str((it or {}).get("path") or "")
        if not p:
            continue
        if not indexable(p):
            if excluded_code_path(p):
                excluded.append(p)
            continue
        if int(it.get("size") or 0) > MAX_FILE_BYTES:
            partial.append(f"{p} over {MAX_FILE_BYTES // 1048576} MB")
            continue
        items.append({"path": p, "size": int(it.get("size") or 0), "mtime": float(it.get("mtime") or 0.0)})
    if len(items) > MAX_REPO_FILES:
        partial.append(f"{len(items) - MAX_REPO_FILES} files over the {MAX_REPO_FILES}-file cap")
        items = items[:MAX_REPO_FILES]
    pl = str(meta.pop("partial_listing", None) or "").strip()
    if pl:
        for seg in (s.strip() for s in pl.split(";") if s.strip()):
            if seg.startswith("excluded non-indexable: "):
                for ep in seg[len("excluded non-indexable: "):].split(","):
                    ep = ep.strip()
                    if ep and not ep.startswith("+"):
                        excluded.append(ep)
            else:
                partial.append(seg)
    stat = {i["path"]: i for i in items}
    planned = await plan(items, meta) or {}
    changed = [p for p in planned.get("changed") or [] if p in stat and indexable(p)]
    have = set(planned.get("have_blobs") or [])
    files: list = []
    blobs: list = []
    configs: list = []
    chunks: list = []
    sent: set = set()
    read_bytes = 0
    extract_ms = 0.0
    for i in range(0, len(changed), READ_BATCH):
        batch = changed[i:i + READ_BATCH]
        try:
            got = await read(batch) or {}
        except Exception as exc:
            partial.append(f"{len(batch)} files unreadable ({type(exc).__name__})")
            continue
        unread = [p for p in batch if p not in got]
        if unread:
            partial.append(f"unreadable: {', '.join(unread[:5])}" + (f" +{len(unread) - 5}" if len(unread) > 5 else ""))
        for p, raw in got.items():
            if p not in stat:
                continue
            data = raw if isinstance(raw, (bytes, bytearray)) else str(raw or "").encode("utf-8")
            read_bytes += len(data)
            if len(data) > MAX_FILE_BYTES:
                partial.append(f"{p} over {MAX_FILE_BYTES // 1048576} MB")
                continue
            text = normalise_text(bytes(data))
            if text is None:
                continue                          # binary: not code
            if indexable(p) == "config":
                # its resolution keys, never the file (owner 2026-11-04: the vault holds the index, never the code)
                ckind, cdata = parse_config(p, text)
                configs.append({"path": p, "kind": ckind, "data": cdata, "size": stat[p]["size"],
                                "mtime": stat[p]["mtime"]})
                continue
            h = blob_hash(text)
            files.append({"path": p, "blob": h, "size": stat[p]["size"], "mtime": stat[p]["mtime"]})
            if h in have or h in sent:
                continue
            sent.add(h)
            e0 = _time.monotonic()
            facts = scope_facts(p, text)
            body = facts.to_dict() if facts is not None else {"lang": "", "lines": line_count(text)}
            extract_ms += (_time.monotonic() - e0) * 1000
            mine = chunks_for(h, facts, text) if embed_chunks else []
            # the index of this version, never its text: facts (with descriptions), size, line hashes (a quoted line
            # is checked against them), vectors computed here (owner 2026-11-04)
            entry = {"hash": h, "lang": body.get("lang") or "", "facts": body, "lines": line_count(text),
                     "bytes": len(text.encode("utf-8")), "line_hashes": line_hashes(text)}
            if _sent_size(entry, mine) > APPLY_BATCH_BYTES:
                # a huge generated file (a bundle, a dump): its facts would not fit one apply -- kept as its size
                # and line count only, never parsed into the graph, and said
                entry.update(facts={"lang": body.get("lang") or "", "lines": entry["lines"]}, line_hashes="")
                mine = []
                partial.append(f"{p} kept as its size only (too large to index)")
            blobs.append(entry)
            chunks += mine
    # Filter `removed` with the same indexable() rule before sync/apply: the vault rejects any
    # non-indexable path in `removed` with 422 "not indexable" (defect 88dbddc2fb85928c, e.g. legacy
    # rows like secrets.py / *password*.py kept in the vault from before SECRET_FILES tightened).
    removed: list = []
    for rp in planned.get("removed") or []:
        sp = str(rp or "")
        if not sp:
            continue
        if indexable(sp):
            removed.append(sp)
        else:
            excluded.append(sp)
    excluded = list(dict.fromkeys(excluded))
    if excluded:
        partial.append("excluded non-indexable: " + ", ".join(excluded[:20])
                       + (f" +{len(excluded) - 20}" if len(excluded) > 20 else ""))
    meta["partial_reason"] = ("; ".join(dict.fromkeys(partial)))[:1000] or None

    async def _call_apply(p_files, p_blobs, p_removed, p_configs, p_chunks, p_meta):
        for _attempt in range(4):
            try:
                return await apply(files=p_files, blobs=p_blobs, removed=p_removed,
                                   configs=p_configs, chunks=p_chunks, meta=p_meta) or {}
            except Exception as exc:
                resp = getattr(exc, "response", None)
                body = ""
                if resp is not None:
                    try:
                        body = str(getattr(resp, "text", "") or "")
                    except Exception:
                        body = ""
                err_text = f"{exc} {body}"
                if "not indexable" not in err_text.lower():
                    raise
                sent_paths = ([f["path"] for f in p_files] + list(p_removed)
                              + [c["path"] for c in p_configs])
                bad = [p for p in sent_paths if p and p in err_text]
                if not bad:
                    raise
                bad_set = set(bad)
                for bp in bad:
                    if bp not in excluded:
                        excluded.append(bp)
                p_files = [f for f in p_files if f["path"] not in bad_set]
                p_removed = [p for p in p_removed if p not in bad_set]
                p_configs = [c for c in p_configs if c["path"] not in bad_set]
                kept_blobs = {f["blob"] for f in p_files}
                p_blobs = [b for b in p_blobs if b["hash"] in kept_blobs]
                p_chunks = [c for c in p_chunks if c["blob"] in kept_blobs]
                note = ("excluded non-indexable: " + ", ".join(excluded[:20])
                        + (f" +{len(excluded) - 20}" if len(excluded) > 20 else ""))
                non_excl = [s for s in partial if not s.startswith("excluded non-indexable: ")]
                meta["partial_reason"] = ("; ".join(dict.fromkeys([*non_excl, note])))[:1000] or None
                p_meta = dict(p_meta, partial_reason=meta["partial_reason"])
        return await apply(files=p_files, blobs=p_blobs, removed=p_removed,
                           configs=p_configs, chunks=p_chunks, meta=p_meta) or {}

    counts: dict = {}
    if files or blobs or removed or configs:
        parts = apply_batches(files, blobs, chunks)
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            pmeta = dict(meta, **({"relink": "all"} if len(parts) > 1 else {})) if last else dict(meta, defer_links=True)
            got = await _call_apply(part["files"], part["blobs"], removed if last else [],
                                    configs if last else [], part["chunks"], pmeta)
            for k, v in got.items():
                counts[k] = (counts.get(k, 0) + v if isinstance(v, int) and not isinstance(v, bool)
                             and k not in ("links", "links_removed", "unresolved") else v)
    else:
        # nothing changed: the listing still proved the copy current -- a meta-only apply refreshes the
        # repo's synced_at (else every question after the staleness window would list the repo again)
        await apply(files=[], blobs=[], removed=[], configs=[], chunks=[], meta=meta)
    return {"repo_key": planned.get("repo_key") or counts.get("repo_key") or "", "listed": len(items),
            "changed": len(changed), "read_bytes": read_bytes, "new_blobs": len(blobs),
            "extract_ms": int(extract_ms), "files": counts.get("files", 0), "removed": counts.get("removed", 0),
            "links_added": counts.get("links", 0), "links_removed": counts.get("links_removed", 0),
            "unresolved": counts.get("unresolved", 0), "applied": bool(counts),
            "partial_reason": meta["partial_reason"], "excluded": excluded}


# ---- a repo read over SFTP (no exec channel, nothing written), for every SSH source ----
# ``sftp`` is any SFTP client with ``readdir(path)`` (entries with ``filename`` and ``attrs.type /
# size / mtime``) and ``open(path, "rb")`` -- asyncssh's, or a client's own adapter.

_SFTP_DIR, _SFTP_LINK = 2, 3          # SFTP protocol file types (FILEXFER_TYPE_DIRECTORY / _SYMLINK)
_WINDOWS_ROOT = re.compile(r"^/?[A-Za-z]:(?:/|$)")
_REPO_MARKERS = (".git",)
_MANIFESTS = tuple(sorted(PROJECT_MANIFESTS))      # lower-case; compare through ``is_project_root``


def sftp_os(root: str) -> str:
    """``windows`` when SFTP reports the root in drive form (``/C:/...``), else ``posix``."""
    return "windows" if _WINDOWS_ROOT.match(str(root or "").replace("\\", "/")) else "posix"


def _inside(root: str, rel: str) -> str | None:
    import posixpath
    r = str(rel or "").replace("\\", "/")
    if not r or r.startswith("/") or _WINDOWS_ROOT.match(r):
        return None
    full = posixpath.normpath(posixpath.join(root, r))
    base = posixpath.normpath(root)
    return full if full == base or full.startswith(base.rstrip("/") + "/") else None


def gitignore_rules(text: str, base: str) -> list:
    """``[(pattern, dir_only, anchored, base)]`` of a .gitignore (negations left out: a re-included path
    stays out -- the index errs on reading less)."""
    out = []
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "!")):
            continue
        dir_only = line.endswith("/")
        pat = line.rstrip("/")
        out.append((pat.lstrip("/"), dir_only, "/" in pat, base))
    return out


def gitignored(rules: list, rel: str, is_dir: bool) -> bool:
    import fnmatch
    import posixpath
    for pat, dir_only, anchored, base in rules:
        if dir_only and not is_dir:
            continue
        if base and not (rel == base or rel.startswith(base + "/")):
            continue
        sub = rel[len(base) + 1:] if base else rel
        if (anchored and fnmatch.fnmatch(sub, pat)) or (not anchored and fnmatch.fnmatch(posixpath.basename(sub), pat)):
            return True
    return False


async def _sftp_contained(sftp, root: str, full: str) -> bool:
    """``full`` is a regular path under ``root`` once the server resolves it: the file itself is no
    symlink and no linked directory on its way leads outside the root."""
    try:
        if _sftp_is_link(await sftp.lstat(full)):
            return False
        real, base = await sftp.realpath(full), (await sftp.realpath(root)).rstrip("/")
    except (AttributeError, NotImplementedError):
        return True                         # a reader without these calls cannot follow links either
    except Exception:
        return False
    return real == base or real.startswith(base + "/") or (not base and real.startswith("/"))


async def _sftp_bytes(sftp, path: str, cap: int) -> bytes | None:
    async with sftp.open(path, "rb") as f:
        data = await f.read(cap + 1)
    data = data.encode("utf-8") if isinstance(data, str) else bytes(data)
    return None if len(data) > cap else data


async def sftp_repo_root(sftp, path: str) -> str:
    """The repo a remote path belongs to (spec §4.3): the nearest directory at or above it holding
    ``.git``, else the nearest holding a manifest, else the path's own directory."""
    import posixpath
    p = posixpath.normpath(str(path or ".").replace("\\", "/"))
    try:
        names = {e.filename for e in await sftp.readdir(p)}
        start = p
    except Exception:
        start, names = posixpath.dirname(p) or "/", None
    manifest, cur = "", start
    for _ in range(16):
        if names is None or cur != start:
            try:
                names = {e.filename for e in await sftp.readdir(cur)}
            except Exception:
                names = set()
        if names & set(_REPO_MARKERS):
            return cur
        if not manifest and is_project_root(set(names) - {".git"}):
            manifest = cur
        parent = posixpath.dirname(cur.rstrip("/")) or "/"
        if parent == cur:
            break
        cur, names = parent, None
    return manifest or start


# SFTP requests in flight on one connection. Live 2026-11-03 (Mac -> whm-jump, /home/ipw-repo): one request at a
# time listed 1 572 files in 47 s and read 200 files in 206 s (~4 round trips a file) -- a first sync of the kernel
# repo would have taken half an hour. asyncssh pipelines requests on one channel; 32 keeps a slow link full without
# flooding a small server's sftp-server.
SFTP_PARALLEL = 32


async def _gather_bounded(coros, limit: int = SFTP_PARALLEL) -> list:
    import asyncio
    gate = asyncio.Semaphore(limit)

    async def one(c):
        async with gate:
            return await c
    return await asyncio.gather(*(one(c) for c in coros))


async def sftp_list_tree(sftp, root: str, max_files: int = MAX_REPO_FILES) -> dict:
    """Every indexable file under ``root`` with its size and mtime: .gitignore files honoured, dotted /
    dependency / build trees and virtualenvs skipped, symlinks never followed (no loop, nothing outside
    the root). ``{"items": [{path, size, mtime, kind}], "partial": str, "os"}``. Walked level by level:
    every directory of a level (and its .gitignore) is read at once; a directory's rules are known
    before its children are filtered, as in a one-by-one walk."""
    import posixpath
    items: list = []
    excluded: list = []
    partial = ""
    rules: list = []
    level = [""]

    async def listed(rel_dir: str):
        here = posixpath.join(root, rel_dir) if rel_dir else root
        try:
            return rel_dir, here, await sftp.readdir(here)
        except Exception:
            return rel_dir, here, None

    async def ignore_file(here: str):
        try:
            return await _sftp_bytes(sftp, posixpath.join(here, ".gitignore"), 262144)
        except Exception:
            return None

    while level and not (partial and partial.startswith("over ")):
        dirs = sorted(await _gather_bounded([listed(d) for d in level]), key=lambda x: x[0])
        readable = []
        for rel_dir, here, entries in dirs:
            if entries is None:
                partial = partial or f"unreadable directory: {rel_dir or '.'}"
                continue
            names = {e.filename for e in entries}
            if rel_dir and "pyvenv.cfg" in names:
                continue                              # a virtualenv, whatever it is named
            readable.append((rel_dir, here, entries, ".gitignore" in names))
        ignores = await _gather_bounded([ignore_file(here) for _r, here, _e, has in readable if has])
        it = iter(ignores)
        for rel_dir, _here, _entries, has in readable:
            if has:
                data = next(it)
                if data is not None:
                    rules += gitignore_rules(data.decode("utf-8", "replace"), rel_dir)
        level = []
        for rel_dir, _here, entries, _has in readable:
            for e in sorted(entries, key=lambda x: x.filename):
                name = e.filename
                if name in (".", ".."):
                    continue
                rel = f"{rel_dir}/{name}" if rel_dir else name
                kind = getattr(e.attrs, "type", None)
                if kind == _SFTP_LINK:
                    continue
                if kind == _SFTP_DIR:
                    if name.startswith(".") or name in SKIP_DIRS or name.startswith("Program Files") \
                            or gitignored(rules, rel, True):
                        continue
                    level.append(rel)
                    continue
                what = indexable(rel)
                if not what:
                    if excluded_code_path(rel) and not gitignored(rules, rel, False):
                        excluded.append(rel)
                    continue
                if gitignored(rules, rel, False):
                    continue
                if len(items) >= max_files:
                    partial = f"over {max_files} files"
                    level = []
                    break
                items.append({"path": rel, "size": int(getattr(e.attrs, "size", 0) or 0),
                              "mtime": float(getattr(e.attrs, "mtime", 0) or 0), "kind": what})
            if partial.startswith("over "):
                break
    items.sort(key=lambda i: i["path"])
    excluded.sort()
    if excluded:
        note = ("excluded non-indexable: " + ", ".join(excluded[:20])
                + (f" +{len(excluded) - 20}" if len(excluded) > 20 else ""))
        partial = f"{partial}; {note}" if partial else note
    return {"items": items, "partial": partial, "excluded": excluded, "os": sftp_os(root)}


async def sftp_read_many(sftp, root: str, paths: list, max_bytes: int = MAX_FILE_BYTES,
                         batch_bytes: int = 8_388_608) -> dict:
    """The files' bytes, each at most ``max_bytes``, the batch at most ``batch_bytes`` -- what does not fit
    is named in ``rest``; a file over the cap, not indexable, outside the root or unreadable is named in
    ``skipped``. ``{"files": {rel: bytes}, "skipped", "rest", "os"}``."""
    files: dict = {}
    skipped: list = []
    rest: list = []
    used = 0
    todo: list = []
    for rel in paths or []:
        full = _inside(root, str(rel))
        if full is None or not indexable(str(rel)):
            skipped.append(rel)
        else:
            todo.append((rel, full))

    async def one(rel, full):
        if not await _sftp_contained(sftp, root, full):
            return rel, None
        try:
            return rel, await _sftp_bytes(sftp, full, max_bytes)
        except Exception:
            return rel, None

    # read SFTP_PARALLEL files at once, a slice at a time: the batch cap is checked between slices (a batch may
    # end one slice over it, as a one-by-one read could end one file over it)
    for i in range(0, len(todo), SFTP_PARALLEL):
        if used >= batch_bytes:
            rest += [rel for rel, _full in todo[i:]]
            break
        for rel, data in await _gather_bounded([one(rel, full) for rel, full in todo[i:i + SFTP_PARALLEL]]):
            if data is None:
                skipped.append(rel)
            else:
                files[rel] = data
                used += len(data)
    return {"files": files, "skipped": skipped, "rest": rest, "os": sftp_os(root)}


async def sftp_read_meta(sftp, root: str) -> dict:
    """What identifies the repo and resolves its imports: ``.git/HEAD`` / ``config`` / ``packed-refs``
    and the ref HEAD names, ``/etc/machine-id``, the resolution configs at the root -- never ``setup.py``
    (code to execute) and never anything else. ``{"files": {path: bytes}, "os"}``."""
    import posixpath
    files: dict = {}

    async def grab(rel: str, full: str) -> bytes | None:
        # a symlink is never followed: a link named like a config or a git file could point anywhere
        if full != "/etc/machine-id" and not await _sftp_contained(sftp, root, full):
            return None
        try:
            data = await _sftp_bytes(sftp, full, 262144)
        except Exception:
            return None
        if data is not None:
            files[rel] = data
        return data
    head = await grab(".git/HEAD", posixpath.join(root, ".git/HEAD"))
    for rel in (".git/config", ".git/packed-refs"):
        await grab(rel, posixpath.join(root, rel))
    if ".git/config" in files:      # only the origin URL leaves the server, never the raw config (credentials)
        remote = git_identity({".git/config": files[".git/config"]})["remote"]
        files[".git/config"] = (f'[remote "origin"]\n\turl = {remote}\n' if remote else "").encode("utf-8")
    m = re.match(rb"ref:\s*(refs/\S+)", head or b"")
    if m:
        ref = m.group(1).decode("utf-8", "replace")
        if _inside(posixpath.join(root, ".git"), ref):
            await grab(f".git/{ref}", posixpath.join(root, ".git", ref))
    await grab("/etc/machine-id", "/etc/machine-id")
    try:
        names = [e.filename for e in await sftp.readdir(root)]
    except Exception:
        names = []
    for name in names:
        if indexable(name) == "config":
            await grab(name, posixpath.join(root, name))
    return {"files": files, "os": sftp_os(root)}


def _sftp_is_link(attrs) -> bool:
    """An SFTP entry is a symlink (the v4+ ``type`` field, else the mode bits of ``permissions``)."""
    import stat as _stat
    if getattr(attrs, "type", None) == _SFTP_LINK:
        return True
    perm = getattr(attrs, "permissions", None)
    return isinstance(perm, int) and _stat.S_ISLNK(perm)
