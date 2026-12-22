"""Apply a patch to one document of a YAML file, keeping comments and layout (api.md "Pull requests").

**Approach.** PyYAML (already a dependency) composes the file into nodes that carry their exact
start and end positions. Each change is made as a text edit of the smallest node or entry it
touches: a scalar is replaced in place (its quoting style kept when it can be), a new key is
appended after the mapping's last line at the mapping's indentation, a list item is inserted at the
list's dash column, a removed entry loses its lines. Everything else in the file, comments, key
order, quoting, blank lines and the other documents included, stays byte for byte. New values are
rendered by PyYAML with the indentation detected in the document (mapping step, and whether
sequences under a key are indented or written kubectl-style at the key's column).

When an edit cannot be made in place (a flow collection is re-rendered whole; anchors, aliases or
merge keys anywhere in the document; an empty value; a layout these rules do not cover), the edit
moves up to the parent node, and at the top the whole document is rewritten from its patched
value, losing the comments inside that document only (`kept_formatting` is then False).

**Safety net.** The result is parsed again: the edited document must equal the patched value and
every other document must be unchanged, or the edit falls back to the rewrite, which is checked
the same way. ruamel.yaml's round-trip mode was the alternative; it re-serialises the whole file
(indentation, quoting, line width), which makes review diffs noisy, and it would be a new pinned
dependency with a C extension. Byte-exact edits plus this check need neither.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

import yaml
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from kubepulse.remediation.gitops.jsonpatch import (
    PatchError,
    apply,
    apply_one,
    format_pointer,
    json_equal,
    parse_pointer,
    primitives,
    resolve,
)
from kubepulse.snapshot.formats import api_group

MERGE_TAG: Final = "tag:yaml.org,2002:merge"
NULL_TAG: Final = "tag:yaml.org,2002:null"
WIDTH: Final = 1 << 16  # never fold long scalars


class YamlEditError(ValueError):
    """The file cannot be parsed, or the edited file does not parse back to the patched document."""


class _Unsupported(Exception):
    """This edit cannot be made in place; the caller edits the parent instead."""


@dataclass(frozen=True)
class Match:
    """Where the target object is: the YAML document (0-based) and the pointer tokens inside it
    (`()` for the document itself, `("items", "3")` inside a `kind: List`)."""

    document: int
    prefix: tuple[str, ...] = ()


@dataclass(frozen=True)
class EditResult:
    text: str
    kept_formatting: bool


# ---------------------------------------------------------------- documents


def load_documents(text: str) -> list[Any]:
    """Every document of a YAML file (PyYAML safe loader); YamlEditError when it does not parse."""
    try:
        return list(yaml.safe_load_all(_normalize(text)[1]))
    except yaml.YAMLError as exc:
        raise YamlEditError(f"the file is not valid YAML ({exc.__class__.__name__})") from None


def _is_target(doc: Any, target: Mapping[str, Any]) -> bool:
    if not isinstance(doc, Mapping):
        return False
    metadata = doc.get("metadata")
    if not isinstance(metadata, Mapping):
        return False
    if doc.get("kind") != target.get("kind") or metadata.get("name") != target.get("name"):
        return False
    if api_group(str(doc.get("apiVersion") or "")) != api_group(str(target.get("apiVersion") or "")):
        return False
    namespace = metadata.get("namespace")
    # No namespace in the file: Kustomize or the Argo CD destination sets it.
    return namespace in (None, "") or namespace == (target.get("namespace") or None)


def _identity(doc: Any) -> tuple[Any, Any, Any]:
    """(kind, metadata.name, metadata.namespace) of a document; `apiVersion` may change in a patch."""
    if not isinstance(doc, Mapping):
        return (None, None, None)
    metadata = doc.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    return (doc.get("kind"), metadata.get("name"), metadata.get("namespace") or None)


def find_documents(docs: Sequence[Any], target: Mapping[str, Any]) -> list[Match]:
    """Documents (and items of `kind: List` documents) that declare the patch target."""
    found: list[Match] = []
    for index, doc in enumerate(docs):
        if _is_target(doc, target):
            found.append(Match(index))
        elif isinstance(doc, Mapping) and doc.get("kind") == "List" and isinstance(doc.get("items"), list):
            for position, item in enumerate(doc["items"]):
                if _is_target(item, target):
                    found.append(Match(index, ("items", str(position))))
    return found


# ---------------------------------------------------------------- text helpers


def _normalize(text: str) -> tuple[str, str, bool]:
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    body = text[len(bom) :]
    crlf = "\r\n" in body
    return bom, body.replace("\r\n", "\n"), crlf


def _restore(bom: str, body: str, crlf: bool) -> str:
    return bom + (body.replace("\n", "\r\n") if crlf else body)


def _line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def _line_end(text: str, index: int) -> int:
    end = text.find("\n", index)
    return len(text) if end < 0 else end


def _column(text: str, index: int) -> int:
    return index - _line_start(text, index)


def _alone(text: str, index: int) -> bool:
    """Only white space before `index` on its line."""
    return text[_line_start(text, index) : index].strip() == ""


def _rest_is_blank(text: str, index: int) -> bool:
    rest = text[index : _line_end(text, index)].strip()
    return rest == "" or rest.startswith("#")


def _indent_lines(lines: Sequence[str], column: int) -> str:
    """The first line as is, the others indented to `column` (empty lines stay empty)."""
    pad = " " * column
    return "\n".join([lines[0], *[(pad + line) if line else "" for line in lines[1:]]])


# ---------------------------------------------------------------- nodes


def _compose(text: str) -> list[Node]:
    try:
        return list(yaml.compose_all(text, Loader=yaml.SafeLoader))
    except yaml.YAMLError as exc:
        raise YamlEditError(f"the file is not valid YAML ({exc.__class__.__name__})") from None


def _empty_null(node: Node) -> bool:
    """An implicit empty value (`key:` with nothing after it), whose marks are not reliable."""
    return isinstance(node, ScalarNode) and node.tag == NULL_TAG and node.value == ""


def _shared_or_merged(root: Node) -> bool:
    """Anchors and aliases (one node reached twice) or merge keys anywhere in the document."""
    seen: set[int] = set()
    stack = [root]
    while stack:
        node = stack.pop()
        if id(node) in seen:
            return True
        seen.add(id(node))
        if isinstance(node, MappingNode):
            for key, value in node.value:
                if key.tag == MERGE_TAG:
                    return True
                stack.extend((key, value))
        elif isinstance(node, SequenceNode):
            stack.extend(node.value)
    return False


def _colon_end(key: Node, text: str) -> int:
    index = key.end_mark.index
    while index < len(text) and text[index] in " \t":
        index += 1
    if index >= len(text) or text[index] != ":":
        raise _Unsupported("no colon after the key")
    return index + 1


def _end(node: Node, text: str) -> int:
    """Where the node's content ends (trailing comments and blank lines excluded)."""
    if isinstance(node, ScalarNode):
        if _empty_null(node):
            raise _Unsupported("empty value")
        end = node.end_mark.index
        if node.style in ("|", ">"):
            while end > node.start_mark.index and text[end - 1] in " \t\n":
                end -= 1
        return end
    if not isinstance(node, MappingNode | SequenceNode):
        raise _Unsupported("unknown node")
    if node.flow_style or not node.value:
        return node.end_mark.index
    if isinstance(node, MappingNode):
        key, value = node.value[-1]
        return _colon_end(key, text) if _empty_null(value) else _end(value, text)
    return _end(node.value[-1], text)


