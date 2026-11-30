"""Parse source and config files into semantic chunks."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import re
import tomllib
import warnings
from pathlib import PurePosixPath

import yaml

from docheal.models import CodeChunk

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "websocket"}
FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)


class ParseError(ValueError):
    pass


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="surrogateescape")).hexdigest()[:20]


def parse_file(path: str, text: str) -> list[CodeChunk]:
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    if path.endswith(".py"):
        return parse_python(path, text)
    return parse_config(path, text)


# --------------------------------------------------------------------------- Python


def _strip_docstrings(node: ast.AST) -> ast.AST:
    for child in ast.walk(node):
        if isinstance(child, (ast.ClassDef, ast.Module, *FUNCTION_NODES)):
            body = child.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                if isinstance(body[0].value.value, str):
                    child.body = body[1:] or [ast.Pass()]
    return node


def _walk_scope(node: ast.AST):
    """Walk a function body without descending into nested class definitions."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, ast.ClassDef):
            continue
        yield child
        stack.extend(ast.iter_child_nodes(child))


def _normalise_locals(func: ast.AST) -> ast.AST:
    """Rename local variables to placeholders so a pure local rename is not a change."""
    declared: set[str] = set()
    for n in _walk_scope(func):
        if isinstance(n, (ast.Global, ast.Nonlocal)):
            declared.update(n.names)
        elif isinstance(n, ast.arg):
            declared.add(n.arg)
    stores = sorted(
        (
            n for n in _walk_scope(func)
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store) and n.id not in declared
        ),
        key=lambda n: (n.lineno, n.col_offset),
    )
    mapping: dict[str, str] = {}
    for n in stores:
        mapping.setdefault(n.id, f"__local{len(mapping)}")
    for n in _walk_scope(func):
        if isinstance(n, ast.Name) and n.id in mapping:
            n.id = mapping[n.id]
    return func


def fingerprint_node(node: ast.AST) -> str:
    clone = _strip_docstrings(copy.deepcopy(node))
    if isinstance(clone, FUNCTION_NODES):
        _normalise_locals(clone)
    return digest(ast.dump(clone, include_attributes=False))


def signature_of(node: ast.AST) -> str:
    decorators = "".join(f"@{ast.unparse(d)}\n" for d in getattr(node, "decorator_list", []))
    if isinstance(node, ast.ClassDef):
        bases = [ast.unparse(b) for b in node.bases] + [ast.unparse(k) for k in node.keywords]
        return f"{decorators}class {node.name}({', '.join(bases)})"
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{decorators}{prefix} {node.name}({ast.unparse(node.args)}){returns}"


