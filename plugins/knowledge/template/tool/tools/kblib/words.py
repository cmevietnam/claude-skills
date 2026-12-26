"""Text for the index: Vietnamese accents folded, sections cut at headings, references found in prose."""
import os
import re
import unicodedata

WORD = re.compile(r"[a-z0-9]+")
FENCE = re.compile(r"\s{0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"(#{1,6})\s+(.+?)\s*#*$")
LINK = re.compile(r"\]\(<?([^)\s#>]+)[^)]*\)")
PATH = re.compile(r"(?<![\w/.-])((?:[\w.@\[\]()-]+/)+[\w.@\[\]()-]*\w\.\w+)")


def fold(source):
    source = unicodedata.normalize("NFD", source.lower().replace("đ", "d"))
    return "".join(char for char in source if unicodedata.category(char) != "Mn")


def words(source):
    return WORD.findall(fold(source))


def stem(word):
    """One form for add, adds, added and adding. Only for words of plain letters: Vietnamese and identifiers stay."""
    if len(word) < 4 or not word.isascii() or not word.isalpha():
        return word[:-1] if len(word) == 3 and word[1] == word[2] else word
    if word.endswith("ies"):
        word = word[:-3] + "y"
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and re.search("[aeiouy]", word[:-len(ending)]):
            word = word[:-len(ending)]
            break
    if word.endswith("e") and len(word) > 3:
        word = word[:-1]
    return word[:-1] if len(word) > 2 and word[-1] == word[-2] else word


def sections(body, first_line=1):
    """(line, [heading trail], text) for every heading, and for the text above the first one."""
    fence, trail, start, lines = None, [], first_line, []
    for number, line in enumerate(body.split("\n"), first_line):
        mark = FENCE.match(line)
        if mark:
            if fence is None:
                fence = mark.group(1)
            elif mark.group(1)[0] == fence[0] and len(mark.group(1)) >= len(fence):
                fence = None
        heading = None if fence or mark else HEADING.match(line)
        if heading:
            if trail or any(row.strip() for row in lines):
                yield start, [title for _, title in trail], "\n".join(lines)
            level = len(heading.group(1))
            trail = [row for row in trail if row[0] < level] + [(level, heading.group(2))]
            start, lines = number, []
        else:
            lines.append(line)
    if trail or any(row.strip() for row in lines):
        yield start, [title for _, title in trail], "\n".join(lines)


def paths(body):
    """Paths named in the text. Link targets first: `](` would otherwise be read as part of a path like app/(x)/[id]."""
    return [m.group(1) for m in LINK.finditer(body)] + [m.group(1) for m in PATH.finditer(re.sub(r"\]\([^)]*\)", "] ", body))]


def resolve(target, base, known):
    """The file of `known` that `target` means when written in `base`, or None."""
    for candidate in (target, os.path.normpath(os.path.join(os.path.dirname(base), target))):
        if candidate in known:
            return candidate
    return None
