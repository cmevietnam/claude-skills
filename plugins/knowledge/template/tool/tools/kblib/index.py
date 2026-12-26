"""One SQLite file per checkout: full text over sections, and a table of relations. Rebuilt whenever a file changed."""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile

from . import documents, words
from .common import Problem, text

# How far down a result goes: live documents, then plans that are not known to be current, then replaced ones.
GROUPS = {"active": 0, "paused": 1, "shipped": 1, "unverified": 1, "archived": 1, "superseded": 2, "abandoned": 2}
RELATIONS = {"supersedes": "supersedes", "implements": "implements", "decided_by": "decided-by", "features": "feature",
             "prs": "pr", "migrations": "migration", "code_paths": "code"}


def _sources(repo, checkout):
    """[(path here, file to read, source sha)]. `checkout` is (repository id, folder) when kb runs inside a checkout
    of a mirrored repository: its own copy of a mirrored file is then read, so branches see their own documents."""
    facts, found = documents.mirror_facts(repo), []
    for path in documents.tracked(repo):
        if not documents.is_markdown(path):
            continue
        real, sha = os.path.join(repo, path), ""
        for prefix, fact in facts.items():
            if path.startswith(prefix):
                sha = fact.get("sha", "")[:9]
                own = os.path.join(checkout[1], path[len(prefix):]) if checkout and checkout[0] == fact.get("repo") else ""
                if own and os.path.isfile(own):
                    real, sha = own, "this checkout"
        if os.path.isfile(real) and not os.path.islink(real):
            found.append((path, real, sha))
    return found


