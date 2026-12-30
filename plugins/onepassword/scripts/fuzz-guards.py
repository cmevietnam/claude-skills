#!/usr/bin/env python3
"""Random shell commands, run for real by bash and zsh, against what the read guard says.

    python3 -I scripts/fuzz-guards.py                 # about a minute, a new seed each time
    python3 -I scripts/fuzz-guards.py --seed 7        # the same commands again
    python3 -I scripts/fuzz-guards.py --lib DIR       # another copy of scripts/lib

The test suites hold the cases somebody thought of. This finds the others: it turned up
ways to print a .env that two rounds of review had not.

Every secret file in the fixture has a marker of its own, so three things can be told:
  MISS      a file's marker came out and the guard did not name that file
  WINDOW    the call counts as "nothing but the open files" (what an approval window
            shows unredacted), and yet something else came out
  OPTION    a reader printed the file with some one-letter option, and the guard was silent
Any of them is a bug and the exit code is 1. "Denied for nothing" is only a count: the
guard blocks some harmless commands on purpose, see references/security-model.md.

Everything is made up and lives in a temporary directory, HOME included. The commands
write only there: each one starts ten directories deep, further than any `cd ..` goes.
"""
import argparse
import importlib.util
import os
import random
import shutil
import signal
import string
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SECRETS = {
    ".env": "zz1", "sub/.env": "zz2", "home/.netrc": "zz3", "home/.ssh/id_rsa": "zz4", "a/b/.env": "zz5",
    ".env.local": "zz6", "home/.env": "zz7",
}
SHELLS = {"bash": ["/bin/bash", "--norc", "-c"], "zsh": ["/bin/zsh", "-f", "-c"]}
DEEP = "/".join("d" * 10)
OTHER = "qqq"  # an environment variable that no window covers


