"""Turns the text of an API description (JSON or YAML) into plain data.

The text comes from a user, so size, depth and number of values are limited. YAML is read as a stream of
events: PyYAML's own loader crashes the whole process on deeply nested input, and its merge keys and
number formats can make a small file very expensive.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any, Dict, List, NoReturn

import yaml
from qa_agentos.modules.api_specs.problems import refuse

MAX_CHARACTERS = 2_000_000
MAX_DEPTH = 64
MAX_VALUES = 200_000

_INTEGER = re.compile(r"[-+]?[0-9]{1,18}", re.ASCII)
_FLOAT = re.compile(r"[-+]?(\.[0-9]{1,30}|[0-9]{1,30}(\.[0-9]{0,30})?)([eE][-+]?[0-9]{1,3})?", re.ASCII)
_WORDS: Dict[str, Any] = {
    "": None, "~": None, "null": None, "Null": None, "NULL": None,
    "true": True, "True": True, "TRUE": True, "false": False, "False": False, "FALSE": False,
}  # fmt: skip
_Loader: Any = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def read_document(text: str) -> Dict[str, Any]:
    """Raises :class:`SpecInvalidError`."""
    if len(text) > MAX_CHARACTERS:
        raise refuse("TOO_LARGE", f"The document is longer than {MAX_CHARACTERS} characters.")
    data: Any = None
    is_json = False
    if text.lstrip("\ufeff \t\r\n").startswith("{"):
        try:
            data, is_json = json.loads(text.lstrip("\ufeff"), parse_constant=_no_constant), True
        except RecursionError:
            raise refuse("TOO_DEEP", f"The document is nested more than {MAX_DEPTH} levels deep.") from None
        except ValueError:
            pass  # YAML may also start with a brace
    if not is_json:
        data = _read_yaml(text)
    plain = _Copier().copy(data, 0)
    if not isinstance(plain, dict):
        raise refuse("NOT_AN_OBJECT", "The document must be a JSON or YAML object.")
    return plain


def _no_constant(name: str) -> NoReturn:
    raise ValueError(name)


class _Copier:
    """Copies the data into plain JSON values. Shared YAML parts are counted each time they are used."""

    def __init__(self) -> None:
        self._left = MAX_VALUES

    def copy(self, value: Any, depth: int) -> Any:
        self._left -= 1
        if self._left < 0:
            raise refuse("TOO_LARGE", f"The document has more than {MAX_VALUES} values.")
        if depth > MAX_DEPTH:
            raise refuse("TOO_DEEP", f"The document is nested more than {MAX_DEPTH} levels deep.")
        if isinstance(value, dict):
            return {self._text(key): self.copy(item, depth + 1) for key, item in value.items()}
        if isinstance(value, list):
            return [self.copy(item, depth + 1) for item in value]
        if isinstance(value, str):
            return self._text(value)
        if isinstance(value, float) and not math.isfinite(value):
            raise refuse("INVALID_NUMBER", "The document contains a number that is too large.")
        return value

    def _text(self, value: str) -> str:
        # PostgreSQL cannot store these.
        if "\0" in value or any("\ud800" <= c <= "\udfff" for c in value):
            raise refuse("INVALID_TEXT", "The document contains characters that are not allowed.")
        return value


def _scalar(event: Any) -> Any:
    text: str = event.value
    if event.tag == "tag:yaml.org,2002:str" or (event.style not in (None, "")):
        return text
    if text in _WORDS:
        return _WORDS[text]
    if _INTEGER.fullmatch(text):
        return int(text)
    return float(text) if _FLOAT.fullmatch(text) else text


def _read_yaml(text: str) -> Any:
    try:
        return _build(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        what = getattr(exc, "problem", None) or "the text cannot be read"
        raise refuse("INVALID_SYNTAX", f"The document is not valid JSON or YAML: {what}{where}.") from None


def _build(text: str) -> Any:
    root: List[Any] = []
    stack: List[Any] = []
    anchors: Dict[str, Any] = {}
    documents = values = 0
    no_key = object()
    pending: Any = no_key

    def place(value: Any) -> None:
        nonlocal pending
        if not stack:
            root.append(value)
            return
        container = stack[-1]
        if isinstance(container, list):
            container.append(value)
        elif pending is no_key:
            raise refuse("INVALID_SYNTAX", "Object keys must be plain text.")
        else:
            container[pending] = value
            pending = no_key

    for event in yaml.parse(text, Loader=_Loader):
        values += 1
        if values > 3 * MAX_VALUES:
            raise refuse("TOO_LARGE", f"The document has more than {MAX_VALUES} values.")
        if isinstance(event, yaml.DocumentStartEvent):
            documents += 1
            if documents > 1:
                raise refuse("INVALID_SYNTAX", "The file must contain exactly one document.")
        elif isinstance(event, yaml.ScalarEvent):
            expects_key = bool(stack) and isinstance(stack[-1], dict) and pending is no_key
            if expects_key:
                if event.value == "<<" and not event.style:
                    raise refuse("UNSUPPORTED_YAML", "YAML merge keys (<<) are not supported.")
                pending = event.value  # a key such as 200 or true is text
                continue
            value = _scalar(event)
            if event.anchor:
                anchors[event.anchor] = value
            place(value)
        elif isinstance(event, yaml.CollectionStartEvent):
            if len(stack) >= MAX_DEPTH:
                raise refuse("TOO_DEEP", f"The document is nested more than {MAX_DEPTH} levels deep.")
            collection: Any = {} if isinstance(event, yaml.MappingStartEvent) else []
            if event.anchor:
                anchors[event.anchor] = collection
            place(collection)
            stack.append(collection)
            pending = no_key
        elif isinstance(event, yaml.CollectionEndEvent):
            stack.pop()
            pending = no_key
        elif isinstance(event, yaml.AliasEvent):
            if event.anchor not in anchors:
                raise refuse("INVALID_SYNTAX", f"Unknown YAML alias '{event.anchor[:50]}'.")
            place(anchors[event.anchor])
    return root[0] if root else None