def _dash(item: Node, text: str) -> int | None:
    """The index of the `-` that starts a block sequence item."""
    index = item.start_mark.index - 1
    while index >= 0 and text[index] in " \t\n":
        index -= 1
    return index if index >= 0 and text[index] == "-" else None


@dataclass(frozen=True)
class _Slot:
    node: Node
    parent: Node | None = None
    key: Node | None = None  # the key node, for a mapping entry


def _navigate(root: Node, tokens: Sequence[str]) -> _Slot:
    slot = _Slot(root)
    for token in tokens:
        node = slot.node
        if isinstance(node, MappingNode):
            found: _Slot | None = None
            for key, value in node.value:  # the last duplicate wins, as when loading
                if isinstance(key, ScalarNode) and key.value == token:
                    found = _Slot(value, node, key)
            if found is None:
                raise _Unsupported("key not found in the text")
            slot = found
        elif isinstance(node, SequenceNode):
            if not token.isdigit() or int(token) >= len(node.value):
                raise _Unsupported("index not found in the text")
            slot = _Slot(node.value[int(token)], node)
        else:
            raise _Unsupported("not a collection")
    return slot


def _flow(node: Node | None) -> bool:
    return isinstance(node, MappingNode | SequenceNode) and bool(node.flow_style)


# ---------------------------------------------------------------- rendering


