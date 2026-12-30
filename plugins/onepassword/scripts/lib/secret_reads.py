"""Which existing secret files does this tool call read into the conversation?

stdin: a PreToolUse or PostToolUse payload for Bash, Read or Grep. stdout: the
resolved path of each such file, then END, each NUL-terminated. With --only, no path
when the call prints anything besides those files. No END means the question was not
answered, and the caller must not take that for "none".

This replaced a match on "a reader word and a secret-looking name somewhere in the
command". Over two weeks that rule stopped the user 315 times, about nine in ten for
text in a heredoc, a jq field called .key, an --exclude. So the command is now read the
way the shell reads it, and a name counts only where a program would open it, only when
the file is there, and only when its content can reach the output.

It is an accident-preventer, not a sandbox. What it does not follow (find -exec, a
path built at run time, a remote shell) is left to redact.py, which looks at what
actually came out. Inside python/node/ruby code every quoted secret name counts as a
read: telling `print(".env")` from `open(".env")` there would open more than it closes.

The lexer is one loop with an explicit stack: nesting depth cannot overflow it, and
each character is read a bounded number of times.
"""
import glob as globbing
import itertools
import json
import os
import re
import stat
import sys
import time
from collections import deque

# --- names and files ----------------------------------------------------------

# Case-insensitive because the usual macOS volume is: `cat .ENV` opens .env.
SECRET = re.compile(
    r"\.env(?:[._-].*)?|\.envrc|\.netrc|\.pgpass|\.npmrc|\.git-credentials|credentials(?:\.json)?"
    r"|id_(?:rsa|ed25519|ecdsa).*|.*\.(?:pem|p12|pfx|jks|key)",
    re.I | re.S,
)
SAFE = re.compile(r".*\.(?:example|sample|tpl|template|op|pub|md|lock|ts|js|json5)", re.I | re.S)
BACKUP = re.compile(r"(?:.*/)?opgate/backups/(?:.*/)?[^/]*\.env", re.S)
PEM_MAX = 4 << 20
PEM_LABEL = re.compile(rb"-----BEGIN ([^\r\n-]{0,80})")
PATH_MAX = 4096


def secret_name(path):
    base = path.rsplit("/", 1)[-1]
    if SAFE.fullmatch(base):
        return False
    return bool(SECRET.fullmatch(base) or BACKUP.fullmatch(path))


def public_pem(path, info):
    """A certificate or public key, which is meant to be read."""
    if not path.lower().endswith(".pem") or not stat.S_ISREG(info.st_mode) or info.st_size > PEM_MAX:
        return False
    try:
        with open(path, "rb") as handle:
            data = handle.read(PEM_MAX + 1)
    except OSError:
        return False
    labels = PEM_LABEL.findall(data)
    return bool(labels) and not any(b"PRIVATE" in label for label in labels)


class Files:
    """The secret files found so far, in order, resolved the way grants.sh does."""

    def __init__(self):
        self.found = []
        self.seen = {}

    def add(self, path):
        if path not in self.seen:
            self.seen[path] = self.check(path)
        if self.seen[path] and self.seen[path] not in self.found:
            self.found.append(self.seen[path])
        return bool(self.seen[path])

    @staticmethod
    def check(path):
        if not secret_name(path):
            return None
        try:
            info = os.stat(path)
        except (OSError, ValueError):
            return None
        if stat.S_ISDIR(info.st_mode) or public_pem(path, info):
            return None
        return canonical(path)


def canonical(path):
    head, base = os.path.split(path)
    return os.path.realpath(head or "/").rstrip("/") + "/" + base


# --- reading a command line ---------------------------------------------------
#
# Inside a word, a character with a meaning to the shell is stored as a private-use
# character; the same character in quotes stays itself.

VAR, VAR_QUOTED, VAR_END, UNKNOWN, STAR, QUERY, BRACKET, OPEN, COMMA, CLOSE, TILDE, ELSE = map(chr, range(0xE000, 0xE00C))
MARKS = re.compile("[\ue000-\ue00b]")
REFERENCE = re.compile("[%s%s]([^%s]*)%s" % (VAR, VAR_QUOTED, VAR_END, VAR_END))
FALLBACK = re.compile(REFERENCE.pattern + ELSE)  # the `x:-` of ${x:-word}
ACTIVE = {"*": STAR, "?": QUERY, "[": BRACKET, "{": OPEN, ",": COMMA, "}": CLOSE}
WILD = {ord(char): ACTIVE[char] for char in "*?["}
PLAIN = {mark: char for char, mark in ACTIVE.items()}
PLAIN[TILDE], PLAIN[ELSE] = "~", ","

RUN = re.compile(r"[^\s\\'\"`$<>&|;()#*?\[{},~]+")
RUN_QUOTED = re.compile(r"[^\\\"`$]+")
RUN_PARAMETER = re.compile(r"[^\\'\"`$}]+")
INDEX = r"(\[(?:[^\]$`\"'\\{}()\s]|\$\w){0,80}\])?"
VARIABLE = re.compile(r"\$(?:([A-Za-z_]\w*)" + INDEX + r"|\{([A-Za-z_]\w*)" + INDEX + r"\}|[0-9@*#?$!-])")
# ${name:-word} and its relatives; any other ${...} matches as a bare "${".
PARAMETER = re.compile(r"\$\{(?:(\w+|[@*])" + INDEX + r":?([-=+?]))?")
TICK = re.compile(r"`([^`\\]*(?:\\.[^`\\]*)*)`", re.S)
ANSI = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S)
CALL = re.compile(r"\([ \t]*\)")
ASSIGNMENT = re.compile(r"([A-Za-z_]\w*)(\+?)=(.*)", re.S)
ASSIGNING = re.compile(r"[A-Za-z_]\w*\+?=")
TERMINAL = re.compile(r"/dev/(?:stdout|stderr|tty|fd/\d+)|/proc/self/fd/\d+|-")

LOOPS = {"if", "while", "until", "for", "select"}  # what is inside may not run, or run twice
ENDS = {"fi", "done"}
# zsh calls these functions by itself.
HOOKS = re.compile(r"TRAP[A-Z0-9]+|chpwd|precmd|preexec|periodic|zshexit|zshaddhistory|command_not_found_handler")
FILLERS = {"then", "elif", "else", "do", "!", "coproc"}
REWIND_MAX = 2000000
NESTED_MAX = 500


class Unparsable(Exception):
    pass


class Command:
    __slots__ = ("words", "inputs", "stdin", "outs", "targets", "texts", "op", "next", "compound", "loose", "code",
                 "functions", "array", "errors", "joined", "muted", "swallows")

    def __init__(self, op=";"):
        self.words, self.inputs, self.outs, self.targets, self.texts = [], [], [], [], []
        self.stdin = []  # (text, the same with its variables marked)
        self.op = op  # what stands before it: ; && || |
        self.next = None  # the command its output is piped to
        self.compound = False  # it opens a loop, a group or a condition
        self.loose = False
        self.code, self.functions = None, ()
        self.array = None  # x=(a b) is "=", x+=(a b) is "+", zsh's `for x (a b)` is "for"
        self.errors = False  # its stderr goes to a file
        self.joined = False  # its stderr goes down the pipe with its stdout
        self.muted = self.swallows = False

    def empty(self):
        return not (self.words or self.inputs or self.stdin or self.texts)


class Heredoc:
    __slots__ = ("command", "dash", "delimiter", "quoted")

    def __init__(self, command, dash):
        self.command, self.dash, self.delimiter, self.quoted = command, dash, "", False


class Code:
    """One level of shell code: the top, a subshell, a substitution, an array's items."""

    __slots__ = ("kind", "parent", "command", "word", "quoted", "target", "depth", "test", "cases", "braces", "name",
                 "array", "op")

    def __init__(self, kind, parent=None, name=None, array=None):
        self.kind, self.parent, self.name, self.array = kind, parent, name, array
        self.op = parent.command.op if parent else ";"  # what stands before the command it is in
        self.command, self.word, self.quoted, self.target = Command(), None, False, None
        self.depth = 0  # open if/while/for
        self.test = False  # inside [[ ]]
        self.cases = []  # per open `case`: True while a pattern is expected
        self.braces = []  # per open `{`: the function it is the body of, or None