def _const_str(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _call_attr(node: ast.AST) -> str:
    func = node.func if isinstance(node, ast.Call) else node
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _function_facts(node: ast.FunctionDef | ast.AsyncFunctionDef) -> tuple[str | None, list[str]]:
    """Detect endpoints / CLI commands and collect extra names docs might mention."""
    kind, names = None, []
    for dec in node.decorator_list:
        attr = _call_attr(dec)
        args = dec.args if isinstance(dec, ast.Call) else []
        first = _const_str(args[0]) if args else None
        if first and first.startswith("/") and (attr in HTTP_METHODS or attr in ("route", "api_route")):
            kind = "endpoint"
            methods = [attr.upper()]
            if attr in ("route", "api_route"):
                methods = ["GET"]
                for kw in dec.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                        methods = [m.upper() for m in map(_const_str, kw.value.elts) if m]
            names += [first, *[f"{m} {first}" for m in methods]]
        elif attr in ("command", "group"):
            kind = kind or "cli_command"
            names.append(first or node.name.replace("_", "-"))
        elif attr in ("option", "argument"):
            names += [s for s in map(_const_str, args) if s and s.startswith("-")]

    for n in ast.walk(node):
        if isinstance(n, ast.Call):
            attr = _call_attr(n)
            first = _const_str(n.args[0]) if n.args else None
            if attr == "add_argument":
                kind = kind or "cli_command"
                names += [s for s in map(_const_str, n.args) if s and s.startswith("-")]
            elif attr == "add_parser" and first:
                kind = kind or "cli_command"
                names.append(first)
            elif first and re.fullmatch(r"[A-Z][A-Z0-9_]{2,}", first):
                if attr in ("getenv", "get"):
                    names.append(first)  # environment variable read
        elif isinstance(n, ast.Subscript) and ast.unparse(n.value) == "os.environ":
            key = _const_str(n.slice)
            if key:
                names.append(key)

    # Typer: option names come from parameter names.
    if kind == "cli_command":
        params = node.args.args + node.args.kwonlyargs
        defaults = node.args.defaults + node.args.kw_defaults
        if any(d is not None and "typer." in ast.unparse(d) for d in defaults) or any(
            p.annotation is not None and "typer." in ast.unparse(p.annotation) for p in params
        ):
            names += ["--" + p.arg.replace("_", "-") for p in params]
    return kind, names


def _node_source(lines: list[str], node: ast.AST) -> tuple[str, int, int]:
    start = min([node.lineno, *[d.lineno for d in getattr(node, "decorator_list", [])]])
    end = node.end_lineno or node.lineno
    return "\n".join(lines[start - 1 : end]), start, end


def _module_statements(body: list[ast.stmt]):
    """Top-level statements, including those inside `if` / `try` blocks."""
    for node in body:
        if isinstance(node, ast.If):
            yield from _module_statements(node.body + node.orelse)
        elif isinstance(node, ast.Try):
            handlers = [s for h in node.handlers for s in h.body]
            yield from _module_statements(node.body + handlers + node.orelse + node.finalbody)
        else:
            yield node


def parse_python(path: str, text: str) -> list[CodeChunk]:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError) as exc:
        raise ParseError(f"{path}: {exc}") from exc
    lines = text.split("\n")
    chunks: dict[str, CodeChunk] = {}

    def add(chunk: CodeChunk) -> None:
        # Property setters, overloads and conditional redefinitions share one id.
        old = chunks.get(chunk.id)
        if old:
            old.source += "\n\n" + chunk.source
            old.signature += "\n" + chunk.signature
            old.fingerprint = digest(old.fingerprint + chunk.fingerprint)
            old.names = list(dict.fromkeys(old.names + chunk.names))
            old.end_line = max(old.end_line, chunk.end_line)
        else:
            chunks[chunk.id] = chunk

    def add_function(node, owner: str | None) -> None:
        qualname = f"{owner}.{node.name}" if owner else node.name
        kind, extra = _function_facts(node)
        names = [qualname] if owner else []
        if node.name == "__init__" and owner:
            names.append(owner.rsplit(".", 1)[-1])
        elif not node.name.startswith("__"):
            names.append(node.name)
        source, start, end = _node_source(lines, node)
        add(CodeChunk(
            id=f"{path}::{qualname}", path=path, qualname=qualname,
            kind=kind or ("method" if owner else "function"),
            signature=signature_of(node), docstring=ast.get_docstring(node) or "",
            source=source, start_line=start, end_line=end,
            fingerprint=fingerprint_node(node), names=list(dict.fromkeys(names + extra)),
        ))

    def add_class(node: ast.ClassDef, owner: str | None) -> None:
        qualname = f"{owner}.{node.name}" if owner else node.name
        shell = copy.deepcopy(node)
        shell.body = [s for s in shell.body if not isinstance(s, (ast.ClassDef, *FUNCTION_NODES))]
        shell.body = shell.body or [ast.Pass()]
        bases = " ".join(ast.unparse(b) for b in node.bases)
        is_config = node.name.endswith(("Config", "Settings")) or "BaseSettings" in bases
        fields = [
            s.target.id for s in node.body
            if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)
        ]
        _, start, end = _node_source(lines, node)
        skipped: set[int] = set()
        for s in node.body:
            if isinstance(s, (ast.ClassDef, *FUNCTION_NODES)):
                _, s_start, s_end = _node_source(lines, s)
                skipped.update(range(s_start, s_end + 1))
        source = "\n".join(lines[i - 1] for i in range(start, end + 1) if i not in skipped)
        add(CodeChunk(
            id=f"{path}::{qualname}", path=path, qualname=qualname,
            kind="config" if is_config else "class", signature=signature_of(node),
            docstring=ast.get_docstring(node) or "", source=source,
            start_line=start, end_line=end, fingerprint=fingerprint_node(shell),
            names=list(dict.fromkeys([node.name, qualname, *(fields if is_config else [])])),
        ))
        for s in _module_statements(node.body):
            if isinstance(s, FUNCTION_NODES):
                add_function(s, qualname)
            elif isinstance(s, ast.ClassDef):
                add_class(s, qualname)

    for node in _module_statements(tree.body):
        if isinstance(node, FUNCTION_NODES):
            add_function(node, None)
        elif isinstance(node, ast.ClassDef):
            add_class(node, None)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and re.fullmatch(r"_?[A-Z][A-Z0-9_]+", target.id):
                    source, start, end = _node_source(lines, node)
                    add(CodeChunk(
                        id=f"{path}::{target.id}", path=path, qualname=target.id, kind="constant",
                        signature=source.split("\n")[0], docstring="", source=source,
                        start_line=start, end_line=end,
                        fingerprint=digest(ast.dump(node, include_attributes=False)),
                        names=[target.id],
                    ))
    return list(chunks.values())


# --------------------------------------------------------------------------- Config files


def _flatten(data: dict, prefix: str = "", depth: int = 0):
    for key, value in data.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict) and value and depth < 2:
            yield from _flatten(value, dotted + ".", depth + 1)
        else:
            yield dotted, value


def parse_config(path: str, text: str) -> list[CodeChunk]:
    """One chunk per configuration key (nested keys are joined with dots)."""
    name = PurePosixPath(path).name
    try:
        if name.startswith(".env"):
            pairs = re.findall(r"^\s*(?:export\s+)?([A-Za-z_]\w*)\s*=(.*)$", text, re.MULTILINE)
            data = {k: v.strip() for k, v in pairs}
            items = list(data.items())
        else:
            if name.endswith(".json"):
                data = json.loads(text)
            elif name.endswith(".toml"):
                data = tomllib.loads(text)
            else:
                data = yaml.safe_load(text)
            items = list(_flatten(data)) if isinstance(data, dict) else []
    except (ValueError, yaml.YAMLError, RecursionError) as exc:
        raise ParseError(f"{path}: {exc}") from exc

    lines = text.split("\n")
    chunks = []
    for key, value in items:
        leaf = key.rsplit(".", 1)[-1]
        line = next(
            (i for i, raw in enumerate(lines, 1)
             if re.match(rf"""\s*(?:export\s+)?["']?{re.escape(leaf)}["']?\s*[:=]""", raw)), 1,
        )
        rendered = f"{key} = {json.dumps(value, default=str, sort_keys=True)}"
        chunks.append(CodeChunk(
            id=f"{path}::{key}", path=path, qualname=key, kind="config", signature=rendered[:300],
            docstring="", source=rendered[:4000], start_line=line, end_line=line,
            fingerprint=digest(rendered), names=list(dict.fromkeys([key, leaf])),
        ))
    return chunks