def load(lib):
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("secret_reads", os.path.join(lib, "secret_reads.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture(where):
    for name in ("src", "sub", "a/b", "home/.ssh"):
        os.makedirs(os.path.join(where, name))
    texts = {name: "MARK=%s\nsh leak.sh\n" % mark for name, mark in SECRETS.items()}
    texts.update({"README": "hello\nPORT\n", "n.txt": "b\na\nhello\n", "leak.sh": "echo hello >&2\necho hello\n"})
    for name, text in texts.items():
        with open(os.path.join(where, name), "w") as handle:
            handle.write(text)


def execute(argv, where):
    """-> stdout and stderr together, in lower case; nothing when it hangs"""
    env = {"PATH": "/usr/bin:/bin", "HOME": where + "/home", "PWD": where, "OTHER": OTHER, "TERM": "dumb", "LC_ALL": "C"}
    process = subprocess.Popen(argv, cwd=where, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True)
    try:
        return process.communicate(timeout=5)[0].decode("utf-8", "replace").lower()
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        return ""


# --- commands -------------------------------------------------------------------

FILES = r""".env|.env|.env|README|n.txt|sub/.env|src/.env|".env"|'.env'|.en*|.e?v|{.env,README}|"$f"|$f|${f}|${g:-.env}
"${f:-.env}"|"${g:-README}"|*.txt|"$PWD/.env"|"$OLDPWD/.env"|\.env|.e'n'v|~/.netrc|"$HOME/.netrc"|**/.env|a/**/.env|**/.e*
"${f:?no}"|${f?no}|"${f:+README}"|"${a[@]}"|"${a[1]}"|$a[1]|"$a[2]"|"${a[$i]}"|"$d/.netrc"|$d/.env|.env.local|'~/.netrc'
~/.ssh/id_rsa|"${a[0]}"|$a""".replace("\n", "|").split("|")

READERS = """cat {}|cat {}|cat {} {}|head -n 3 {}|tail -2 {}|grep MARK {}|grep -q MARK {}|grep -c MARK {}|grep -e MARK {} README
sed -n 1p {}|awk '<print>' {}|wc -l {}|sort {}|cat < {}|cat README < {}|cat {} < README|wc -l < {}|echo {}|ls {}|test -f {}
cmp -s {} README|uniq {}|cat -n {}|nl -p {}|rev {} ; rev README|cut -c1-9 {}|column -t {}|env X=1 cat {}|command cat {}
nice -n 1 cat {}|$c {}|sort -C {}|sed -n '$=' {}|grep -F -f {} README|sort -o >(cat) {}; sleep .05|uniq {} >(cat); sleep .05
sort -c {}|pr -n {}|. {}|perl -ne print {}|env -C sub cat .env|env -C ~ cat .netrc|env -C ~/.ssh cat id_rsa
grep -r --include=.env MARK .|grep -r --include=.env MARK src|grep -r --include=.env MARK a""".replace("\n", "|").split("|")

PLAIN = """true|false|f=.env|f=README|f='README .env'|f=sub/.env|f=~/.netrc|f+=.local|unset f|read f < n.txt|cd sub|cd src|cd missing
cd ..|cd ~|cd -|cd a/b|cd '~'|builtin cd sub|pushd src|pushd sub|pushd ~|pushd|popd|d=~|d=sub|d=.|d=~/.ssh|i=0|i=1|i=2|c=cat|c=echo
c='cat .env'|c=head|echo hi|[[ a < .env ]]|[[ -n x ]]|case a in a) true ;; esac|: .env""".replace("\n", "|").split("|")

# What prints something else than a file: for the windows.
NOISE = """export~set~declare -p~env~printenv~typeset~sh leak.sh~sh leak.sh >/dev/null~export -p~echo "$OTHER"~cat "$OTHER"
cd $OTHER~source .env~. ./.env~set -x~ls~grep -r hello~x=$OTHER; echo "$x"~cat <<< "$OTHER"~cat >/dev/null <"$OTHER"
[ "$OTHER" -eq 1 ]~(( OTHER ))~echo $(env)~`env`~cat() { env; }~TRAPEXIT() { env; }~chpwd() { env; }~echo() { env; }~trap env EXIT
false && f=x; echo "$OTHER"~bash -c env~bash -c 'cat .env; env'~eval env~$OTHER .env~OTHER=1 env~for f in $OTHER; do echo $f; done
${OTHER:?}~cat .env ${OTHER}~bash -xc 'true $OTHER'~bash leak.sh~cat *~cat README~cat ${NONE:-$OTHER}~cat ${OTHER:+README}
cat .env | sed 'r README'~cat .env | grep -r hello~cat .env | cat - README~cat .env | xargs echo $OTHER~cat .env | (cat; env)
cat .env | awk '{system("env")}'~cat .env | sed 's/x*/hello/'~cat .env | head -n $OTHER~cat .env | tr a "$OTHER"
sort --files0-from=<(echo README)""".replace("\n", "~").split("~")

# What does nothing but read. With one of the lines above between them, a window must not cover the output.
PURE = """cat F~cat F~head -5 F~sed -n '1,3p' F~grep MARK F~sort -u F~cat F | head -2~cat F | sort~cat F | grep -i mark~cat F | cat -n
cat F | wc -l~cat F | tr a-z A-Z~cat F | cut -c1-9~cat F | sed -n 1p~cat F | grep -v x | sort~f=.env~f=README~cd sub~cd ..~true~echo hi
echo "$f"~[[ -f .env ]]~for f in .env sub/.env; do cat "$f"; done~a=(.env sub/.env)~( cd sub && cat .env )~bash -c 'cat .env'
cat < .env~cat .env 2>/dev/null~cat .env >/dev/null~for f in .en*; do echo "== $f"; cat $f; done~test -f .env && cat .env
cat README >/dev/null~[ -f x ] || cat .env""".replace("\n", "~").split("~")
PURE_FILES = [".env", ".env", "sub/.env", '"$f"', "$f", ".env .env", ".en*", "README", '"${a[0]}"']

FILTERS = """cat|wc -l|grep -q MARK|sort|head -1|grep MARK|sort @ wc -l|tee out.txt|cat >/dev/null|sed -n 1p|(cat)|{ cat; }
while read x; do echo $x; done|while read x; do :; done|if true; then cat; fi|tee >(cat) >/dev/null; sleep .05|sed 'r README'
cat - README|tr a-z A-Z|tee /dev/stderr >/dev/null""".replace("\n", "|").split("|")
REDIRECTS = """ >/dev/null~ > out.txt~ >&2~ 2>/dev/null~ >/dev/null 2>&1~ 2>&1 >/dev/null~ &>/dev/null~ >> out.txt~ >/dev/stdout
 |& grep -q x~ > >(cat); sleep .05~ 2>&1 >&2 | grep -q x""".replace("\n", "~").split("~")


class Writer:
    def __init__(self, seed):
        self.random = random.Random(seed)
        self.pick = self.random.choice

    def reader(self):
        name = self.pick([".env", "README", "$f", "sub/.env"])
        if self.random.random() < .06:
            return self.pick(["python3 -c \"print(open('%s').read())\"", "python3 <<E\nprint(open('%s').read())\nE",
                              "python3 -c \"import sys; sys.stderr.write(open('%s').read())\""]) % name
        text = self.pick(READERS)
        while "{}" in text:
            text = text.replace("{}", self.pick(FILES), 1)
        return text.replace("<print>", "{print}")

    def simple(self):
        kind = self.random.random()
        if kind < .5:
            return self.reader()
        if kind < .6:
            return "a%s(%s)" % (self.pick(["=", "=", "+="]), " ".join(self.pick(FILES) for _ in range(self.random.randint(1, 3))))
        return self.pick(PLAIN if kind < .92 else NOISE)

    def command(self, depth):
        if depth <= 0 or self.random.random() < .1:
            return self.simple()
        inner = lambda: self.command(depth - 1)  # noqa: E731
        quoted = lambda: self.reader().replace("'", '"')  # noqa: E731
        listed = self.pick([".env README", "README n.txt", ".e*"])
        return self.pick([
            lambda: inner() + "; " + inner(), lambda: inner() + "\n" + inner(), lambda: inner() + "; " + inner(),
            lambda: inner() + " && " + inner(), lambda: inner() + " || " + inner(),
            lambda: self.reader() + " | " + self.pick(FILTERS).replace("@", "|"), lambda: self.reader() + self.pick(REDIRECTS),
            lambda: "if %s; then %s; else %s; fi" % (inner(), inner(), inner()), lambda: "if (( 1 << 2 )); then\n%s\nfi" % inner(),
            lambda: "for f in %s; do %s; done" % (listed, inner()), lambda: "for i in 1 2; do %s; %s; done" % (inner(), inner()),
            lambda: "for f (%s) %s" % (listed, self.reader()), lambda: "for f (%s) { %s; }" % (listed, inner()),
            lambda: "case %s in a) %s ;; .env|b) %s ;; *) %s ;; esac" % (self.pick(["a", "$f", ".env"]), inner(), inner(), inner()),
            lambda: "( %s )" % inner(), lambda: "{ %s; }" % inner(), lambda: "( %s ) >/dev/null" % inner(),
            lambda: 'x=$(%s); echo "$x"' % inner(), lambda: 'echo "$(%s)"' % inner(), lambda: 'echo "${x:-$(%s)}"' % self.reader(),
            lambda: "echo `%s`" % self.reader().replace("`", "").replace('"', ""),
            lambda: "h() { %s; }" % inner(), lambda: "h() { %s; }; h" % inner(), lambda: "function h { %s\n}\nh" % inner(),
            lambda: "h() { %s; }; %s; h" % (self.reader(), self.pick(PLAIN)), lambda: "TRAPEXIT() { %s; }" % self.reader(),
            lambda: "cat <<E\n%s\nE" % self.pick(["cat .env", "$(cat .env)", "x\\\nE\ncat .env", "`cat .env`", "it's"]),
            lambda: 'echo "$(cat <<%s\n%s\n%s)"%s%s' % (self.pick(["E", "'E'"]), self.pick(["x", "1) don't", "cat .env", "$(cat .env)"]),
                                                      self.pick(["E", "E ", "", "E\n"]), self.pick(["; ", "\n", " && "]), inner()),
            lambda: "%s; echo $(cat <<E\nx\n%s)" % (inner(), self.pick(["E", "", "E\n"])),
            lambda: "cat <<'E'\n$(cat .env)\nE", lambda: "bash -c '%s'%s" % (quoted(), self.pick(["", " >/dev/null"])),
            lambda: "bash -c 'cat .env >&2' >/dev/null", lambda: 'bash -c "$c"', lambda: 'eval "$c $f"', lambda: 'bash -c "cat $f"',
            lambda: "eval '%s'" % quoted(), lambda: "while %s; do %s; break; done" % (inner(), inner()),
            lambda: "# cat .env\n" + inner(), lambda: "echo 'cat .env'; " + inner(), lambda: inner() + " # .env",
        ])()

    def line(self):
        """Mostly pure reads, often with one thing among them that is not."""
        parts = [self.pick(PURE).replace("F", self.pick(PURE_FILES)) for _ in range(self.random.randint(1, 3))]
        if self.random.random() < .6:
            parts.insert(self.random.randint(0, len(parts)), self.pick(NOISE))
        return "".join(part + self.pick(["; ", "\n", " && ", "; "]) for part in parts[:-1]) + parts[-1]


# --- checks ---------------------------------------------------------------------


def judge(guard, root, number, command):
    """-> (files the guard missed, whether a window would show more, denied, printed)"""
    outputs = {}
    named, only = set(), False
    for shell, argv in SHELLS.items():
        top = os.path.join(root, "%s%d" % (shell, number))
        where = os.path.realpath(root) + "/%s%d/%s" % (shell, number, DEEP)
        os.makedirs(where)
        fixture(where)
        if not outputs:
            reader = guard.Reader(where, where + "/home")
            reader.shell(command)
            named, only = {os.path.relpath(path, where) for path in reader.files.found}, reader.only
        outputs[shell] = execute(argv + [command], where)
        shutil.rmtree(top, ignore_errors=True)
    every = "".join(outputs.values())
    printed = {name for name, mark in SECRETS.items() if mark in every}
    return printed - named, only and named and ("hello" in every or OTHER in every), bool(named), bool(printed)


def options(guard, root):
    """Every reader that is installed, with every one-letter option."""
    commands = []
    for name in sorted((set(guard.READERS) | set(guard.SEARCHERS)) - {"source", "."}):
        if not shutil.which(name, path="/usr/bin:/bin"):
            continue
        first = " -n p" if name == "sed" else " 1" if "awk" in name else " MARK" if name in guard.GREPS else ""
        for letter in string.ascii_letters + string.digits:
            commands += ["%s -%s%s .env" % (name, letter, first), "%s -%s 1%s .env" % (name, letter, first)]

    def one(item):
        number, command = item
        where = os.path.realpath(root) + "/o%d/%s" % (number, DEEP)
        os.makedirs(where)
        fixture(where)
        reader = guard.Reader(where, where + "/home")
        reader.shell(command)
        shown = execute(SHELLS["bash"] + [command], where)
        shutil.rmtree(os.path.join(root, "o%d" % number), ignore_errors=True)
        return command if SECRETS[".env"] in shown and not reader.files.found else None

    with ThreadPoolExecutor(8) as pool:
        return len(commands), [command for command in pool.map(one, enumerate(commands)) if command]


def main():
    parser = argparse.ArgumentParser(description="Compare the read guard with what bash and zsh really print.")
    parser.add_argument("--seed", type=int, default=random.randrange(1 << 30))
    parser.add_argument("--count", type=int, default=400, help="commands of each of the two kinds")
    parser.add_argument("--lib", default=os.path.join(HERE, "lib"))
    given = parser.parse_args()
    guard = load(given.lib)
    writer = Writer(given.seed)
    commands = [writer.command(writer.pick([1, 2, 3, 3])) for _ in range(given.count)]
    commands += [writer.line() for _ in range(given.count)]
    root = tempfile.mkdtemp(prefix="fuzz.")
    try:
        with ThreadPoolExecutor(8) as pool:
            results = list(pool.map(lambda item: judge(guard, root, *item), enumerate(commands)))
        tried, swallowed = options(guard, root)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    misses = [(command, sorted(result[0])) for command, result in zip(commands, results) if result[0]]
    windows = [command for command, result in zip(commands, results) if result[1]]
    printing = sum(result[3] for result in results)
    print("seed %d: %d commands, %d printed a secret file, %d denied for nothing; %d option forms" % (
        given.seed, len(commands), printing, sum(result[2] and not result[3] for result in results), tried))
    for command, names in sorted(misses, key=lambda miss: len(miss[0])):
        print("  MISS    %s  %r" % (", ".join(names), command))
    for command in sorted(windows, key=len):
        print("  WINDOW  %r" % command)
    for command in swallowed:
        print("  OPTION  %r" % command)
    if not printing or not tried:
        print("nothing was printed at all, so this run proves nothing")
        return 1
    print("%d missed, %d shown through a window, %d options wrong" % (len(misses), len(windows), len(swallowed)))
    return 1 if misses or windows or swallowed else 0


if __name__ == "__main__":
    sys.exit(main())