class Lexer:
    """glued: end a heredoc inside $( ) as bash does, where the `)` of that is, too.

    zsh ends the body of `$(cat <<E` at a line that is only E. bash also takes `E)`, or
    no E at all, and goes on after the bracket.
    """

    def __init__(self, text, quoted=False, glued=False):
        self.glued, self.ends = glued, {}
        self.nested = self.forked = self.unclosed = False
        self.text = MARKS.sub("?", text)
        self.commands, self.heredocs, self.defined, self.functions = [], [], [], []
        self.code = Code("top")
        # Entries: ("code", Code) | ("dquote", Code) | ("arith", depth, start, heredocs)
        # | ("param", what closes it, word length, quoted). `code` is the innermost Code,
        # which owns the word being built.
        self.stack = [("code", self.code)]
        self.body = quoted  # an unquoted heredoc body: like "..." but `"` is a character
        self.pending = None  # the function whose body comes next
        self.subshells, self.rewound = set(), 0
        self.arithmetic = False
        if quoted:
            self.stack.append(("dquote", self.code))

    # words and commands

    def put(self, chars, quoted=False):
        code = self.code
        if code.word is None:
            code.word = []
        code.word.append(chars)
        code.quoted = code.quoted or quoted

    def end_word(self):
        code = self.code
        if code.word is None:
            return
        word, quoted, target = "".join(code.word), code.quoted, code.target
        code.word, code.quoted, code.target = None, False, None
        command = code.command
        if target is None:
            self.word(code, word, quoted)
        elif target == "in":
            command.inputs.append(word)
        elif target == "string":
            command.stdin.append((plain(word), word))
        elif isinstance(target, Heredoc):
            target.delimiter, target.quoted = plain(word), quoted
            self.heredocs.append(target)
        else:
            self.output(command, target, word)

    @staticmethod
    def output(command, target, word):
        """> file, >& 2, 2> file, 2>& 1, &> file"""
        command.targets.append(word)
        shown = terminal(word) and word != "-"
        if target in ("out", "both"):
            command.outs.append("terminal" if shown else "file")
            command.errors = not shown if target == "both" else command.errors
        elif target == "dup" and word == "2" and command.joined:
            pass  # 2>&1 >&2 with a pipe: both go down the pipe
        elif target == "dup" and word != "1":
            shown = shown or word.isdigit() or VAR in word or VAR_QUOTED in word
            command.outs.append("terminal" if shown else "file")
            command.errors = command.errors or not shown and word != "-"
        elif target == "errors":
            command.errors = not shown
        elif target == "errors-dup":
            command.joined = word == "1" and not command.outs
            command.errors = word == "-" or word == "1" and command.outs[-1:] == ["file"]

    def word(self, code, word, quoted):
        """A finished word: a shell keyword changes the state, any other is an argument."""
        words = code.command.words
        if code.kind == "array":
            words.append(word)
            return
        if code.test:
            code.test = word != "]]"
            words.append(word)
            return
        if code.cases and code.cases[-1]:  # `a` in `case x in a)`
            if word == "esac":
                code.cases.pop()
            return
        if words == ["function"]:
            self.pending = plain(word)
            words.append(word)
            return
        if word == OPEN and (not words or words[0] == "function" and len(words) == 2):
            self.open(code)
            return
        if not words and not quoted:
            if word == CLOSE and code.braces:
                self.close(code)
                return
            if word in FILLERS or word in ENDS or word == "esac" or word in LOOPS or word == "case":
                code.command.compound = True
                self.pending = None
            if word in FILLERS:
                return
            if word in ENDS:
                code.depth = max(0, code.depth - 1)
                return
            if word == "esac" and code.cases:
                code.cases.pop()
                return
            if word in LOOPS:
                code.depth += 1
                if word not in ("for", "select"):
                    return
            if word == BRACKET * 2:
                code.test = True
        self.pending = None
        words.append(word)
        if word == "in" and len(words) == 3 and words[0] == "case":
            code.cases.append(True)
            self.renew(code)

    def open(self, code):
        """`{`, perhaps the start of a function's body."""
        name, self.pending = self.pending, None
        code.braces.append(name)
        if name is not None:
            self.define(name)
        self.renew(code)
        code.command.compound = True

    def close(self, code):
        if code.braces.pop() is not None:
            self.functions.pop()
        code.command.compound = True

    def define(self, name):
        if len(self.functions) >= 20:
            raise Unparsable
        self.defined.append(name)
        self.functions.append(name)

    @staticmethod
    def renew(code):
        """Drop the words so far (a `case` head, a pattern), keep what was in backticks."""
        old = code.command
        code.command = Command(old.op)
        code.command.texts = old.texts

    def end_command(self, op=";"):
        self.end_word()
        code = self.code
        code.target = None
        command = code.command
        if command.empty():
            if op == ";" and command.op != ";" and not command.compound:
                return  # a line break after && or |
        else:
            command.code, command.functions = code, tuple(self.functions)
            command.loose = bool(code.depth or code.cases or self.functions)
            self.commands.append(command)
        code.command = Command(op)
        if op == "|":
            command.next = code.command

    # nesting

    def enter(self, kind, name=None, array=None):
        if len(self.stack) > NESTED_MAX:
            raise Unparsable
        self.code = Code(kind, self.code, name, array)
        self.stack.append(("code", self.code))

    def leave(self):
        code = self.code
        if code.kind == "array":
            self.end_word()
            items = code.command
        else:
            self.end_command()
        if code.test or code.cases:
            raise Unparsable
        for name in code.braces + ([code.name] if code.kind == "paren" else []):
            if name is not None:
                self.functions.pop()
        self.stack.pop()
        self.code = code.parent
        if code.kind == "array":  # x=(a b): like `for x in a b`
            items.words[:0] = ["for", code.name, "in"]
            items.array = code.array
            items.code, items.functions = self.code, tuple(self.functions)
            items.loose = bool(self.code.depth or self.code.cases or self.functions)
            self.commands.append(items)
            if code.array == "for":  # what follows is the loop's body
                self.renew(self.code)
                self.code.command.compound = True

    def arith(self, i):
        """Inside $(( )) or (( )): `<<` is a shift; only a substitution runs code."""
        text, (_, depth, start, heredocs) = self.text, self.stack[-1]
        self.arithmetic = True
        while i < len(text):
            char = text[i]
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    self.stack.pop()
                    return i + 1
                if depth == 1 and text[i + 1 : i + 2] != ")":
                    # `((cmd) | cmd)`: two subshells after all. Read it again as such.
                    self.rewound += i - start
                    if self.rewound > REWIND_MAX:
                        raise Unparsable
                    self.stack.pop()
                    del self.heredocs[heredocs:]
                    self.subshells.add(start)
                    return start
            elif char == "`":
                self.stack[-1] = ("arith", depth, start, heredocs)
                return self.tick(i)
            elif text.startswith("$(", i) and not text.startswith("$((", i):
                self.stack[-1] = ("arith", depth, start, heredocs)
                self.enter("sub")
                return i + 2
            i += 1
        raise Unparsable

    def in_quotes_now(self):
        top = self.stack[-1]
        return top[0] == "dquote" or top[0] == "param" and top[3]

    def dollar(self, i):
        text, quoted = self.text, self.in_quotes_now()
        if text.startswith("$((", i) and i not in self.subshells:
            self.put(UNKNOWN)
            self.stack.append(("arith", 2, i, len(self.heredocs)))
            return i + 3
        if text.startswith("$(", i):
            self.put(UNKNOWN)
            self.enter("sub")
            return i + 2
        found = VARIABLE.match(text, i)
        if found:
            name = found[1] or found[3]
            value = "%s%s%s" % (VAR_QUOTED if quoted else VAR, name, VAR_END)
            index = found[2] or found[4]
            element = value[:-1] + index + VAR_END if index else value
            if found[2]:  # zsh takes $x[1] for an element, bash for $x and then a pattern
                element = OPEN + element + COMMA + value + ("[" if quoted else BRACKET) + index[1:] + CLOSE
            self.put(element if name else UNKNOWN)
            return found.end()
        found = PARAMETER.match(text, i)
        if found:
            value = "%s%s%s%s" % (VAR_QUOTED if quoted else VAR, found[1], found[2] or "", VAR_END)
            # ${x:-word} stands for x or for word, which is what {$x,word} says; ${x:+word}
            # for word or nothing; ${x:?word} for x.
            before, after = {"+": (OPEN + COMMA, CLOSE), "?": (value, ""), None: ("", UNKNOWN)}.get(
                found[3], (OPEN + value + ELSE, CLOSE))
            self.put(before)
            self.stack.append(("param", after, len(self.code.word), quoted))
            return found.end()
        self.put("$")
        return i + 1

    def in_parameter(self, i):
        text, (_, after, length, quoted) = self.text, self.stack[-1]
        run = RUN_PARAMETER.match(text, i)
        if run:
            self.put(run[0] if quoted else run[0].translate(WILD))
            return run.end()
        char = text[i]
        if char == "}":
            self.stack.pop()
            if after != CLOSE:
                del self.code.word[length:]
            self.put(after)
            return i + 1
        if char == "\\":
            if text[i + 1 : i + 2] != "\n":
                self.put(text[i + 1 : i + 2])
            return i + 2
        if char == '"':
            self.stack.append(("dquote", self.code))
            return i + 1
        if char == "'":
            if quoted:
                self.put(char)
                return i + 1
            return self.single(i)
        return self.tick(i) if char == "`" else self.dollar(i)

    def single(self, i):
        end = self.text.find("'", i + 1)
        if end < 0:
            raise Unparsable
        self.put(self.text[i + 1 : end], True)
        return end + 1

    def tick(self, i):
        """`...` is unescaped first and read as code of its own after that."""
        found = TICK.match(self.text, i)
        if not found:
            raise Unparsable
        escaped = r'\\([`$\\"])' if self.in_quotes_now() else r"\\([`$\\])"
        self.code.command.texts.append((re.sub(escaped, r"\1", found[1]), False))
        if self.stack[-1][0] != "arith":
            self.put(UNKNOWN)
        return found.end()

    # the loop

    def run(self):
        i, size = 0, len(self.text)
        step = {"arith": self.arith, "dquote": self.in_quotes, "param": self.in_parameter, "code": self.in_code}
        while i < size:
            i = step[self.stack[-1][0]](i)
        self.read_heredocs(size)
        base = 2 if self.body else 1
        if any(entry[0] != "code" for entry in self.stack[base:]):
            raise Unparsable
        while len(self.stack) > base:
            self.unclosed = True
            self.leave()
        self.end_command()
        if self.code.test or self.code.cases or self.functions:
            raise Unparsable
        return self

    def in_quotes(self, i):
        text = self.text
        run = RUN_QUOTED.match(text, i)
        if run:
            self.put(run[0], True)
            return run.end()
        char = text[i]
        if char == '"':
            if self.body and len(self.stack) == 2:
                self.put(char)
            else:
                self.put("", True)
                self.stack.pop()
            return i + 1
        if char == "\\":
            after = text[i + 1 : i + 2]
            if after != "\n":
                self.put(after if after and after in '$`"\\' else "\\" + after, True)
            return i + 2
        return self.tick(i) if char == "`" else self.dollar(i)

    def in_code(self, i):
        text, code = self.text, self.code
        run = RUN.match(text, i)
        if run:
            self.put(run[0])
            return run.end()
        char = text[i]
        after = text[i + 1 : i + 2]
        pattern = bool(code.cases) and code.cases[-1]
        if char in "<>&|;()\n" and (code.test or pattern):
            # Inside [[ ]] these compare and combine; `a|b)` is a pattern. The word before
            # them comes first: it may be the `]]` or the `esac` that ends that.
            self.end_word()
            pattern = bool(code.cases) and code.cases[-1]
            if code.test or pattern and char in "&|;":
                return i + 1
        if char == "\n":
            if code.kind == "array":
                self.end_word()
                return i + 1
            self.end_command()
            return self.read_heredocs(i + 1)
        if char.isspace():
            self.end_word()
            return i + 1
        if char == "#":
            if code.word is not None:
                self.put(char)
                return i + 1
            end = text.find("\n", i)
            return len(text) if end < 0 else end
        if char == "\\":
            if after != "\n":
                self.put(after, True)
            return i + 2
        if char == "'":
            return self.single(i)
        if char == '"':
            self.stack.append(("dquote", code))
            return i + 1
        if char == "`":
            return self.tick(i)
        if char == "$":
            if after == "'":
                found = ANSI.match(text, i)
                if not found:
                    raise Unparsable
                self.put(re.sub(r"\\(.)", r"\1", found[1], flags=re.S), True)
                return found.end()
            return i + 1 if after == '"' else self.dollar(i)
        if char in "<>":
            return self.redirect(i)
        if char == "&" and after == ">":
            self.end_word()
            return self.redirect(i + 1, True)
        if char in "&|;":
            if char == ";" and code.cases and after and after in ";&":
                self.end_command()
                code.cases[-1] = True
                return i + (3 if text.startswith(";;&", i) else 2)
            double = after == char or char == "|" and after == "&"
            if char == "|" and after == "&":
                self.end_word()
                code.command.joined = True
            self.end_command("|" if char == "|" and after != "|" else char * 2 if double and char != ";" else ";")
            return i + (2 if double else 1)
        if char == "(":
            return self.parenthesis(i, pattern)
        if char == ")":
            self.end_word()
            if pattern and code.cases:
                code.cases[-1] = False
                self.renew(code)
            elif code.kind != "top":
                self.leave()
            else:
                self.end_command()
            return i + 1
        if char == "~":
            first = code.word is None or len(code.word) == 1 and not code.quoted and ASSIGNING.fullmatch(code.word[0])
            self.put(TILDE if first else char)
            return i + 1
        self.put(ACTIVE[char])
        return i + 1

    def parenthesis(self, i, pattern):
        text, code = self.text, self.code
        words = code.command.words
        if pattern and code.word is None:
            return i + 1
        if code.word is None:
            if text.startswith("((", i) and i not in self.subshells and words in ([], ["for"]):
                self.stack.append(("arith", 2, i, len(self.heredocs)))
                return i + 2
            if len(words) == 2 and words[0] in ("for", "select"):
                self.enter("array", words[1], "for")
                return i + 1
        else:
            word = "".join(code.word)
            found = ASSIGNMENT.fullmatch(word)
            if found and not found[3] and not code.quoted:
                code.word = None
                self.enter("array", found[1], found[2] or "=")
                return i + 1
            found = CALL.match(text, i)
            if found and words in ([], ["function"]):
                code.word, code.quoted = None, False
                self.renew(code)
                self.pending = plain(word)
                return found.end()
        self.end_word()
        name, self.pending = self.pending, None
        if name is not None:
            self.renew(code)
            self.define(name)
        code.command.compound = True
        self.enter("paren", name)
        return i + 1

    def redirect(self, i, both=False):
        text, code = self.text, self.code
        descriptor = ""
        if code.word is not None and "".join(code.word).isdigit():
            descriptor, code.word = "".join(code.word), None  # 2>
        self.end_word()
        if text.startswith(("<(", ">("), i):
            self.put(UNKNOWN)
            self.enter("sub")
            return i + 2
        if text.startswith("<<<", i):
            code.target = "string"
            return i + 3
        if text.startswith("<<", i):
            dash = text.startswith("<<-", i)
            code.target = Heredoc(code.command, dash)
            return i + (3 if dash else 2)
        after = text[i + 1 : i + 2]
        if text[i] == "<":
            code.target = "skip" if after == "&" else "in"
            return i + (2 if after in ("&", ">") else 1)
        kind = "both" if both else {"": "out", "1": "out", "2": "errors"}.get(descriptor, "skip")
        code.target = {"out": "dup", "errors": "errors-dup"}.get(kind, kind) if after == "&" else kind
        return i + (2 if after in (">", "|", "&") else 1)

    def read_heredocs(self, i):
        if not self.heredocs:
            return i
        code = self.code
        while code.kind not in ("top", "sub"):
            code = code.parent
        inside = code.kind == "sub"
        self.nested = self.nested or inside
        for doc in self.heredocs:
            start = i
            stop, i = self.end_of(doc, start, self.last_line)
            if inside:
                glued = self.end_of(doc, start, self.glued_line)
                self.forked = self.forked or glued[0] < stop
                if self.glued:
                    stop, i = glued if glued[0] < stop else self.bracket(start, stop) or (stop, i)
            body = self.text[start:stop]
            doc.command.stdin.append((body, body if doc.quoted else VARIABLE.sub(marked, body)))
            if not doc.quoted and ("$(" in body or "`" in body):
                doc.command.texts.append((body, True))
        self.heredocs = []
        return i

    def end_of(self, doc, i, find):
        """-> (where the body stops, where the code goes on)

        The answer holds for every body that starts before that place. Without this, many
        heredocs with no end would each search the whole text.
        """
        key = (doc.delimiter, doc.dash, doc.quoted, find.__name__)
        if key not in self.ends or self.ends[key][0] < i:
            self.ends[key] = find(doc, i)
        return self.ends[key]

    def last_line(self, doc, i):
        text = self.text
        while True:
            stop, parts = i, []
            while True:
                end = text.find("\n", i)
                line = text[i:] if end < 0 else text[i:end]
                i = len(text) if end < 0 else end + 1
                if doc.quoted or end < 0 or (len(line) - len(line.rstrip("\\"))) % 2 == 0:
                    break
                parts.append(line[:-1])  # a backslash joins the next line to this one
            line = "".join(parts) + line
            if (line.lstrip("\t") if doc.dash else line) == doc.delimiter:
                return stop, i
            if end < 0:
                return len(text), i

    def glued_line(self, doc, i):
        """`E)` where a line that is only E should be"""
        tabs = r"\t*" if doc.dash else ""
        found = re.compile(r"^%s%s[ \t]*(?=\))" % (tabs, re.escape(doc.delimiter)), re.M).search(self.text, i)
        return found.span() if found else (len(self.text), len(self.text))

    def bracket(self, start, stop):
        """The first `)` in the body that nothing in the body opened"""
        depth = 0
        for found in re.compile(r"[()]").finditer(self.text, start, stop):
            depth += 1 if found[0] == "(" else -1
            if depth < 0:
                return found.start(), found.start()
        return None


