"""A strict subset of YAML: nested maps and lists, inline lists, plain or quoted scalars, comments.

Everything else is refused with the line number, never guessed: two readers must not disagree about a file.
tests/test_miniyaml.py compares it with PyYAML.
"""
import json
import re

from .common import Problem

KEY = re.compile(r"([A-Za-z_][A-Za-z0-9_.-]*):(?:\s+(.*))?$")
NUMBER = re.compile(r"-?(0|[1-9][0-9]*)$")
# Plain scalars another YAML reader would turn into something other than this text.
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}$")
SPECIAL = re.compile(r"(?i)(yes|no|on|off|y|n|null|~|=|<<|[-+]?\.(inf|nan))$|[-+.]*[0-9][0-9_.:e+-]*$|[-+]?0[xob][0-9a-f_]*$")


def _fail(number, message):
    raise Problem("line %d: %s" % (number, message))


def _strip_comment(line, number):
    quote = None
    index = 0
    while index < len(line):
        char = line[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 1
            elif char == quote == "'" and line[index + 1:index + 2] == "'":
                index += 1
            elif char == quote:
                quote = None
        elif char in "\"'" and (index == 0 or line[index - 1] in " [,:"):
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] == " "):
            return line[:index].rstrip()
        index += 1
    if quote:
        _fail(number, "a quoted value must end on its own line")
    return line.rstrip()


def _scalar(value, number):
    if value[0] == '"':
        try:
            parsed = json.loads(value)
        except ValueError:
            _fail(number, "a double-quoted value must be a plain JSON string")
        return parsed
    if value[0] == "'":
        if len(value) < 2 or value[-1] != "'" or "'" in value[1:-1].replace("''", ""):
            _fail(number, "unbalanced single quotes")
        return value[1:-1].replace("''", "'")
    if value in ("true", "false"):
        return value == "true"
    if NUMBER.match(value):
        return int(value)
    if value[0] in "&*!|>%@`{}[],?:#" or value[:2] in ("- ", "? ") or value == "-" or ": " in value or value.endswith(":") or any(char in "\"'[]{}" for char in value):
        _fail(number, "quote this value: %s" % value)
    if (SPECIAL.match(value) and not DATE.match(value)) or value in ("True", "False", "TRUE", "FALSE"):
        _fail(number, "quote this value, YAML readers disagree about it: %s" % value)
    return value


def _inline(value, number):
    if value[0] != "[":
        return _scalar(value, number)
    if value[-1] != "]":
        _fail(number, "an inline list must end on its own line")
    items, current, quote = [], "", None
    for char in value[1:-1]:
        if quote:
            current += char
            if char == quote:
                quote = None
        elif char in "\"'" and not current.strip():
            quote, current = char, current + char
        elif char == ",":
            items.append(current)
            current = ""
        elif char in "[]{}":
            _fail(number, "no nesting inside an inline list")
        else:
            current += char
    if current.strip() or items:
        items.append(current)
    if any(not item.strip() for item in items):
        _fail(number, "an empty item in an inline list")
    if any(re.search(r"\?(\s|$)", item) and item.strip()[0] not in "\"'" for item in items):
        _fail(number, "quote an item with a question mark")
    return [_scalar(item.strip(), number) for item in items]


def parse(source, first=1):
    """The value of a document. `first` is the line number of its first line, for messages."""
    rows = []
    for number, raw in enumerate(source.split("\n"), first):
        if "\t" in raw or "\r" in raw:
            _fail(number, "no tabs or carriage returns")
        line = _strip_comment(raw, number)
        if not line:
            continue
        if line in ("---", "..."):
            _fail(number, "one document only")
        rows.append((len(line) - len(line.lstrip(" ")), line.lstrip(" "), number))
    if not rows:
        return {}
    value, rest = _block(rows, 0, rows[0][0])
    if rest != len(rows):
        _fail(rows[rest][2], "unexpected indentation")
    return value


def _block(rows, at, indent):
    if rows[at][1].startswith("- ") or rows[at][1] == "-":
        return _list(rows, at, indent)
    return _map(rows, at, indent)


def _value_after(rows, at, indent, value, number, inside_list):
    """The value of a key or item whose own line has no value: the deeper block below it."""
    if value:
        return _inline(value, number), at + 1
    if at + 1 < len(rows):
        deeper = rows[at + 1][0]
        if deeper > indent or (deeper == indent and inside_list and rows[at + 1][1].startswith("- ")):
            return _block(rows, at + 1, deeper)
    _fail(number, "no value; write \"\" or [] for an empty one")


def _map(rows, at, indent):
    result = {}
    while at < len(rows) and rows[at][0] == indent:
        _, line, number = rows[at]
        found = KEY.match(line)
        if not found:
            _fail(number, "expected `key: value`")
        key, value = found.group(1), (found.group(2) or "").strip()
        if SPECIAL.match(key) or key.lower() in ("true", "false"):
            _fail(number, "YAML readers do not agree that %s is a text; use another key" % key)
        if key in result:
            _fail(number, "the key %s is given twice" % key)
        result[key], at = _value_after(rows, at, indent, value, number, True)
    if at < len(rows) and rows[at][0] > indent:
        _fail(rows[at][2], "unexpected indentation")
    return result, at


def _list(rows, at, indent):
    result = []
    while at < len(rows) and rows[at][0] == indent and (rows[at][1].startswith("- ") or rows[at][1] == "-"):
        _, line, number = rows[at]
        body = line[1:].lstrip(" ")
        if not body:
            value, at = _value_after(rows, at, indent, "", number, False)
        elif KEY.match(body) and body[0] not in "\"'[":
            inner = indent + len(line) - len(body)
            rows[at] = (inner, body, number)
            value, at = _map(rows, at, inner)
        else:
            value, at = _inline(body, number), at + 1
        result.append(value)
    return result, at


def dump_scalar(value):
    """One value, written so that parse() and any YAML reader return it unchanged."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, list):
        return "[%s]" % ", ".join(dump_scalar(item) for item in value)
    plain = re.fullmatch(r"[A-Za-z][A-Za-z0-9 _./#:@+-]*", value) and not re.search(r": |:$| #| $|, ", value)
    if plain and not SPECIAL.match(value) and value.lower() not in ("true", "false"):
        return value
    return json.dumps(value, ensure_ascii=False)