@dataclass(frozen=True)
class _Style:
    indent: int = 2  # mapping indentation step
    sequence_offset: int = 0  # columns a block sequence under a key is indented by (0: kubectl style)


def _detect_style(root: Node, text: str) -> _Style:
    indent: int | None = None
    offset: int | None = None
    stack = [root]
    while stack and (indent is None or offset is None):
        node = stack.pop()
        if isinstance(node, SequenceNode):
            stack.extend(node.value)
        if not isinstance(node, MappingNode) or node.flow_style:
            continue
        for key, value in node.value:
            stack.append(value)
            line = key.start_mark.line
            if isinstance(value, MappingNode) and not value.flow_style and value.value and indent is None:
                first = value.value[0][0]
                if first.start_mark.line > line and first.start_mark.column > key.start_mark.column:
                    indent = first.start_mark.column - key.start_mark.column
            if isinstance(value, SequenceNode) and not value.flow_style and value.value and offset is None:
                dash = _dash(value.value[0], text)
                if dash is not None and _column(text, dash) >= key.start_mark.column:
                    offset = _column(text, dash) - key.start_mark.column
    return _Style(min(max(indent or 2, 2), 9), offset or 0)


class _KubectlDumper(yaml.SafeDumper):
    """PyYAML's default: a sequence under a key at the key's column."""


class _IndentedDumper(yaml.SafeDumper):
    """A sequence under a key indented by the mapping step."""

    def increase_indent(self, flow: bool = False, indentless: bool = False) -> None:
        super().increase_indent(flow, False)


def _strip_end(out: str) -> str:
    if out.endswith("\n...\n"):
        out = out[: -len("\n...\n")]
    return out.rstrip("\n")


def _block(value: Any, style: _Style) -> list[str]:
    dumper = _IndentedDumper if style.sequence_offset > 0 else _KubectlDumper
    out = yaml.dump(
        value,
        Dumper=dumper,
        default_flow_style=False,
        sort_keys=False,
        allow_unicode=True,
        width=WIDTH,
        indent=style.indent,
    )
    return _strip_end(out).split("\n")


def _loads_as(text: str, value: Any) -> bool:
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError:
        return False
    return json_equal(loaded, value)


def _scalar(value: Any, style: str | None = None) -> str:
    """One-line text of a scalar, in the original quoting style when it still reads back."""
    candidates: list[str] = []
    if isinstance(value, str):
        if style == '"':
            candidates.append(json.dumps(value, ensure_ascii=False))
        elif style == "'" and "\n" not in value:
            candidates.append("'" + value.replace("'", "''") + "'")
    plain = _strip_end(yaml.safe_dump(value, default_flow_style=True, allow_unicode=True, width=WIDTH))
    if "\n" not in plain:
        candidates.append(plain)
    if isinstance(value, str):
        candidates.append(json.dumps(value, ensure_ascii=False))
    for text in candidates:
        if _loads_as(text, value):
            return text
    raise _Unsupported("no one-line form of the scalar")


def _flow_text(value: Any) -> str:
    out = _strip_end(
        yaml.safe_dump(value, default_flow_style=True, allow_unicode=True, width=WIDTH, sort_keys=False)
    )
    if "\n" in out or not _loads_as(out, value):
        raise _Unsupported("no one-line flow form")
    return out


def _item_lines(value: Any, style: _Style) -> list[str]:
    """A value written after `- ` (its first line) or as a mapping value."""
    if isinstance(value, dict | list):
        return [_flow_text(value)] if not value else _block(value, style)
    return [_scalar(value)]


# ---------------------------------------------------------------- edits


def _splice(text: str, start: int, end: int, new: str) -> str:
    return text[:start] + new + text[end:]