def readings(text, quoted):
    """The text as zsh reads it and, where a heredoc makes that differ, as bash does."""
    first = Lexer(text, quoted)
    try:
        parsed = [first.run()]
    except Unparsable:
        parsed = []
    if first.nested and (first.forked or first.unclosed or not parsed):
        try:
            second = Lexer(text, quoted, True).run()
            parsed = [second] if first.unclosed else [*parsed, second]
        except Unparsable:
            pass
    return parsed


def marked(found):
    name = found[1] or found[3]
    return VAR_QUOTED + name + VAR_END if name else found[0]


def terminal(word):
    """Does writing there show it? /dev/stdout does, and so may the reader behind >( )."""
    return UNKNOWN in word or bool(TERMINAL.fullmatch(plain(word)))


def plain(word):
    """The word as text, for code that will be read again."""
    word = REFERENCE.sub(r"$\1", word)
    return MARKS.sub(lambda m: PLAIN.get(m[0], ""), word)


# --- what a program does with its arguments -------------------------------------

SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
# interpreter -> letters that take code, letters that take another argument, letters that
# take the rest of their own word, long options for code, long options with an argument
CODE_FLAGS = {
    "python": ("c", "WXQ", "", (), ("--check-hash-based-pycs",)),
    "pypy": ("c", "WX", "", (), ()),
    "perl": ("eE", "I", "mMiFxCD", (), ()),
    "ruby": ("e", "rICEK", "iFxTW", (), ()),
    "php": ("rBRE", "dcfzt", "", ("--run",), ("--define", "--php-ini", "--file")),
    "node": ("ep", "rC", "", ("--eval", "--print"), ("--require", "--import", "--loader", "--experimental-loader",
                                                     "--env-file", "--env-file-if-exists", "--conditions", "--title")),
    "bun": ("ep", "r", "", ("--eval", "--print"), ("--preload", "--env-file")),
    "deno": ("", "", "", (), ()),
}
# These print their files. The letters are the short options that take the next word as
# their argument, on macOS and on Linux both: where the two differ, or the argument is
# optional and so never the next word (`pr -n`), that word is a file.
READERS = {
    "cat": "", "bat": "lrHm", "head": "nc", "tail": "ncb", "less": "jkpPtTxyzh", "more": "nt", "strings": "nte",
    "xxd": "cglosn", "od": "AjNt", "hexdump": "ens", "nl": "bdfhilnsvw", "base64": "bwo", "cut": "bcdf", "paste": "d",
    "sort": "kStTo", "uniq": "fsw", "diff": "xXILUCWDFS", "cmp": "in", "comm": "", "join": "aejotv12", "rev": "",
    "tac": "s", "fold": "w", "column": "cs", "fmt": "wdl", "expand": "t", "unexpand": "t", "pr": "hlow",
    "source": "", ".": "",
}
READER_LONGS = {  # their long options whose argument is not a file they print
    "--exclude", "--exclude-from", "--label", "--ignore-matching-lines", "--width", "--starting-file", "--ifdef",
    "--file-name", "--language", "--theme", "--line-range", "--highlight-line", "--style", "--color", "--paging",
    "--pager", "--decorations", "--wrap", "--tabs", "--map-syntax", "--output", "--key", "--field-separator",
    "--buffer-size", "--temporary-directory", "--parallel", "--batch-size", "--lines", "--bytes", "--sleep-interval",
    "--pid", "--delimiter", "--fields", "--characters", "--output-delimiter", "--separator", "--break",
}
# The first operand is a pattern or a script, unless an option gave it.
SEARCHERS = {
    "grep": "efmABCDd", "egrep": "efmABCDd", "fgrep": "efmABCDd", "rg": "efgmABCtTMrjEd", "ag": "ABCGmp",
    "sed": "ef", "awk": "Ffv", "gawk": "Ffv", "mawk": "Ffv",
}
GREPS = {"grep", "egrep", "fgrep", "rg", "ag"}
SEARCH_LONGS = {
    "--regexp", "--file", "--expression", "--exclude", "--exclude-dir", "--exclude-from", "--include", "--glob",
    "--iglob", "--type", "--type-not", "--max-count", "--after-context", "--before-context", "--ignore-file",
    "--replace", "--field-separator", "--assign", "--max-depth", "--binary-files", "--directories", "--devices", "--label",
}
# grep takes a colour or a context only after "=", so `grep --color always .env` reads .env.
RG_LONGS = SEARCH_LONGS | {
    "--color", "--colors", "--sort", "--sortr", "--encoding", "--engine", "--context", "--path-separator", "--pre",
    "--pre-glob", "--type-add", "--type-clear", "--threads", "--max-columns", "--max-filesize", "--context-separator",
    "--field-context-separator", "--field-match-separator", "--dfa-size-limit", "--regex-size-limit",
    "--hyperlink-format", "--hostname-bin",
}
RECURSIVE = {"-r", "-R", "--recursive", "--dereference-recursive"}
COUNTS = {  # scripts that print line numbers and no line
    "sed": re.compile(r"\s*\$?\s*=\s*"), "awk": re.compile(r"\s*END\s*\{\s*print\s+NR\s*;?\s*\}\s*"),
}
QUIET = {"--quiet", "--silent", "--count", "--count-matches", "--files-with-matches", "--files-without-match", "--files"}
# What reaches these on stdin does not come out again.
MUTE = {"wc", "shasum", "sha1sum", "sha256sum", "md5", "md5sum", "true", ":", "pbcopy"}
# What a command line may hold for a window to cover its output: programs that print their
# input and nothing else, with the short options that keep it so. No other option, no other
# program: a line with anything else in it is redacted like any other output.
ALONE = {
    "cat": "AbeEnstTuv", "head": "cnqv", "tail": "bcnqrv", "nl": "bdfhilnpsvw", "rev": "", "tac": "", "cut": "bcdfnsw",
    "fold": "bsw", "paste": "ds", "column": "cstx", "expand": "t", "unexpand": "at", "tr": "cCdsu", "wc": "cLlmw",
    "uniq": "cdDfisuw", "sort": "bcCdfghikmMnrstuVz", "comm": "i", "diff": "abBcdeiqtTuUwyW", "cmp": "bls",
    "strings": "ant", "xxd": "bcegilpsu", "od": "AabcdjNtvx", "hexdump": "Cbcdnosvx", "base64": "bdDiw",
    "grep": "abcEeFGhHilLmnoPqsvwxABC", "egrep": "bceEhHilLmnoqsvwxABC", "fgrep": "bceFhHilLmnoqsvwxABC",
    "rg": "bceFhHiIlmnNopPsqSvwxABC", "sed": "neE",
}
SED_PRINT = re.compile(r"[\d,$;pqd ]*")
WRAPPERS = {  # wrapper -> short options, long options that take an argument
    "sudo": ("ughpCUrtDRT", ("--user", "--group", "--host", "--prompt", "--chdir", "--close-from", "--role", "--type",
                             "--command-timeout", "--chroot", "--other-user")),
    "doas": ("uC", ()), "env": ("uCSP", ("--unset", "--chdir", "--split-string")), "command": ("", ()),
    "builtin": ("", ()), "exec": ("a", ()), "nohup": ("", ()), "time": ("", ()), "gtime": ("of", ("--format", "--output")),
    "nice": ("n", ("--adjustment",)), "ionice": ("cnp", ("--class", "--classdata", "--pid")),
    "timeout": ("sk", ("--signal", "--kill-after")), "gtimeout": ("sk", ("--signal", "--kill-after")),
    "stdbuf": ("ioe", ("--input", "--output", "--error")),
    "xargs": ("nPILsdaEJRS", ("--max-args", "--max-procs", "--delimiter", "--arg-file", "--max-chars")),
    "caffeinate": ("tw", ()), "setsid": ("", ()), "noglob": ("", ()), "nocorrect": ("", ()), "repeat": ("", ()),
}
IN_SHELL = {"builtin", "command", "noglob", "nocorrect"}  # a cd behind these still moves the shell
GNU = {"g" + name: name for name in {*READERS, *SEARCHERS, *MUTE, *WRAPPERS, "dd", "cp", "tee"} - {"awk", "time", "timeout"}}
SETTERS = {"read", "unset", "eval", "source", ".", "mapfile", "readarray", "getopts", "printf", "let", "vared", "trap"}
SKIPPED = FILLERS | {"if", "while", "until", OPEN, CLOSE, "{", "}"}  # after a wrapper: time { ...
DECLARE = {"export", "local", "declare", "readonly", "typeset"}
LITERAL = re.compile(r"\"((?:[^\"\\\n]|\\.){1,4096})\"|'((?:[^'\\\n]|\\.){1,4096})'|`((?:[^`\\\n]|\\.){1,4096})`")
# Code that may write somewhere else than to stdout.
TO_STDERR = re.compile(r"stderr|console\.(?:error|warn|trace)|\bwarn\b|/dev/(?:tty|fd)|php://", re.I)
GROUP = re.compile("%s([^%s%s]*%s[^%s%s]*)%s" % (OPEN, OPEN, CLOSE, COMMA, OPEN, CLOSE, CLOSE))
VALUES_MAX = 64
SPELLED_MAX = 400000  # characters of code built from the values of variables
TEXTS_MAX = 2000
CHARS_MAX = 600_000  # of those texts together: a heredoc in a heredoc in ... is read once per level
NAMES_MAX = 1000
DIRS_MAX = 50


