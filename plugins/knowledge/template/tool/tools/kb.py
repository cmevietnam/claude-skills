#!/usr/bin/env python3
"""kb: search and edit the knowledge repository. Run `kb.py --help`."""
import argparse
import datetime
import json
import os
import sys

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)

from kblib import check as rules  # noqa: E402
from kblib import config as settings  # noqa: E402
from kblib import audit, index, ingest, mirror, save, setup  # noqa: E402
from kblib import scan as scanner  # noqa: E402
from kblib.common import Problem, top_level  # noqa: E402


def shape():
    parser = argparse.ArgumentParser(prog="kb", description="Search and edit the knowledge repository.")
    parser.add_argument("--repo", help="the knowledge repository or worktree to work on (default: the one holding kb)")
    parser.add_argument("--checkout", metavar="ID=DIR", help="the checkout of a mirrored repository whose own documents are read")
    commands = parser.add_subparsers(dest="command", required=True)

    find = commands.add_parser("find", help="search the documents")
    find.add_argument("words", nargs="+")
    find.add_argument("-n", "--limit", type=int, default=5)
    find.add_argument("--archive", action="store_true", help="raw reports too")
    find.add_argument("--budget", type=int, metavar="TOKENS", help="print the text of the sections, up to about this many tokens")
    find.add_argument("--json", action="store_true")

    graph = commands.add_parser("graph", help="what a document, feature, PR or migration is related to")
    graph.add_argument("id", help="plan:..., feature:..., app#566, #566, app:mig:156, or a path, also an old one that code still names")
    graph.add_argument("--depth", type=int, default=1)
    graph.add_argument("--direction", choices=("in", "out", "both"), default="both")
    graph.add_argument("--mentions", action="store_true", help="also what is merely named in the text")
    graph.add_argument("--json", action="store_true")

    commands.add_parser("build", help="rebuild the index (find and graph do it when a file changed)").add_argument(
        "--edges", metavar="FILE", help="also write every relation to FILE, one JSON list per line")
    check = commands.add_parser("check", help="the rules a change must meet")
    check.add_argument("--revision", help="check this commit instead of the index")

    scan = commands.add_parser("scan", help="look for secrets in what is about to be committed or pushed")
    what = scan.add_mutually_exclusive_group(required=True)
    what.add_argument("--staged", action="store_true", help="the files in the index that differ from HEAD")
    what.add_argument("--range", metavar="A..B", help="everything the commits of A..B add; `B` alone is all of its history")
    what.add_argument("--push", action="store_true", help="read the lines git gives a pre-push hook on stdin")

    edit = commands.add_parser("edit", help="start a piece of work in its own worktree")
    edit.add_argument("name")
    edit.add_argument("--done", action="store_true", help="remove the worktree, when all of it is on main")
    commands.add_parser("save", help="check, scan, commit, merge and push").add_argument("-m", "--message", required=True)
    approve = commands.add_parser("approve", help="record that the owner approved these files as they are now")
    approve.add_argument("paths", nargs="+")
    approve.add_argument("--note", required=True, help="who approved it, where and when")
    commands.add_parser("refresh", help="fast-forward the shared clone")
    copy = commands.add_parser("mirror", help="copy the listed documents of another repository, as they are at one commit")
    copy.add_argument("source", metavar="ID=DIR", help="the repository's id in knowledge.yaml and a clone of it")
    copy.add_argument("--revision", default="origin/main")
    proposal = commands.add_parser("audit", help="propose which documents of a code repository move here, as a table on stdout")
    proposal.add_argument("folder", help="a clone of the code repository")
    proposal.add_argument("--revision", default="origin/main")
    bring = commands.add_parser("import", help="copy what `sources` in knowledge.yaml names into a new folder, to be read before it is committed")
    bring.add_argument("--to", required=True, metavar="DIR", help="an empty or new folder outside this repository")
    bring.add_argument("--decisions", metavar="TSV", help="files left out: repo, path, action, reason")
    bring.add_argument("--redactions", metavar="TSV", help="passages removed: repo, path, remove, write (the last two as JSON strings)")
    setup_parser = commands.add_parser("setup", help="install the scanner and the push hook")
    setup_parser.add_argument("--session-hooks", action="store_true", help="also the backup hooks of Claude Code")
    setup_parser.add_argument("--yes", action="store_true")
    return parser


def show(rows, options, project):
    if options.json:
        names = ("path", "line", "heading", "body", "id", "type", "status", "sha", "file")
        print(json.dumps([dict(zip(names, row)) for row in rows], ensure_ascii=False, indent=1))
        return
    left = options.budget
    for number, (path, line, heading, body, name, kind, status, sha, _) in enumerate(rows, 1):
        print("%d. %s:%d  [%s, %s%s]\n   %s" % (number, path, line, kind, status, ", " + sha if sha else "", heading or "(top)"))
        if left is None:
            continue
        room = max(left, 0) * 4  # about four characters to a token
        print("\n".join("   | " + row for row in body[:room].strip("\n").split("\n")))
        if len(body) > room:
            print("   | (cut at the budget; the rest is in the file)")
            break
        left -= len(body) // 4