def _replace(text: str, slot: _Slot, value: Any, style: _Style) -> str:
    node, parent = slot.node, slot.parent
    if parent is None or _flow(parent):
        raise _Unsupported("the root, or inside a flow collection")
    collection = isinstance(value, dict | list)
    if isinstance(node, ScalarNode) and not _empty_null(node) and node.style not in ("|", ">"):
        if not collection:
            return _splice(text, node.start_mark.index, node.end_mark.index, _scalar(value, node.style))
    elif _flow(node) and collection and isinstance(node, MappingNode | SequenceNode) and node.value:
        # A non-empty flow collection keeps its style; an empty one (`labels: {}`) becomes a block.
        return _splice(text, node.start_mark.index, node.end_mark.index, _flow_text(value))
    if isinstance(parent, MappingNode):
        key = slot.key
        assert key is not None  # noqa: S101 - a mapping slot always has its key
        end = _colon_end(key, text) if _empty_null(node) else _end(node, text)
        if not _rest_is_blank(text, end):
            raise _Unsupported("something follows the value on its line")
        lines = _block({"k": value}, style)
        if not lines[0].startswith("k:"):
            raise _Unsupported("unexpected rendering")
        lines[0] = text[key.start_mark.index : key.end_mark.index] + lines[0][1:]
        return _splice(text, key.start_mark.index, end, _indent_lines(lines, key.start_mark.column))
    if _empty_null(node):
        raise _Unsupported("empty list item")
    end = _end(node, text)
    if not _rest_is_blank(text, end):
        raise _Unsupported("something follows the item on its line")
    lines = _item_lines(value, style)
    return _splice(text, node.start_mark.index, end, _indent_lines(lines, node.start_mark.column))


def _add(text: str, root: Node, tokens: Sequence[str], value: Any, style: _Style) -> str:
    parent_slot = _navigate(root, tokens[:-1])
    parent, segment = parent_slot.node, tokens[-1]
    if _flow(parent) or not isinstance(parent, MappingNode | SequenceNode) or not parent.value:
        raise _Unsupported("a flow, empty or scalar parent")
    if isinstance(parent, MappingNode):
        if any(isinstance(k, ScalarNode) and k.value == segment for k, _ in parent.value):
            return _replace(text, _navigate(root, tokens), value, style)
        anchor = _end(parent, text)
        if not _rest_is_blank(text, anchor):
            raise _Unsupported("something follows the mapping on its last line")
        column = parent.value[0][0].start_mark.column
        lines = _block({segment: value}, style)
        insert = "\n" + " " * column + _indent_lines(lines, column)
        position = _line_end(text, anchor)
        return _splice(text, position, position, insert)
    size = len(parent.value)
    index = size if segment == "-" else int(segment)
    first = _dash(parent.value[0], text)
    if first is None or any(_empty_null(item) for item in parent.value):
        raise _Unsupported("a sequence without plain dashes")
    column = _column(text, first)
    lines = _item_lines(value, style)
    item = "- " + _indent_lines(lines, column + 2)
    if index >= size:
        anchor = _end(parent, text)
        if not _rest_is_blank(text, anchor):
            raise _Unsupported("something follows the sequence on its last line")
        position = _line_end(text, anchor)
        return _splice(text, position, position, "\n" + " " * column + item)
    dash = _dash(parent.value[index], text)
    if dash is None or not _alone(text, dash):
        raise _Unsupported("the item does not start its line")
    position = _line_start(text, dash)
    return _splice(text, position, position, " " * column + item + "\n")


def _remove_lines(text: str, start: int, end: int) -> str:
    """Remove the lines from the one holding `start` through the one holding `end`."""
    if not _rest_is_blank(text, end):
        raise _Unsupported("something follows the entry on its line")
    stop = _line_end(text, end)
    return text[: _line_start(text, start)] + text[stop + 1 if stop < len(text) else stop :]


def _remove(text: str, root: Node, tokens: Sequence[str]) -> str:
    parent = _navigate(root, tokens[:-1]).node
    segment = tokens[-1]
    if _flow(parent) or not isinstance(parent, MappingNode | SequenceNode) or len(parent.value) < 2:
        raise _Unsupported("a flow parent, or the last entry (the parent becomes empty)")
    if isinstance(parent, MappingNode):
        positions = [
            i for i, (k, _) in enumerate(parent.value) if isinstance(k, ScalarNode) and k.value == segment
        ]
        if not positions:
            raise _Unsupported("key not found in the text")
        at = positions[-1]
        key, value = parent.value[at]
        end = _colon_end(key, text) if _empty_null(value) else _end(value, text)
        if _alone(text, key.start_mark.index):
            return _remove_lines(text, key.start_mark.index, end)
        if at + 1 < len(parent.value):  # the first key of a list item (`- name: x`)
            return _splice(text, key.start_mark.index, parent.value[at + 1][0].start_mark.index, "")
        raise _Unsupported("the entry shares its line")
    item = parent.value[int(segment)]
    if _empty_null(item):
        raise _Unsupported("empty list item")
    dash = _dash(item, text)
    if dash is None or not _alone(text, dash):
        raise _Unsupported("the item does not start its line")
    return _remove_lines(text, dash, _end(item, text))