def unique(items, most):
    return list(itertools.islice(dict.fromkeys(items), most))


def parse(args, letters, longs):
    """getopt: -> (operands, [(option, argument)])"""
    operands, options, i = [], [], 0
    while i < len(args):
        arg = args[i]
        i += 1
        if arg == "--":
            operands += args[i:]
            break
        if arg.startswith("--"):
            option, equals, value = arg.partition("=")
            if not equals and option in longs and i < len(args):
                value = args[i]
                i += 1
            options.append((option, value))
        elif arg.startswith("-") and len(arg) > 1:
            for n, letter in enumerate(arg[1:], 2):
                if letter in letters:
                    value = arg[n:]
                    if not value and i < len(args):
                        value = args[i]
                        i += 1
                    options.append(("-" + letter, value))
                    break
                options.append(("-" + letter, ""))
        else:
            operands.append(arg)
    return operands, options


def arguments(words, i):
    """The words after the program at i. BSD sed takes no option after its script: there
    `sed s/a/b/ -i .env` changes nothing and prints the file."""
    args = words[i + 1 :]
    if i < len(words) and sys.platform == "darwin" and plain(words[i]).rsplit("/", 1)[-1] == "sed":
        n = 0
        while n < len(args) and args[n].startswith("-") and args[n] not in ("-", "--"):
            n += 2 if args[n] in ("-e", "-f", "-i", "-I") else 1
        args = args[:n] + ["--"] + args[n:]
    return args


