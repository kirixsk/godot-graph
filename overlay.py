"""Adds Godot scenes, resources, shaders and string-id links to a graphify graph.

overlay.py ROOT BASE_GRAPH OUT_GRAPH [PROJECT]   (file list on stdin, NUL separated)
PROJECT is the Godot project's folder inside ROOT, if it is not ROOT itself.
"""
import csv
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import tree_sitter_c_sharp
from graphify.ids import make_id
from tree_sitter import Language, Parser, Query, QueryCursor

STR = re.compile(r'"((?:[^"\\]|\\.)*)"')
HEAD = re.compile(r"^\[(\w+)(.*)\]\s*$")
ATTR = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\w+\("[^"]*"\)|[^\s\]]+)')
FIELD = re.compile(r"^(\w[\w/]*) = (.*)")
UID = re.compile(r'uid="?(uid://\w+)')
TYPES = {"class_declaration", "struct_declaration", "record_declaration", "interface_declaration"}


class Overlay:
    def __init__(self, root, graph, files, project=""):
        self.root, self.graph = root, graph
        self.res = f"{project}/" if project else ""  # where res:// starts, relative to root
        path = root / ".godot-graph.json"
        self.rules = json.loads(path.read_text("utf-8")) if path.exists() else {}
        skip = tuple(d.rstrip("/") + "/" for d in self.rules.get("exclude", [self.res + "addons"]))
        self.files = [f for f in files if not f.startswith(skip) and (root / f).is_file()]
        self.known = set(files)
        for x in (*graph["nodes"], *graph["links"]):
            if "\\" in (x.get("source_file") or ""):
                x["source_file"] = x["source_file"].replace("\\", "/")
        self.nodes = {n["id"]: n for n in graph["nodes"]}
        self.base_pairs = {(e["source"], e["target"]) for e in graph["links"]}
        self.edges, self.problems = {}, []
        self.file_node, self.at, self.classes = {}, defaultdict(list), defaultdict(list)
        for n in graph["nodes"]:
            src, loc = n.get("source_file") or "", n.get("source_location") or ""
            if loc == "L1" and n["label"] == src.rsplit("/", 1)[-1]:
                self.file_node[src] = n["id"]
            elif loc:
                self.at[(src, loc)].append(n)
            if "type_path" in (n.get("metadata") or {}):
                self.classes[n["label"]].append(n)
        self.defs = defaultdict(dict)    # resource id -> {kind: node}
        self.attrs = {}                  # (attribute, id) -> class node
        self.fields = []
        self.ids = defaultdict(list)     # class name, or lower-case content id or display name -> nodes
        self.uids = self.read_uids()

    # ---- helpers
    def read(self, rel):
        return (self.root / rel).read_text("utf-8-sig", errors="replace")

    def with_suffix(self, *suffixes):
        return [f for f in self.files if f.endswith(suffixes)]

    def node(self, nid, label, rel, line):
        self.nodes.setdefault(nid, {
            "id": nid, "label": label, "norm_label": label.lower(), "file_type": "code",
            "source_file": rel, "source_location": f"L{line}", "_origin": "godot"})
        return nid

    def file(self, rel):
        if rel not in self.file_node:
            self.file_node[rel] = self.node(make_id("godot", rel), rel.rsplit("/", 1)[-1], rel, 1)
        return self.file_node[rel]

    def edge(self, a, b, relation, rel, line, context=None, inferred=False):
        """One edge per node pair, because graphify collapses parallel edges."""
        if not a or not b or a == b or (a, b) in self.base_pairs:
            return
        e = self.edges.get((a, b))
        if e is None:
            self.edges[(a, b)] = {
                "source": a, "target": b, "relation": relation, "source_file": rel, "source_location": f"L{line}",
                "confidence": "INFERRED" if inferred else "EXTRACTED", "confidence_score": 0.8 if inferred else 1.0,
                "weight": 1.0, "_origin": "godot", "context": context or relation}
        elif context and context not in e["context"].split(", "):
            e["context"] += ", " + context

    def problem(self, rel, line, text):
        self.problems.append(f"{rel}:{line}: {text}")

    def read_uids(self):
        uids = {}
        for f in self.with_suffix(".uid"):
            uids[self.read(f).strip()] = f[:-4]
        for f in self.with_suffix(".import", ".tres", ".tscn"):
            with open(self.root / f, encoding="utf-8", errors="replace") as h:
                m = UID.search(h.read(600))
            if m:
                uids[m[1]] = f.removesuffix(".import")
        return uids

    def script_class(self, rel):
        """The class a script file defines: Godot requires it to be named like the file."""
        name = Path(rel).stem
        own = [n for n in self.classes[name] if n["source_file"] == rel]
        return own[0]["id"] if own else self.unique_class(name)

    def unique_class(self, name, namespace=None):
        """graphify keeps one node for a partial class, possibly placed in another of its files."""
        c = [n for n in self.classes[name] if not namespace or n["metadata"].get("namespace") == namespace]
        return c[0]["id"] if len(c) == 1 else None

    def from_res(self, path):
        return self.res + path.removeprefix("res://") if path.startswith("res://") else path

    def target(self, path):
        path = self.from_res(self.uids.get(path, path))
        if path not in self.known or not (self.root / path).is_file():
            return None
        return (self.script_class(path) if path.endswith(".cs") else None) or self.file(path)

    # ---- passes
    def resources(self):
        names = {}
        if self.rules.get("translations"):
            for row in csv.reader(self.read(self.rules["translations"]).splitlines()):
                if len(row) > 1:
                    names[row[0]] = row[1]
        for rel in self.with_suffix(".tres", ".tscn"):
            self.resource(rel, names)

    def resource(self, rel, names):
        me = self.file(rel)
        ext, scripts, paths, connections = {}, {}, {}, []
        file_kind = kind = section = None
        cur, cur_path, rid, title = me, None, None, None
        lines = self.read(rel).splitlines()
        for i, line in enumerate(lines, 1):
            m = HEAD.match(line)
            if m:
                section, a = m[1], {k: v.strip('"') for k, v in ATTR.findall(m[2])}
                if section == "gd_resource":
                    file_kind = a.get("script_class") or a.get("type")
                elif section == "ext_resource":
                    t = self.target(a.get("path", "")) or self.target(a.get("uid", ""))
                    ext[a.get("id")] = (t, Path(a.get("path", "")).stem)
                    if t:
                        self.edge(me, t, "references", rel, i)
                    else:
                        self.problem(rel, i, f"missing file {a.get('path')}")
                elif section == "node":
                    parent = a.get("parent")
                    cur_path = "." if parent is None else a["name"] if parent == "." else f"{parent}/{a['name']}"
                    cur = self.node(make_id("godot", rel, "node", cur_path), a["name"], rel, i)
                    paths[cur_path] = cur
                    self.edge(me, cur, "contains", rel, i)
                    inst = re.search(r'instance=ExtResource\("([^"]+)"\)', m[2])
                    if inst and inst[1] in ext:
                        self.edge(cur, ext[inst[1]][0], "uses", rel, i, "instance")
                elif section == "connection":
                    connections.append((i, a))
                kind = file_kind
                continue
            m = FIELD.match(line)
            if not m:
                continue
            key, value = m[1], m[2]
            for x in re.findall(r'ExtResource\("([^"]+)"\)', value):
                t, stem = ext.get(x, (None, None))
                if key == "script":
                    kind = stem
                    scripts[cur_path] = stem
                if cur != me:
                    self.edge(cur, t, "uses", rel, i, key)
            values = STR.findall(value)
            if section == "resource" and values:
                if key == self.rules.get("id_field"):
                    rid = values[0]
                if key == self.rules.get("name_field"):
                    title = names.get(values[0])
            if values and "ExtResource(" not in value:
                self.fields.append((me, (kind, file_kind), key, values, rel, i))
        if rid:
            self.defs[rid][file_kind] = me
            for name in {rid.lower(), (title or rid).lower()}:
                self.ids[name].append(rel)
            label = f"{rid} ({file_kind}: {title})" if title else f"{rid} ({file_kind})"
            self.nodes[me].update(label=label, norm_label=label.lower())
        for i, a in connections:
            cls = scripts.get(a.get("to"))
            handler = next((n["id"] for (src, _), ns in self.at.items() for n in ns
                            if cls and n["label"] == f"{cls}.{a.get('method')}()"), None)
            self.edge(paths.get(a.get("from")), handler or paths.get(a.get("to")), "references", rel, i,
                      f"signal {a.get('signal')}")

    def shaders(self):
        for rel in self.with_suffix(".gdshader", ".gdshaderinc"):
            me = self.file(rel)
            for i, line in enumerate(self.read(rel).splitlines(), 1):
                m = re.match(r"\s*(?:instance |global )?uniform\s+(?:\w+p\s+)?\w+\s+(\w+)", line)
                if m:
                    self.edge(me, self.node(make_id("godot", rel, m[1]), m[1], rel, i), "defines", rel, i)
                m = re.match(r'\s*#include\s+"([^"]+)"', line)
                if m:
                    self.edge(me, self.target(m[1]), "imports", rel, i)

    def project(self):
        rel, section = self.res + "project.godot", ""
        me = self.file(rel)
        for i, line in enumerate(self.read(rel).splitlines(), 1):
            if line.startswith("["):
                section = line.strip("[] ")
            m = re.match(r'([\w/.]+)="\*?((?:res|uid)://[^"]+)"', line)
            if not m:
                continue
            t = self.target(m[2])
            self.edge(me, t, "references", rel, i, f"autoload {m[1]}" if section == "autoload" else m[1])
            if not t:
                self.problem(rel, i, f"missing file {m[2]}")

    def owner(self, node, rel):
        """The graph node of the innermost declaration around a syntax node."""
        while node is not None:
            name = node.child_by_field_name("name")
            if name is not None and node.type.endswith("_declaration"):
                text = name.text.decode()
                for n in self.at.get((rel, f"L{node.start_point[0] + 1}"), ()):
                    if re.search(rf"\b{re.escape(text)}\b", n["label"]):
                        return n["id"]
                if node.type in TYPES:
                    t = self.unique_class(text, self.namespace(node))
                    if t:
                        return t
            node = node.parent
        return self.file_node.get(rel)

    @staticmethod
    def namespace(node):
        while node.parent is not None:
            node = node.parent
        for c in node.children:
            if c.type in ("file_scoped_namespace_declaration", "namespace_declaration"):
                return c.child_by_field_name("name").text.decode()
        return None

    def csharp(self):
        lang = Language(tree_sitter_c_sharp.language())
        parser = Parser(lang)
        cursor = QueryCursor(Query(lang, "(string_literal) @s (interpolated_string_expression) @i"))
        for rel in self.with_suffix(".cs"):
            data = self.read(rel).encode()
            if b'"' not in data:
                continue
            caps = cursor.captures(parser.parse(data).root_node)
            for s in caps.get("i", ()):
                text = s.text.decode()
                m = re.search(r'"(res://[^"{]*/)[^"/]*\{', text)
                if m:  # a path built at run time: link the folder it reads from
                    folder = self.from_res(m[1])
                    if any(f.startswith(folder) for f in self.known):
                        nid = self.node(make_id("godot", "dir", folder), folder, folder, 1)
                        self.edge(self.owner(s, rel), nid, "references", rel, s.start_point[0] + 1)
            for s in caps.get("s", ()):
                text, line = s.text.decode()[1:-1], s.start_point[0] + 1
                if text.startswith(("res://", "uid://")):
                    self.edge(self.owner(s, rel), self.target(text), "references", rel, line)
                    continue
                arg = s.parent
                if arg is not None and arg.type == "attribute_argument":
                    attribute = arg.parent.parent
                    decl = attribute.parent.parent
                    if decl.type in TYPES:
                        name = attribute.child_by_field_name("name").text.decode()
                        self.attrs[(name.removesuffix("Attribute"), text)] = self.owner(decl, rel)
                    continue
                if text in self.defs:
                    self.literal(text, self.owner(s, rel), rel, line)

    def literal(self, text, owner, rel, line):
        for t in self.defs[text].values():
            self.edge(owner, t, "references", rel, line, "string id", inferred=True)

    def scripts(self):
        """Python tooling that names content ids, such as generators."""
        for rel in self.with_suffix(".py"):
            for i, line in enumerate(self.read(rel).splitlines(), 1):
                for text in STR.findall(line):
                    if text in self.defs:
                        self.literal(text, self.file(rel), rel, i)

    def links(self):
        refs, ok = self.rules.get("refs", {}), set(self.rules.get("allow", ()))
        for me, kinds, key, values, rel, line in self.fields:
            specs = next((refs[f"{k}.{key}"] for k in (*kinds, "*") if f"{k}.{key}" in refs), ())
            for v in values if specs else ():
                found = False
                for spec in specs:
                    how, arg = spec.split(":", 1)
                    if how == "attr":
                        t = self.attrs.get((arg, v))
                    elif how == "def":
                        t = self.defs.get(v, {}).get(arg)
                    elif how == "path":
                        t = self.target(arg.replace("{}", v))
                    else:
                        raise SystemExit(f"unknown rule '{spec}' for {key}: use attr:, def: or path:")
                    found = found or bool(t)
                    self.edge(me, t, "uses", rel, line, key)
                if not found and v and v not in ok:
                    self.problem(rel, line, f'{key} = "{v}" matches no {" or ".join(specs)}')

    def class_names(self):
        for name, found in self.classes.items():
            top = [n["id"] for n in found if n["metadata"]["type_path"] == name]
            if top:
                self.ids[name] = top + self.ids.get(name, [])

    def run(self):
        for step in (self.resources, self.shaders, self.project, self.csharp, self.scripts, self.links, self.class_names):
            step()
        self.graph["nodes"] = list(self.nodes.values())
        self.graph["links"] += self.edges.values()
        return self.graph


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value), "utf-8")
    for attempt in range(50):
        try:
            return os.replace(tmp, path)  # readers never see a half-written graph
        except PermissionError:  # Windows: another process is reading the old file
            if attempt == 49:
                raise
            time.sleep(0.1)


if __name__ == "__main__":
    root, base, out = map(Path, sys.argv[1:4])
    files = sys.stdin.buffer.read().decode("utf-8", "surrogateescape").split("\0")
    o = Overlay(root, json.loads(base.read_text("utf-8")), files, *sys.argv[4:5])
    save(out, o.run())
    save(out.with_name("problems.json"), o.problems)
    save(out.with_name("ids.json"), o.ids)