def _edit(text: str, document: int, op: str, tokens: list[str], value: Any) -> str:
    """One primitive on the text, in place, or _Unsupported."""
    if not tokens:
        raise _Unsupported("the whole document")
    root = _compose(text)[document]
    style = _detect_style(root, text)
    if op == "remove":
        return _remove(text, root, tokens)
    if op == "add":
        return _add(text, root, tokens, value, style)
    return _replace(text, _navigate(root, tokens), value, style)


def _edit_up(text: str, document: int, prim: Mapping[str, Any], state: Any) -> str:
    """One primitive, moving up to the parent (replaced by its patched value) when it cannot be
    made in place. `state` is the whole document after this primitive. _Unsupported at the top."""
    op, tokens, value = str(prim["op"]), parse_pointer(str(prim["path"])), prim.get("value")
    while True:
        try:
            return _edit(text, document, op, tokens, value)
        except _Unsupported:
            if not tokens:
                raise
            tokens = tokens[:-1]
            op, value = "replace", resolve(state, tokens)


def _rewrite(text: str, document: int, value: Any) -> str:
    """The whole document replaced by its patched value (its own comments are lost)."""
    root = _compose(text)[document]
    style = _detect_style(root, text)
    try:
        if _shared_or_merged(root):  # an alias's marks are its anchor's, elsewhere in the text
            raise _Unsupported("aliases")
        end = _end(root, text)
    except _Unsupported:
        end = root.end_mark.index
        while end > root.start_mark.index and text[end - 1] in " \t\n":
            end -= 1
    rendered = "\n".join(_block(value, style))
    start = root.start_mark.index
    if _column(text, start) != 0:
        rendered = "\n" + rendered
    return _splice(text, start, end, rendered)


def _verify(text: str, docs: Sequence[Any], document: int, expected: Any) -> bool:
    try:
        fresh = list(yaml.safe_load_all(text))
    except yaml.YAMLError:
        return False
    if len(fresh) != len(docs):
        return False
    return all(
        json_equal(got, expected if index == document else want)
        for index, (got, want) in enumerate(zip(fresh, docs, strict=True))
    )


def apply_patch(text: str, match: Match, ops: Sequence[Mapping[str, Any]]) -> EditResult:
    """The file with `ops` (RFC 6902, relative to the matched object) applied to the matched object.

    Raises `PatchError` when an operation does not apply to the file's document (a missing path, a
    failed `test`), and `YamlEditError` when the file does not parse, the patch changes nothing,
    the patched object's kind, `metadata.name` or `metadata.namespace` differs from the matched
    object's (an `apiVersion` change is allowed), or no edit parses back to the patched document.
    """
    bom, body, crlf = _normalize(text)
    try:
        docs = list(yaml.safe_load_all(body))
    except yaml.YAMLError as exc:
        raise YamlEditError(f"the file is not valid YAML ({exc.__class__.__name__})") from None
    if match.document >= len(docs):
        raise YamlEditError("the document is not in the file")
    original = docs[match.document]
    target = resolve(original, list(match.prefix))
    patched = apply(target, ops)  # PatchError: the operation and why
    if json_equal(patched, target):
        raise YamlEditError("the file already has this change")
    if _identity(patched) != _identity(target):
        raise YamlEditError(
            "the patch changes the object's kind, name or namespace; PR mode edits the target object only"
        )
    full = [
        {**p, "path": format_pointer([*match.prefix, *parse_pointer(str(p["path"]))])}
        for p in primitives(target, ops)
    ]
    expected = apply(
        original, [{"op": "replace", "path": format_pointer(list(match.prefix)), "value": patched}]
    )

    kept = False
    result: str | None = None
    if not _shared_or_merged(_compose(body)[match.document]):
        current, state = body, copy.deepcopy(original)
        try:
            for prim in full:
                state = apply_one(state, prim)
                current = _edit_up(current, match.document, prim, state)
            if _verify(current, docs, match.document, expected):
                result, kept = current, True
        except (_Unsupported, PatchError, YamlEditError):
            result = None
    if result is None:
        try:
            rewritten = _rewrite(body, match.document, expected)
        except _Unsupported:
            raise YamlEditError("the document cannot be rewritten") from None
        if not _verify(rewritten, docs, match.document, expected):
            raise YamlEditError("the edited file does not parse back to the patched document")
        result = rewritten
    return EditResult(_restore(bom, result, crlf), kept)