def program(word):
    """The program's name; Homebrew's gsed is sed."""
    name = plain(word).rsplit("/", 1)[-1]
    return GNU.get(name, name)


class State:
    """Where the shell is and what its variables hold, at one point of the command."""

    __slots__ = ("dirs", "maybe", "after", "old", "stack", "variables", "arrays", "loose", "exact", "looped")

    def __init__(self, dirs, variables, loose=None, maybe=()):
        self.dirs = dirs
        self.maybe = list(maybe)  # directories of a cd that may or may not have run
        self.after = None  # self.dirs once the && list ends, when its cd may have failed
        self.old, self.stack = [], []  # where `cd -` and `popd` go
        self.variables = variables
        self.arrays = {}  # name -> its elements, while each is known
        self.loose = loose if loose is not None else {}
        self.exact = {"HOME", "PWD"}  # these hold what `variables` says and nothing else
        self.looped = set()  # the loop variables so far

    def copy(self):
        new = State(list(self.dirs), dict(self.variables), self.loose, self.maybe)
        new.old, new.stack, new.arrays = self.old, list(self.stack), dict(self.arrays)
        new.exact, new.looped = set(self.exact), set(self.looped)
        return new

    def snapshot(self):
        """For code that another shell reads: it may not have these variables at all."""
        names = itertools.chain(self.variables, self.loose)
        new = State(self.lookup(), {name: unique(self.get(name), VALUES_MAX) for name in names})
        new.old, new.stack, new.arrays = self.old, list(self.stack), dict(self.arrays)
        return new

    def get(self, name):
        """The values it may have: `x`, or `x[1]` for one element."""
        name, _, index = name.partition("[")
        if name in ("PWD", "OLDPWD"):
            return self.lookup() if name == "PWD" else self.old
        if name in self.arrays and name not in self.loose and re.fullmatch(r"-?\d{1,6}\]", index):
            items, n = self.arrays[name], int(index[:-1])
            # bash counts from 0 and zsh from 1. From the end both count alike.
            return unique((items[k] for k in ([n, n - 1] if n > 0 else [n]) if -len(items) <= k < len(items)), 2)
        return self.variables.get(name, []) + self.loose.get(name, [])

    def set(self, name, values, mode, elements=None, exact=False):
        """An assignment that is sure to run, and to run once. mode: "=" or "+"."""
        if mode == "+" and elements is None:
            values = ["".join(pair) for pair in itertools.product(self.get(name) or [""], values)]
        elif mode == "+":
            values = self.get(name) + values
            elements = self.arrays[name] + elements if elements and name in self.arrays else None
        self.variables[name] = unique(values, VALUES_MAX)
        self.arrays.pop(name, None)
        if elements:
            self.arrays[name] = elements
        if exact and (mode == "=" or name in self.exact):
            self.exact.add(name)
        else:
            self.exact.discard(name)

    def certain(self, name):
        """It is set, to the values known here and no others."""
        return name in self.exact and name not in self.loose

    def lookup(self):
        return unique(self.dirs + self.maybe, DIRS_MAX)