def walk(db, options, project):
    start = index.lookup(db, options.id, project)
    rows = index.graph(db, start, options.depth, options.direction, options.mentions)
    if options.json:
        print(json.dumps({"start": start, "nodes": [dict(depth=d, relation=r, direction=a, id=n, reached_from=f, **index.describe(db, n))
                                                    for d, r, a, n, f in rows]}, ensure_ascii=False, indent=1))
        return

    def label(node):
        about = index.describe(db, node)
        return "%s  [%s, %s] %s" % (node, about["type"], about["status"], about["title"]) if about else node

    where = index.describe(db, start)
    print(label(start) + (" in " + where["path"] if where else ""))
    for depth, relation, arrow, node, source in rows:
        print("%s%s %s %s%s" % ("  " * depth, arrow, relation, label(node), "" if depth == 1 else "  (from %s)" % source))
    if not rows:
        print("  nothing stated" + ("" if options.mentions else "; try --mentions"))


def run(options):
    repo = top_level(options.repo or os.path.dirname(HERE))
    config = settings.load(repo)
    checkout = None
    if options.checkout:
        name, _, folder = options.checkout.partition("=")
        if not folder or not os.path.isdir(folder):
            raise Problem("--checkout needs ID=FOLDER")
        checkout = (name, folder)
    if options.command in ("find", "graph", "build"):
        db, rebuilt = index.build(repo, config, checkout, force=options.command == "build")
        for problem in index.problems(db):
            print("kb: not indexed: %s" % problem, file=sys.stderr)
        if options.command == "find":
            query = " ".join(options.words)
            rows = index.find(db, query, options.limit, options.archive)
            if rows and not options.json and not index.has_all(db, query, options.archive):
                print("No section has all of these words; these have some. Most documents are in English: try English words, or fewer.")
            show(rows, options, config["project"])
            if not rows and not options.json:
                print("nothing found" + ("" if options.archive else "; --archive also searches the raw reports"))
            return 0
        if options.command == "graph":
            walk(db, options, config["project"])
            return 0
        if options.edges:
            with open(options.edges, "w", encoding="utf-8") as out:
                out.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in index.edges(db))
        print("built: %s files, %s sections, %s relations" % tuple(
            db.execute("SELECT count(*) FROM %s" % name).fetchone()[0] for name in ("files", "sections", "edges")))
        return 1 if index.problems(db) else 0
    if options.command == "check":
        return int(save.report(rules.check(rules.read(repo, options.revision), config), sys.stdout))
    if options.command == "scan":
        return scanner.scan(repo, config, options, sys.stdin, sys.stdout)
    if options.command == "edit":
        return save.edit(repo, config, options.name, options.done, sys.stdout)
    if options.command == "save":
        return save.save(repo, config, options.message, scanner.scan, sys.stdout)
    if options.command == "approve":
        print("approved: %d files" % rules.approve(repo, options.paths, options.note, datetime.date.today().isoformat()))
        return 0
    if options.command == "mirror":
        name, _, folder = options.source.partition("=")
        if not folder or not os.path.isdir(folder):
            raise Problem("mirror needs ID=FOLDER")
        return mirror.mirror(repo, config, name, folder, options.revision, sys.stdout)
    if options.command == "audit":
        sha, counts = audit.report(options.folder, options.revision, sys.stdout)
        print("kb audit: %s at %s: %s" % (options.folder, sha[:12], ", ".join("%d %s" % (n, kind) for kind, n in counts.items())), file=sys.stderr)
        return 0
    if options.command == "import":
        rows, problems = ingest.ingest(repo, config, options.to, options.decisions, options.redactions)
        for problem in problems:
            print("  %s" % problem, file=sys.stderr)
        if problems:
            raise Problem("%d problems; nothing was written" % len(problems))
        ingest.write_tables(options.to, rows)
        print("imported: %d files to %s, %d left out; meta/manifest.tsv there says where each came from" % (
            sum(row[5] != "-" for row in rows), options.to, sum(row[5] == "-" for row in rows)))
        return 0
    if options.command == "refresh":
        return save.refresh(repo, sys.stdout)
    setup.install_scanner(config, sys.stdout)
    setup.push_hook(repo, sys.stdout)
    if options.session_hooks:
        setup.session_hooks(repo, sys.stdout, options.yes)
    return 0


def main():
    options = shape().parse_args()
    try:
        return run(options)
    except Problem as error:
        print("kb: %s" % error, file=sys.stderr)
        return 1
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
