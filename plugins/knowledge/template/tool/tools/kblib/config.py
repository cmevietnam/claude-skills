"""knowledge.yaml: a fixed set of keys, each with a type. An unknown key is an error, not a comment."""
import os
import re

from .common import Problem
from .miniyaml import parse

NAME = "knowledge.yaml"
REQUIRED, OPTIONAL = True, False
SCANNER = {"version": (str, REQUIRED), "config": (str, REQUIRED), "canaries": (list, REQUIRED), "platforms": (list, REQUIRED)}
CANARY = {"rule": (str, REQUIRED), "text": (str, REQUIRED)}
PLATFORM = {"id": (str, REQUIRED), "url": (str, REQUIRED), "archive_sha256": (str, REQUIRED), "binary_sha256": (str, REQUIRED)}
REPO = {"id": (str, REQUIRED), "kind": (str, REQUIRED), "path": (str, REQUIRED), "url": (str, OPTIONAL), "branch": (str, OPTIONAL)}
SOURCE = {"name": (str, REQUIRED), "repo": (str, REQUIRED), "root": (str, REQUIRED), "include": (list, REQUIRED),
          "exclude": (list, OPTIONAL), "destination": (str, REQUIRED), "type": (str, REQUIRED), "other_files": (str, REQUIRED)}
MIRROR = {"repo": (str, REQUIRED), "paths": (list, REQUIRED), "type": (str, REQUIRED)}
PATTERN = {"name": (str, REQUIRED), "pattern": (str, REQUIRED), "id": (str, REQUIRED)}
TOP = {"version": (int, REQUIRED), "project": (str, REQUIRED), "worktree_dir": (str, REQUIRED), "gated_paths": (list, REQUIRED),
       "id_patterns": (list, OPTIONAL), "scanner": (dict, REQUIRED), "repos": (list, OPTIONAL), "sources": (list, OPTIONAL), "mirrors": (list, OPTIONAL)}


def _shape(value, keys, where):
    if not isinstance(value, dict):
        raise Problem("%s: %s must be a map" % (NAME, where))
    for key in value:
        if key not in keys:
            raise Problem("%s: unknown key %s in %s" % (NAME, key, where))
    for key, (kind, needed) in keys.items():
        if key not in value:
            if needed:
                raise Problem("%s: %s has no %s" % (NAME, where, key))
        elif not isinstance(value[key], kind) or (kind is int and isinstance(value[key], bool)):
            raise Problem("%s: %s of %s must be a %s" % (NAME, key, where, kind.__name__))


def load(repo):
    path = os.path.join(repo, NAME)
    try:
        with open(path, encoding="utf-8") as source:
            value = parse(source.read())
    except (OSError, UnicodeDecodeError) as error:
        raise Problem("cannot read %s (%s)" % (path, type(error).__name__))
    except Problem as error:
        raise Problem("%s, %s" % (NAME, error))
    _shape(value, TOP, "the file")
    _shape(value["scanner"], SCANNER, "scanner")
    for key, keys in (("repos", REPO), ("sources", SOURCE), ("mirrors", MIRROR), ("id_patterns", PATTERN)):
        for index, item in enumerate(value.setdefault(key, []), 1):
            _shape(item, keys, "%s item %d" % (key, index))
    if not value["scanner"]["canaries"]:
        raise Problem("knowledge.yaml: the scanner needs at least one canary")
    for index, item in enumerate(value["scanner"]["canaries"], 1):
        _shape(item, CANARY, "scanner canary %d" % index)
    for index, item in enumerate(value["scanner"]["platforms"], 1):
        _shape(item, PLATFORM, "scanner platform %d" % index)
    for item in value["id_patterns"]:
        try:
            groups = re.compile(item["pattern"]).groups
        except re.error as error:
            raise Problem("%s: the pattern %s is not a regular expression (%s)" % (NAME, item["name"], error))
        if groups != 1 or "{1}" not in item["id"]:
            raise Problem("%s: the pattern %s needs one group, used as {1} in its id" % (NAME, item["name"]))
    known = {item["id"] for item in value["repos"]}
    for key in ("sources", "mirrors"):
        for item in value[key]:
            if item["repo"] not in known:
                raise Problem("%s: %s names the unknown repository %s" % (NAME, key, item["repo"]))
    for item in value["sources"]:
        if item["other_files"] not in ("archive", "refuse", "drop", "keep"):
            raise Problem("%s: other_files of %s must be archive, keep, drop or refuse" % (NAME, item["name"]))
    return value