class Reader:
    def __init__(self, cwd, home):
        self.home, self.cwd = home, cwd
        self.files = Files()
        self.only = True  # nothing but the secret files is printed
        self.spelled = 0
        self.stop = None  # when to give up walking directories

    # words -> paths

    def values(self, word, state, split=True):
        """Every literal text the word can stand for. Unknown parts give none."""
        if not MARKS.search(word):
            return [word]
        if ELSE in word:  # the word of ${x:-word} is out when x is known to be set
            word = FALLBACK.sub(
                lambda m: m[0][:-1] + COMMA + UNKNOWN * (state.certain(m[1]) and all(state.get(m[1]) or [""])), word)
        words = [word]
        if VAR in word or VAR_QUOTED in word:
            parts = REFERENCE.split(word)
            choices = [state.get(p) or [UNKNOWN] if n % 2 else [p] for n, p in enumerate(parts)]
            words = ["".join(c) for c in itertools.islice(itertools.product(*choices), VALUES_MAX)]
            if split and word[0] == VAR and len(parts) == 3 and not parts[2]:
                words += [w for value in words for w in value.split()[:VALUES_MAX] if w != value]
        return [w for w in self.braces(words) if UNKNOWN not in w]

    @staticmethod
    def braces(words):
        done, todo = [], deque(words)
        while todo and len(done) + len(todo) <= VALUES_MAX * 4:
            word = todo.popleft()
            found = GROUP.search(word) if OPEN in word and len(word) <= PATH_MAX else None
            if found:
                todo += [word[: found.start()] + part + word[found.end() :] for part in found[1].split(COMMA)]
            else:
                done.append(word)
        return done + list(todo)

    def spell(self, words, state):
        """Code that is put together from words: as written, and with the variables filled in."""
        texts = [" ".join(map(plain, words))]
        if any(VAR in word or VAR_QUOTED in word for word in words):
            choices = [self.values(word, state, split=False) or [word] for word in words]
            for choice in itertools.islice(itertools.product(*choices), VALUES_MAX):
                self.spelled += sum(map(len, choice))
                if self.spelled > SPELLED_MAX:
                    break
                texts.append(" ".join(map(plain, choice)))
        return unique(texts, VALUES_MAX)

    def tilde(self, value):
        """~ and ~/x are at home, ~name is somebody else's."""
        if value[:1] != TILDE:
            return value
        user, slash, rest = value[1:].partition("/")
        home = os.path.expanduser("~" + user) if user and not MARKS.search(user) else self.home
        return value if home.startswith("~") else home + slash + rest

    def paths(self, value, dirs):
        """-> (what the word names, how: "name", "glob" or, when it was not all looked at, "deep")"""
        if len(value) > PATH_MAX:
            return [], "name"
        value = self.tilde(value)
        if not any(mark in value for mark in (STAR, QUERY, BRACKET)):
            return [os.path.join(d, plain(value)) for d in dirs], "name"
        pattern = "".join(PLAIN.get(c, "[%s]" % c if c in "*?[" else c) for c in value)
        found, deep = [], False
        for d in dirs:
            full = pattern if pattern.startswith("/") else globbing.escape(d) + "/" + pattern
            deep = "/**/" in full
            found += self.deep(full) if deep else itertools.islice(globbing.iglob(full), 5000)
        return found, "deep" if deep else "glob"

    def deep(self, pattern):
        """zsh's **/ is any number of directories, none included. Hidden ones are left out."""
        above, below = pattern.split("/**/", 1)
        todo = deque(itertools.islice(globbing.iglob(above or "/"), DIRS_MAX))
        while todo and not self.late():
            here = todo.popleft()
            full = globbing.escape(here) + "/" + below
            yield from self.deep(full) if "/**/" in full else itertools.islice(globbing.iglob(full), 5000)
            try:
                with os.scandir(here) as entries:
                    todo += [e.path for e in itertools.islice(entries, WALK_MAX)
                             if e.name[0] != "." and e.name != "node_modules" and e.is_dir(follow_symlinks=False)]
            except OSError:
                continue

    def late(self):
        self.stop = self.stop or time.monotonic() + WALK_SECONDS
        return time.monotonic() > self.stop

    def read(self, words, state, dirs=None):
        """-> (a secret file is among them, and there is nothing else)"""
        hit, clean = False, True
        for word in words:
            values = self.values(word, state)
            clean = clean and bool(values)
            for value in values:
                paths, how = self.paths(value, dirs or state.lookup())
                found = [self.files.add(path) for path in paths]
                hit = hit or any(found)
                clean = clean and how != "deep" and bool(found) and (all(found) if how == "glob" else any(found))
        return hit, hit and clean

    # commands

    def shell(self, text):
        start = State([self.cwd], {"HOME": [self.home]})
        start.old = [self.cwd]  # zsh starts with OLDPWD set
        whole, todo, count, chars = text, deque([(text, False, start, False)]), 0, 0
        while todo:
            text, quoted, state, silent = todo.popleft()
            count += 1
            chars += len(text)
            if count > TEXTS_MAX or count > 1 and chars > CHARS_MAX:
                self.only = False
                self.guess(whole, start)
                break
            lexers = readings(text, quoted)
            if not lexers:
                self.only = False
                self.guess(text, state)
            for lexer in lexers:
                self.follow(lexer, text, state.copy(), silent, todo)
                self.only = self.only and not quoted

    def follow(self, lexer, text, state, silent, todo):
        if lexer.defined or lexer.arithmetic:
            self.only = False
        commands = self.called(lexer, text)
        self.mute(commands, silent)
        anytime = self.uncertain(commands, state, lexer.code)
        went = self.run(commands, {lexer.code: state}, bool(lexer.defined), todo)
        if lexer.defined:
            # A function's body runs where and when it is called: go over it once more
            # with every directory and every value there is in the whole text.
            anytime.maybe = unique(anytime.maybe + state.maybe + went, DIRS_MAX)
            self.run([c for c in commands if c.functions], {lexer.code: anytime}, True, todo)

    def run(self, commands, states, functions, todo):
        """Read them in order; what they hand to another shell goes on `todo`. -> directories"""
        went = []
        for command in commands:
            here = self.state(states, command.code)
            if command.op != "&&" and here.after is not None:
                here.dirs, here.after = here.after, None
            more = self.command(command, here, functions)
            if here.dirs != went[-1:]:
                went = unique(went + here.dirs, DIRS_MAX)
            if more:
                saved = here.snapshot()
                todo += [(code, body, saved.copy(), hush) for code, body, hush in more]
        return went

    @staticmethod
    def state(states, code):
        """A subshell starts from its parent's state and never changes it."""
        if code not in states:
            inner, above = code, code.parent
            while above not in states:
                inner, above = above, above.parent
            states[code] = states[above].copy()
            if inner.op != "&&" and states[above].after is not None:
                states[code].dirs = list(states[above].after)
        return states[code]

    @staticmethod
    def called(lexer, text):
        """Without the bodies of functions that nothing names again."""
        names = set(lexer.defined)
        if not names or len(names) > 50:
            return lexer.commands
        unused = {n for n in names if not HOOKS.fullmatch(n)
                  and len(re.findall(r"(?<![\w-])%s(?![\w-])" % re.escape(n), text)) < 2}
        return [c for c in lexer.commands if not unused.intersection(c.functions)]

    def guess(self, text, state):
        """The old rule, for what cannot be parsed: a reader word and a secret file."""
        words = [w.replace("\\", "") for w in re.split(r"[\s\"'`;|&()<>{}]+", text)]
        if any(program(w) in READERS or program(w) in SEARCHERS for w in words):
            self.read((word.split("=", 1)[-1] for word in words), state)

    def mute(self, commands, silent):
        """Whose output goes to a file, or into a program that does not print it?

        silent: this is the code of a `bash -c` whose own output goes nowhere.
        """
        for command in reversed(commands):
            below = command.next
            if "terminal" not in command.outs:
                # A command that writes to a file AND a pipe feeds both in zsh.
                command.muted = below.swallows if below else bool(command.outs) or silent and self.at_top(command)
            command.errors = command.errors or bool(command.joined and below and below.swallows)
            if command.op == "|" and not command.compound:
                i = self.unwrap(command.words)[0]
                name = program(command.words[i]) if i < len(command.words) else ""
                args = arguments(command.words, i)
                passes = name in READERS and name not in ("source", ".") or name in SEARCHERS or name == "tr"
                passes = passes or name == "tee" and not any(map(terminal, args))
                command.swallows = name in MUTE or command.muted and passes or self.quiet(name, args)

    @staticmethod
    def at_top(command):
        """Not inside $( ): what that prints goes into a word."""
        code = command.code
        while code.kind == "paren":
            code = code.parent
        return code.kind == "top"

    @staticmethod
    def quiet(name, args):
        """Prints nothing of what it reads."""
        if name in MUTE:
            return True
        if name in SEARCHERS:
            operands, options = parse(args, SEARCHERS[name], RG_LONGS if name == "rg" else SEARCH_LONGS)
            given = [o for o, _ in options]
            if name in GREPS:
                letters = ("-q", "-c", "-l") if name == "rg" else ("-q", "-c", "-l", "-L")
                return any(o in QUIET or o in letters for o in given)
            if name == "sed" and ("-i" in given or "--in-place" in given):
                return True
            if name == "sed" and given != ["-n"] or name != "sed" and given:
                return False
            return bool(operands) and bool(COUNTS["sed" if name == "sed" else "awk"].fullmatch(plain(operands[0])))
        if name in READERS:
            operands, options = parse(args, READERS[name], READER_LONGS)
            if name in ("sort", "base64") and any(o in ("-o", "--output") for o, _ in options):
                return not any(terminal(v) for o, v in options if o in ("-o", "--output"))
            if name == "sort":
                return ("-C", "") in options or ("--check", "quiet") in options or ("--check", "silent") in options
            if name in ("uniq", "xxd"):
                return len(operands) > 1 and not terminal(operands[1])
            if name == "cmp":
                return any(o in ("-s", "--quiet", "--silent") for o, _ in options)
            if name == "diff":
                return any(o in ("-q", "--brief") for o, _ in options)
        return False

    # assignments and cd

    @staticmethod
    def assignments(command):
        """-> [(name, value words, "=" or "+" or, for one command or a loop, "")]"""
        words, i, found = command.words, 0, []
        if len(words) > 2 and words[0] in ("for", "select") and words[2] == "in":
            mode = command.array if command.array in ("=", "+") else ""
            return [(plain(words[1]), words[3 : 3 + VALUES_MAX], mode)]
        while i < len(words) and words[i] in DECLARE:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
        while i < len(words):
            match = ASSIGNMENT.fullmatch(words[i])
            if not match:
                break
            found.append((match[1], [match[3]], match[2] or "="))
            i += 1
        # `f=x cmd` sets f for cmd only.
        return [(name, value, mode if i == len(words) else "") for name, value, mode in found]

    def uncertain(self, commands, state, top):
        """What an assignment or a cd that may not run, or may run again, can leave behind.

        -> a state that holds every value a variable has anywhere in these commands.
        """
        every = state.copy()
        every.loose = {}
        loose, moved = {name: list(known) for name, known in state.loose.items()}, []
        for command in commands:
            for name, words, mode in self.assignments(command):
                values = [v for word in words for v in self.values(word, every, split=False)]
                if mode == "+" and not command.array:
                    values = [a + b for a in every.get(name)[:8] or [""] for b in values]
                sure = mode and not command.loose and command.code is top and command.op == ";"
                for known in (every.variables,) if sure else (every.variables, loose):
                    if name in known or len(known) < NAMES_MAX:
                        known[name] = unique(known.get(name, []) + values, VALUES_MAX)
            if command.loose and command.code is top:
                moved += self.target(command, every)[1]
        state.loose = loose
        state.maybe = unique(state.maybe + moved, DIRS_MAX)
        return every

    def assign(self, command, state, functions):
        for name, words, mode in self.assignments(command):
            if not mode:
                if command.words[0] in ("for", "select"):
                    state.looped.add(name)
            elif not command.loose and command.op == ";":
                exact = not functions and all(
                    UNKNOWN not in word and all(map(state.certain, REFERENCE.findall(word))) for word in words)
                elements = None
                if command.array:  # `*.txt` is any number of elements, so then none has a place
                    elements = [] if any(map(MARKS.search, words)) else words
                values = [v for word in words for v in self.values(word, state, split=False)]
                state.set(name, values, mode, elements, exact)

    def target(self, command, state):
        """-> (cd, pushd or popd, where it goes); nowhere for any other command."""
        words, i = command.words, 0
        while i < len(words) and (words[i] in IN_SHELL or ASSIGNMENT.fullmatch(words[i])):
            i += 1
        name = words[i] if i < len(words) else ""
        if name not in ("cd", "pushd", "popd"):
            return "", []
        args = [w for w in words[i + 1 :] if not re.fullmatch(r"-[A-Za-z]+|--", w)]
        if args and re.fullmatch(r"[-+]\d+", args[0]):
            return name, unique((d for dirs in state.stack for d in dirs), DIRS_MAX)
        if name == "popd" or name == "pushd" and not args and state.stack:
            return name, state.stack[-1] if state.stack else []
        if name == "pushd" and not args:  # zsh goes home, bash stays
            return name, unique([self.home] + state.lookup(), DIRS_MAX)
        if args and args[0] == "-":
            return name, state.old
        values = [self.tilde(v) for v in self.values(args[0] if args else TILDE, state)[:8]]
        return name, unique((os.path.join(d, plain(v)) for d in state.lookup() for v in values), DIRS_MAX)

    def move(self, command, state):
        """In `cd x && cmd`, cmd runs only in x; after `cd x; `, in x if x is there."""
        name, new = self.target(command, state)
        if not new:
            return
        if name == "popd" or name == "pushd" and new is (state.stack or [None])[-1]:
            state.stack.pop()
        if name == "pushd":
            state.stack = state.stack[-DIRS_MAX:] + [state.dirs]
        sure = command.op == ";" and not command.loose and all(os.path.isdir(path) for path in new)
        state.after = None if sure else unique((state.after or state.dirs) + new, DIRS_MAX)
        state.old, state.dirs = state.dirs, new

    # one command

    def unwrap(self, words):
        """-> (index of the program word past assignments and wrappers, [cd targets], [code], wrappers)"""
        i, moves, code, wrappers = 0, [], [], []
        while i < len(words):
            word = words[i]
            if word in SKIPPED or ASSIGNMENT.fullmatch(word):
                i += 1
                continue
            name = program(word)
            if name not in WRAPPERS:
                break
            wrappers.append(name)
            letters, longs = WRAPPERS[name]
            i += 1
            while i < len(words) and (words[i].startswith("-") or name == "env" and ASSIGNMENT.fullmatch(words[i])):
                if words[i] == "--":
                    i += 1
                    break
                # One word at a time: what follows the options is the program.
                size = 1
                _, options = parse(words[i : i + 1], letters, longs)
                if options and not options[-1][1] and (options[-1][0] in longs and "=" not in words[i]
                                                       or options[-1][0][1:] in letters and len(options[-1][0]) == 2):
                    size, options = 2, [(options[-1][0], "".join(words[i + 1 : i + 2]))]
                for option, value in options:
                    if option in ("-C", "--chdir") and name == "env" or option in ("-D", "--chdir") and name == "sudo":
                        moves.append(value)
                    elif option in ("-S", "--split-string") and name == "env":
                        code.append(plain(value))
                i += size
            if name in ("timeout", "gtimeout", "repeat"):
                i += 1
        return i, moves, code, wrappers

    def command(self, command, state, functions):
        """Record what this command reads; return the shell code it will run."""
        more = [(text, body, False) for text, body in command.texts]
        self.move(command, state)
        self.assign(command, state, functions)
        for words in self.spellings(command.words, state):
            code, clean = self.program(command, words, state)
            more += code
            self.only = self.only and clean and self.alone(command, words, state)
        if command.words and command.words[0] in SETTERS:
            state.exact = {"HOME", "PWD"}
        return more

    def spellings(self, words, state):
        """The command, once for each program that `$cmd` in its place can stand for."""
        i = self.unwrap(words)[0]
        if i == len(words) or not (VAR in words[i] or VAR_QUOTED in words[i]):
            return [words]
        found = []
        for value in self.values(words[i], state, split=False):
            found.append(words[:i] + [value] + words[i + 1 :])
            if words[i][0] == VAR and len(value.split()) > 1:  # bash splits it, zsh does not
                found.append(words[:i] + value.split() + words[i + 1 :])
        return found[:VALUES_MAX] or [words]

    def program(self, command, words, state):
        """-> ([(shell code it runs, False, whether that prints nowhere)], it prints open files at most)"""
        i, moves, code, wrappers = self.unwrap(words)
        dirs = state.lookup()
        for word in moves:
            dirs = [os.path.join(d, plain(self.tilde(v))) for d in dirs for v in self.values(word, state)] or dirs
        names = self.values(words[i], state) if i < len(words) else []
        name = program(names[0]) if names else ""
        args = arguments(words, i)
        family = re.sub(r"[\d.]+\Z", "", name)
        if name == "eval":
            while args and args[0] in ("eval", "--"):
                args = args[1:]
            code += self.spell(args, state)
        elif name in SHELLS:
            code += self.shell_code(args, command.stdin, state)
        if name in SHELLS or name == "eval" or code:
            # With only stdout sent away, `>&2` in the code still reaches the terminal.
            gone = command.muted and command.errors
            if name in SHELLS and command.inputs and not command.muted:
                self.read(command.inputs, state, dirs)
            return [] if gone else [(text, False, command.muted) for text in code], True
        if family in CODE_FLAGS:
            if not (command.muted and command.errors):
                self.interpreter(family, args, command, state, dirs)
                if command.inputs and not command.muted:
                    self.read(command.inputs, state, dirs)
            return [], False
        if command.muted or self.quiet(name, args):
            return [], True
        operands, clean, stdin = [], False, True
        if name in SEARCHERS:
            operands, clean, stdin = self.searcher(name, args, command, state, dirs)
        elif name in READERS:
            operands, options = parse(args, READERS[name], READER_LONGS)
            given = [v for o, v in options if o.startswith("--") and o not in READER_LONGS and v]
            files = [w for w in operands if w != "-"] + given
            clean = self.read(files, state, dirs)[1]
            stdin = name in ("source", ".") or not self.named(operands, state)
            operands = files
        elif name == "dd":
            files = [a[3:] for a in args if a.startswith("if=")]
            if all(terminal(a[3:]) for a in args if a.startswith("of=")):
                self.read([TILDE + f[1:] if f.startswith("~") else f for f in files], state, dirs)
        elif name == "cp":
            files, _ = parse(args, "", ())
            if files and terminal(files[-1]):
                self.read(files[:-1], state, dirs)
        if command.inputs and (stdin or "xargs" in wrappers):
            alone = self.read(command.inputs, state, dirs)[1]
            clean = alone and (clean or not operands)
        elif not operands:
            clean = command.op == "|" or name not in ALONE  # a filter; what is no reader, alone() judges
        return [], clean

    def named(self, operands, state):
        """Does it surely read files, so that nobody reads its stdin?"""
        values = [self.values(word, state) for word in operands]
        stdin = re.compile(r"-?|/dev/(?:stdin|fd/0)")
        return bool(values) and all(v and not any(stdin.fullmatch(plain(x)) for x in v) for v in values)

    def alone(self, command, words, state):
        """For a window: is this command one of the few that add nothing to what the files hold?

        Names what may be there; whatever is not named here makes the output like any other,
        and it is redacted. An error message counts as output: `cat "$TOKEN"` prints TOKEN.
        """
        if command.texts or command.stdin or command.functions or not self.at_top(command):
            return False
        for word in command.words + command.inputs + command.targets:
            names = [name.partition("[")[0] for name in REFERENCE.findall(word)]
            if UNKNOWN in word or not all(state.certain(name) or name in state.looped for name in names):
                return False
        i = next((n for n, word in enumerate(words) if not ASSIGNMENT.fullmatch(word)), len(words))
        if i == len(words):
            return bool(words)
        name, args = program(words[i]), arguments(words, i)
        if name in ("for", "true", ":", "echo", "printf", "test", "[", "[["):
            return True
        if name == "cd":
            return not args or not args[0].startswith("-")
        if name in SHELLS:
            return len(args) == 2 and args[0] == "-c"
        if name not in ALONE:
            return False
        operands, options = parse(args, SEARCHERS.get(name, READERS.get(name, "")), ())
        if any(len(o) != 2 or o[1] not in ALONE[name] and not o[1].isdigit() for o, _ in options):
            return False
        if name == "sed":
            scripts = [v for o, v in options if o == "-e"] or operands[:1]
            return all(SED_PRINT.fullmatch(plain(script)) for script in scripts)
        return True

    def shell_code(self, args, stdin, state):
        """bash reads every option first; then comes the code (-c) or a script file."""
        i, code = 0, False
        while i < len(args) and len(args[i]) > 1 and args[i][0] in "-+":
            arg = args[i]
            i += 1
            if arg == "--":
                break
            if arg.startswith("--"):
                i += arg in ("--rcfile", "--init-file")
            else:
                code = code or arg[0] == "-" and "c" in arg
                i += arg.count("o") + arg.count("O")
        if code:
            return self.spell(args[i : i + 1], state)
        return [text for text, _ in stdin] if i >= len(args) or args[i] == "-" else []

    def interpreter(self, family, args, command, state, dirs):
        letters, others, glued, longs, more_longs = CODE_FLAGS[family]
        code, files, flags, i = [], [], set(), 0
        if family == "deno" and args[:1] == ["eval"]:
            code, args = args[1:], []
        while i < len(args):
            arg = args[i]
            i += 1
            if arg.startswith("--") and len(arg) > 2:
                option, equals, value = arg.partition("=")
                if option in longs:
                    code.append(value if equals else "".join(args[i : i + 1]))
                    i += not equals
                elif option in more_longs and not equals:
                    i += 1
                continue
            if not arg.startswith("-") or arg == "-":
                files.append(arg)
                if not code:
                    break
                continue
            for n, letter in enumerate(arg[1:], 2):
                flags.add(letter)
                if letter in letters:
                    rest = arg[n:]
                    if rest and not set(rest) - set(letters):
                        continue  # node -pe
                    code.append(rest or "".join(args[i : i + 1]))
                    i += not rest
                    break
                if letter in others:
                    i += not arg[n:]
                    break
                if letter in glued:
                    break
            if code and family in ("python", "pypy"):
                break
        if flags & {"n", "p"} and family in ("perl", "ruby") and "i" not in flags and not command.muted:
            self.read(files, state, dirs)  # perl -ne '...' FILE
        if not code and files in ([], ["-"]):
            code = [text for _, text in command.stdin]
        for text in code:
            if command.muted and not TO_STDERR.search(text):
                continue
            for found in LITERAL.finditer(text):
                for value in self.values(found[1] or found[2] or found[3], state, split=False):
                    if value.startswith("~/"):
                        value = TILDE + value[1:]
                    if secret_name(plain(value)) or MARKS.search(value):  # `for f in .env*` left a glob in it
                        self.read([value], state, dirs + [self.home])

    def searcher(self, name, args, command, state, dirs):
        """grep, rg, sed, awk -> (its files, it prints open files at most, it reads stdin)"""
        files, options = parse(args, SEARCHERS[name], RG_LONGS if name == "rg" else SEARCH_LONGS)
        scripts, patterns, globs = [], [], []
        given = False
        walks = name in ("rg", "ag")
        for option, value in options:
            if option in ("-e", "--regexp", "--expression"):
                given = True
                scripts.append(value)
            elif option in ("-f", "--file"):
                given = True
                patterns.append(value)
            elif option in ("--include", "--glob", "--iglob") or option == "-g" and name == "rg":
                globs += [plain(v) for v in self.values(value, state) if not v.startswith("!")]
            elif name in GREPS and (option in RECURSIVE or option in ("-d", "--directories") and value == "recurse"):
                walks = True
        if not given:
            scripts, files = files[:1], files[1:]
        stdin = "awk" in name or "-" in patterns or not self.named(files, state)
        # A search over a bare `*` is a search of the directory: its output is redacted.
        wide = [f for f in files if not f.rsplit("/", 1)[-1].strip(STAR)]
        files = [f for f in files if f != "-"]
        clean = self.read([f for f in files if f not in wide], state, dirs)[1]
        if not (name in GREPS and any(o in ("-F", "--fixed-strings") for o, _ in options) or name == "fgrep"):
            self.read(patterns, state, dirs)  # a pattern that is no regex comes back in the error
        globs = [glob for glob in globs if walks and glob_names_secret(glob)]
        if globs and (files or not (command.op == "|" or command.inputs)):
            roots = [p for f in files or ["."] for v in self.values(f, state) for p in self.paths(v, dirs)[0]]
            for root in unique(roots, DIRS_MAX):
                for glob in globs:
                    if os.path.isdir(root) and not self.late():
                        search_tree(self.files, os.path.normpath(root), glob, dirs[0])
        return files + patterns, clean and not (patterns or globs or wide or "awk" in name), stdin