def _moved(repo):
    """{"app:docs/prd.md": "docs/product/prd.md"}: where a file that older text names by its old path is now."""
    path, found = os.path.join(repo, "meta", "path-map.tsv"), {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as source:
            for line in source.read().splitlines()[1:]:
                origin, old, new = line.split("\t")[:3]
                found["%s:%s" % (origin, old)] = new
    return found


def _signature(repo, sources):
    """Changes when a file, the settings or this code does."""
    digest = hashlib.sha256()
    folder = os.path.dirname(__file__)
    extra = [os.path.join(folder, n) for n in ("index.py", "words.py", "documents.py", "miniyaml.py")]
    for name in extra + [os.path.join(repo, "knowledge.yaml"), os.path.join(repo, "meta", "path-map.tsv")]:
        if os.path.exists(name):
            with open(name, "rb") as source:
                digest.update(source.read())
    for path, real, sha in sources:
        info = os.stat(real)
        digest.update(("%s\0%s\0%s\0%d\0%d\n" % (path, real, sha, info.st_size, info.st_mtime_ns)).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


def folder_of(repo, checkout):
    name = hashlib.sha256(os.path.realpath(checkout[1] if checkout else repo).encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return os.path.join(repo, "index", name)


def _status_of(document, plans):
    """A part of a plan has its plan's status: one place to change it."""
    if document.folder == "mirror":
        return "active"
    if document.folder == "archive":
        return "archived"
    if not document.meta:
        return "active"
    if document.meta.get("type") == "plan-part":
        return plans.get("/".join(document.path.split("/")[:2]), "unverified")
    return str(document.meta.get("status", "unverified"))


def _write(path, repo, config, sources, signature):
    loaded, problems = [], []
    for name, real, sha in sources:
        with open(real, "rb") as source:
            try:
                document = documents.load(name, source.read())
            except Problem as error:
                problems.append(str(error))
                continue
        document.source_sha, document.real = sha, real
        loaded.append(document)
    plans = {"/".join(d.path.split("/")[:2]): str(d.meta.get("status")) for d in loaded if d.meta and d.meta.get("type") == "plan"}
    identity, project = {}, config["project"]
    facts = documents.mirror_facts(repo)
    for d in loaded:
        if d.folder == "mirror":
            prefix = "mirror/%s/" % d.path.split("/")[1]
            identity[d.path] = "%s:%s" % (facts.get(prefix, {}).get("repo", project), d.path[len(prefix):])
        else:
            identity[d.path] = str(d.meta["id"]) if d.meta and "id" in d.meta else d.path
    # Older text names a document by the path it had in its first repository.
    moved = _moved(repo)
    old = {key: identity[new] for key, new in moved.items() if new in identity}
    old.update({identity[p]: identity[p] for p in identity if p.startswith("mirror/")})
    patterns = [(re.compile(p["pattern"]), p["id"]) for p in config.get("id_patterns", [])]
    known = set(identity)
    db = sqlite3.connect(path)
    db.executescript("""
        PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;
        CREATE TABLE facts(name TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE files(id TEXT PRIMARY KEY, path TEXT UNIQUE, file TEXT, type TEXT, status TEXT, title TEXT, sha TEXT, grp INTEGER, archived INTEGER);
        CREATE TABLE sections(rowid INTEGER PRIMARY KEY, path TEXT, line INTEGER, heading TEXT, body TEXT);
        CREATE VIRTUAL TABLE search USING fts5(head, trail, text, content='', tokenize='unicode61');
        CREATE TABLE edges(a TEXT, relation TEXT, b TEXT, PRIMARY KEY(a, relation, b)) WITHOUT ROWID;
        CREATE INDEX edges_back ON edges(b, relation, a);
        CREATE TABLE moved(old TEXT PRIMARY KEY, id TEXT) WITHOUT ROWID;
    """)
    number = 0
    for d in loaded:
        status, me = _status_of(d, plans), identity[d.path]
        kind = str(d.meta["type"]) if d.meta and "type" in d.meta else {"mirror": "doc", "archive": "report"}.get(d.folder, "page")
        try:
            db.execute("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?)", (me, d.path, d.real, kind, status, d.title, d.source_sha,
                                                                     GROUPS.get(status, 1), d.folder == "archive"))
        except sqlite3.IntegrityError:
            problems.append("%s: the id %s is already used" % (d.path, me))
            continue
        for line, trail, body in words.sections(d.body, d.first_line):
            number += 1
            db.execute("INSERT INTO sections VALUES(?,?,?,?,?)", (number, d.path, line, " > ".join(trail), body))
            parts = (trail[-1] if trail else d.title, " ".join([d.path, d.title] + trail[:-1]), body)
            db.execute("INSERT INTO search(rowid, head, trail, text) VALUES(?,?,?,?)", (number, *(" ".join(map(words.stem, words.words(part))) for part in parts)))
        edges = set()
        for key, relation in RELATIONS.items():
            for value in (d.meta or {}).get(key, []) if isinstance((d.meta or {}).get(key, []), list) else []:
                edges.add((relation, canonical(value, key, project)))
        for target in words.paths(d.body):
            base = d.path if d.folder != "mirror" else d.path.split("/", 2)[2]
            here = words.resolve(target, d.path, known)
            if here:
                edges.add(("mentions", identity[here]))
                continue
            for candidate in (target, os.path.normpath(os.path.join(os.path.dirname(base), target))):
                known_as = "%s:%s" % (identity[d.path].split(":")[0] if d.folder == "mirror" else project, candidate)
                if known_as in old:
                    edges.add(("mentions", old[known_as]))
                    break
        for pattern, template in patterns:
            for found in pattern.finditer(d.body):
                edges.add(("mentions", template.replace("{1}", found.group(1))))
        stated = {b for relation, b in edges if relation != "mentions"}
        db.executemany("INSERT OR IGNORE INTO edges VALUES(?,?,?)", [
            (me, relation, b) for relation, b in edges if b != me and not (relation == "mentions" and b in stated)])
    db.executemany("INSERT INTO moved VALUES(?,?)", [(key, identity.get(new, new)) for key, new in moved.items()])
    db.executemany("INSERT INTO facts VALUES(?,?)", [("signature", signature), ("problems", json.dumps(problems)), ("sections", str(number))])
    db.commit()
    db.close()


def canonical(value, key, project):
    """The full id of a short reference: 566 -> app#566, 156 -> app:mig:156, api/x.go -> app:api/x.go."""
    value = str(value)
    if key == "prs":
        return "%s#%s" % (project, value.lstrip("#")) if re.fullmatch(r"#?\d+", value) else value
    if key == "migrations":
        return "%s:mig:%s" % (project, value.zfill(3)) if re.fullmatch(r"\d+", value) else value
    if key == "code_paths":
        return value if re.match(r"[a-z0-9_-]+:", value) else "%s:%s" % (project, value)
    if key == "features":
        return value if ":" in value else "feature:" + value
    return value


def build(repo, config, checkout=None, force=False):
    """Open the current index, writing a new one first when anything changed. Returns (connection, rebuilt)."""
    sources = _sources(repo, checkout)
    signature, folder = _signature(repo, sources), folder_of(repo, checkout)
    pointer = os.path.join(folder, "current")
    if not force:
        db = _open(folder, pointer, signature)
        if db:
            return db, False
    os.makedirs(folder, exist_ok=True)
    _mark(folder, os.path.realpath(checkout[1] if checkout else repo))
    handle, path = tempfile.mkstemp(prefix="kb-", suffix=".sqlite", dir=folder)
    os.close(handle)
    try:
        _write(path, repo, config, sources, signature)
        # The pointer moves only to a finished file, so a reader never opens half an index.
        with open(path + ".pointer", "w") as out:
            out.write(os.path.basename(path))
        os.replace(path + ".pointer", pointer)
    except BaseException:
        os.path.exists(path) and os.unlink(path)
        raise
    _sweep(repo, folder, os.path.basename(path))
    db = _open(folder, pointer, None)
    if not db:
        raise Problem("the index disappeared while it was being opened; run the command again")
    return db, True


def _marked(folder):
    """The checkout this index folder belongs to, or None."""
    try:
        with open(os.path.join(folder, "checkout"), encoding="utf-8", errors="surrogateescape") as source:
            return source.read() or None
    except OSError:
        return None


def _mark(folder, checkout):
    """Written once and in one step: another session that reads half a mark would take the folder for an abandoned one."""
    if _marked(folder) != checkout:
        handle, path = tempfile.mkstemp(prefix="mark-", dir=folder)
        with os.fdopen(handle, "w", encoding="utf-8", errors="surrogateescape") as out:
            out.write(checkout)
        os.replace(path, os.path.join(folder, "checkout"))


def _open(folder, pointer, signature):
    for _ in range(5):  # another process may replace the file between reading the pointer and opening it
        try:
            with open(pointer) as source:
                path = os.path.join(folder, source.read())
            db = sqlite3.connect("file:%s?mode=ro" % path.replace("%", "%25").replace("?", "%3f").replace("#", "%23"), uri=True)
            found = db.execute("SELECT value FROM facts WHERE name = 'signature'").fetchone()[0]
        except (OSError, sqlite3.Error, TypeError):
            continue
        if signature is None or found == signature:
            return db
        db.close()
        return None
    return None


def _sweep(repo, folder, current):
    """Drop this checkout's older files, and the indexes of checkouts that no longer exist."""
    for name in os.listdir(folder):
        if name.startswith("kb-") and name != current and not name.startswith(current):
            path = os.path.join(folder, name)
            try:
                if os.stat(path).st_mtime < os.stat(os.path.join(folder, current)).st_mtime - 60:
                    os.unlink(path)
            except OSError:
                pass
    root = os.path.join(repo, "index")
    for name in os.listdir(root):
        checkout = _marked(os.path.join(root, name)) if re.fullmatch(r"[0-9a-f]{16}", name) else None
        if checkout and not os.path.isdir(checkout):
            shutil.rmtree(os.path.join(root, name), ignore_errors=True)


def _terms(query):
    return ['"%s"' % " ".join(map(words.stem, found)) for found in (words.words(term) for term in query.split()) if found]


def has_all(db, query, archive=False):
    """Whether one section holds every word of the query. If none does, what `find` returns is only near."""
    return db.execute("SELECT 1 FROM search JOIN sections s ON s.rowid = search.rowid JOIN files f ON f.path = s.path "
                      "WHERE search MATCH ? AND f.archived <= ? LIMIT 1", (" AND ".join(_terms(query)), int(archive))).fetchone() is not None


def find(db, query, limit=5, archive=False):
    """[(path, line, heading, body, id, type, status, sha, file)], live documents before old plans."""
    terms = _terms(query)
    if not terms:
        raise Problem("nothing to search for in %r" % query)
    rows, seen = [], set()  # a word of the section's own heading counts most, then its path and the headings above it
    for glue in (" AND ", " OR "):
        for row in db.execute(
                "SELECT s.path, s.line, s.heading, s.body, f.id, f.type, f.status, f.sha, f.file FROM search "
                "JOIN sections s ON s.rowid = search.rowid JOIN files f ON f.path = s.path "
                "WHERE search MATCH ? AND f.archived <= ? ORDER BY f.grp, bm25(search, 6, 2, 1) LIMIT ?", (glue.join(terms), int(archive), limit)):
            if row[:2] not in seen and len(rows) < limit:
                seen.add(row[:2])
                rows.append(row)
        if len(rows) >= limit or len(terms) == 1:
            break
    return rows


def lookup(db, name, project):
    """The id of a node given as an id, a path (also the one a file had before it came here), `#566`, `mig:156` or a feature's bare name."""
    options = [name, "%s%s" % (project, name) if name.startswith("#") else "", "%s:%s" % (project, name), "feature:" + name]
    for option in options:
        for query in ("SELECT id FROM files WHERE id = ?", "SELECT id FROM files WHERE path = ?", "SELECT a FROM edges WHERE a = ? LIMIT 1",
                      "SELECT b FROM edges WHERE b = ? LIMIT 1", "SELECT id FROM moved WHERE old = ?"):
            row = option and db.execute(query, (option,)).fetchone()
            if row:
                return row[0]
    near = [r[0] for r in db.execute("SELECT id FROM files WHERE id LIKE ? OR path LIKE ? ORDER BY id LIMIT 5", ("%%%s%%" % name, "%%%s%%" % name))]
    raise Problem("nothing is called %s%s" % (name, "; near: " + ", ".join(near) if near else ""))


def graph(db, start, depth=1, direction="both", mentions=False):
    """[(depth, relation, "->" or "<-", id, reached from)] in walking order, each node once."""
    seen, level, found = {start}, [start], []
    for step in range(1, depth + 1):
        following = []
        for node in level:
            rows = []
            if direction in ("out", "both"):
                rows += [(r, "->", b) for r, b in db.execute("SELECT relation, b FROM edges WHERE a = ? ORDER BY relation, b", (node,))]
            if direction in ("in", "both"):
                rows += [(r, "<-", a) for r, a in db.execute("SELECT relation, a FROM edges WHERE b = ? ORDER BY relation, a", (node,))]
            for relation, arrow, other in rows:
                if other in seen or (relation == "mentions" and not mentions):
                    continue
                seen.add(other)
                following.append(other)
                found.append((step, relation, arrow, other, node))
        level = following
    return found


def describe(db, node):
    row = db.execute("SELECT type, status, title, path FROM files WHERE id = ?", (node,)).fetchone()
    return dict(zip(("type", "status", "title", "path"), row)) if row else {}


def edges(db):
    return db.execute("SELECT a, relation, b FROM edges ORDER BY a, relation, b")


def problems(db):
    return json.loads(db.execute("SELECT value FROM facts WHERE name = 'problems'").fetchone()[0])
