#!/usr/bin/env python3
"""Ask the index a file of questions and say which answers are missing: tools/eval.py meta/regression.yaml"""
import argparse
import os
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from kblib import config, index  # noqa: E402
from kblib.common import Problem, top_level  # noqa: E402
from kblib.miniyaml import parse  # noqa: E402


# Groups of questions, and how many of each may be missed. A question without a group may not.
MAY_MISS = {"operate": 0, "why": 1, "origin": 1, "limit": 1}


def plain(heading):
    return heading.split(" > ")[-1].replace("`", "").strip()


def ask(db, project, question):
    """'' when the expected section is among the first five, or the expected ids are related; otherwise what came instead.
    None for a question the repository cannot answer: only a reader can judge that."""
    kind = question["kind"]
    if kind == "none":
        return None
    if kind == "search":
        rows = index.find(db, question["query"], 5, question.get("archive", False))
        places = [row[0] for row in rows]
        right = [i for i, row in enumerate(rows) if row[0] == question["file"] and plain(row[2]) == plain(question["heading"])]
        trap = question.get("trap")
        if trap in places and places.index(trap) < (right or [5])[0]:
            print("%-6s note    %s comes first, marked %s" % (question["id"], trap, rows[places.index(trap)][6]))
        if right:
            return ""
        return "; ".join("%s > %s" % (row[0], plain(row[2])) for row in rows[:3]) or "nothing"
    if kind == "graph":
        near = {row[3] for row in index.graph(db, index.lookup(db, question["query"], project), question.get("depth", 1))}
        return "" if set(question["ids"]) <= near else "no relation to %s" % ", ".join(sorted(set(question["ids"]) - near))
    raise Problem("%s: the kind %s is not known" % (question["id"], kind))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("questions")
    parser.add_argument("--repo", default=os.path.dirname(os.path.realpath(__file__)))
    options = parser.parse_args()
    repo = top_level(options.repo)
    settings = config.load(repo)
    with open(options.questions, encoding="utf-8") as source:
        questions = parse(source.read())["questions"]
    db, _ = index.build(repo, settings)
    asked, missed = {}, {}
    for question in questions:
        instead, group = ask(db, settings["project"], question), question.get("group", "")
        if instead is None:
            print("%-6s reader  %s" % (question["id"], question["query"]))
            continue
        asked[group] = asked.get(group, 0) + 1
        missed[group] = missed.get(group, 0) + bool(instead)
        print("%-6s %s%s" % (question["id"], "found   " if not instead else "MISSED  ", question["query"] + (" -> " + instead if instead else "")))
    failed = not asked or any(count > MAY_MISS.get(group, 0) for group, count in missed.items())
    print("eval: %s %d of %d found%s" % ("FAIL" if failed else "PASS", sum(asked.values()) - sum(missed.values()), sum(asked.values()),
                                         "".join("; %s %d/%d" % (g, asked[g] - missed[g], asked[g]) for g in sorted(asked) if g)))
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Problem as problem:
        sys.exit("eval: %s" % problem)