# --- the three tools ------------------------------------------------------------

WALK_MAX = 20000
WALK_SECONDS = 1.0


def glob_names_secret(glob):
    """`.env*`, `*.pem`, `{*.ts,.env}`: does the glob go looking for secret files?"""
    bases = [part.rsplit("/", 1)[-1] for part in re.split(r"[{},]", glob)] + [glob.rsplit("/", 1)[-1]]
    return any(secret_name(re.sub(r"(?<=.)[*?\[].*", "", base) if base.startswith(".") else base.replace("*", ""))
               for base in bases if base)


def glob_pattern(glob):
    """The glob as ripgrep reads it: without a slash it matches a name at any depth."""
    out, i, depth = [], 0, 0
    while i < len(glob):
        char = glob[i]
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if char == "*":
            out.append(".*" if glob.startswith("**", i) else "[^/]*")
            i += 2 if glob.startswith("**", i) else 1
            continue
        end = glob.find("]", i + 2) if char == "[" else -1
        if end > 0:
            body = glob[i + 1 : end].replace("\\", "\\\\")
            out.append("[%s]" % ("^" + body[1:] if body[0] in "!^" else body))
            i = end + 1
            continue
        if char == "{":
            depth += 1
            out.append("(?:")
        elif char == "}" and depth:
            depth -= 1
            out.append(")")
        elif char == "," and depth:
            out.append("|")
        else:
            out.append("[^/]" if char == "?" else re.escape(char))
        i += 1
    prefix = "" if "/" in glob else "(?:.*/)?"
    try:
        return re.compile(prefix + "".join(out).lstrip("/"), re.S | re.I)
    except re.error:
        return None


def search_tree(files, root, glob, cwd):
    """The secret files under root that the glob selects. Bounded; redact.py has the rest."""
    pattern = glob_pattern(glob)
    todo, seen, stop = deque([root]), 0, time.monotonic() + WALK_SECONDS
    while pattern and todo and seen < WALK_MAX and time.monotonic() < stop:
        try:
            with os.scandir(todo.popleft()) as entries:
                for entry in entries:
                    seen += 1
                    if seen > WALK_MAX:
                        break
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in (".git", "node_modules"):
                            todo.append(entry.path)
                    elif secret_name(entry.path) and any(
                        pattern.fullmatch(os.path.relpath(entry.path, base)) for base in {root, cwd}
                    ):
                        files.add(entry.path)
        except OSError:
            continue


def secret_files(payload):
    """-> (paths, whether the call prints nothing else)"""
    given = payload.get("tool_input")
    tool = payload.get("tool_name")
    cwd = payload.get("cwd")
    cwd = cwd if isinstance(cwd, str) and cwd.startswith("/") else os.getcwd()
    home = os.environ.get("HOME", "/")
    if not isinstance(given, dict):
        return [], False

    def text(key):
        value = given.get(key)
        return value if isinstance(value, str) else ""

    if tool == "Bash" or tool is None and "command" in given:
        reader = Reader(cwd, home)
        reader.shell(text("command"))
        return reader.files.found, reader.only
    files = Files()
    if tool == "Read":
        files.add(os.path.join(cwd, os.path.expanduser(text("file_path"))))
    elif tool == "Grep" and text("output_mode") not in ("files_with_matches", "count"):
        path = os.path.normpath(os.path.join(cwd, os.path.expanduser(text("path"))))
        if os.path.isdir(path):
            glob = text("glob")
            if glob and not glob.startswith("!") and glob_names_secret(glob):
                search_tree(files, path, glob, cwd)
            return files.found, False  # it may find other files too
        files.add(path)
    return files.found, True


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read())
    except (ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        sys.exit(1)
    paths, only = secret_files(payload)
    if "--only" in sys.argv[1:] and not only:
        paths = []
    sys.stdout.buffer.write(b"".join(os.fsencode(p) + b"\0" for p in paths) + b"END\0")


if __name__ == "__main__":
    main()
