"""Replace secret values in a tool's output before the model sees it.

stdin: the PostToolUse / PostToolUseFailure payload. stdout: the hook's answer, or
nothing at all when there was nothing to redact. Never prints a value, and never
prints payload content in an error.

What it can see is a value with a known SHAPE (a provider's token, a private key, a
password in a URL) or a value next to a NAME that says secret. A bare value with
neither goes through; see references/security-model.md.

Two rules keep it usable on ordinary code and logs:
  - a name in upper case with `=` and no spaces is an environment dump, so any value
    of 6+ characters goes;
  - `password: ...` in code or config goes only when the value looks random, or every
    fixture and type declaration would come back unreadable (and uneditable).

Speed is a correctness property here: past the hook timeout the original output goes
to the model. Every pattern starts at a literal or behind a lookbehind and has bounded
repeats, so hostile input stays linear.
"""
import json
import math
import re
import sys

MARK = "[REDACTED:%s]"
CONTEXT = (
    "opgate redacted secret values in this tool output; a REDACTED mark with its kind stands for each. "
    "Work with the names, and do not try to print the values another way. If the user asked "
    "for the contents of a plaintext secret file, `opgate unlock <file>` lets them approve it. With "
    "that window open, the output is shown only when the command does nothing but read the file."
)
FAILED = (
    "opgate: the output of a FAILED command held what looks like a secret (%s). Claude Code "
    "does not let a hook change the output of a failed command, so the value reached the "
    "model. If it is a real secret, rotate it."
)
FAILED_CONTEXT = (
    "The output of this failed command holds what looks like a secret value. Do not repeat it, "
    "write it to a file or use it. The user was told to rotate it."
)

# --- what a name says ---------------------------------------------------------

SECRET_WORD = (
    r"(?:password|passwd|passphrase|passcode|secret|token|api[_-]?key|access[_-]?key|secret[_-]?key"
    r"|private[_-]?key|encryption[_-]?key|signing[_-]?key|master[_-]?key|service[_-]?role[_-]?key"
    r"|secret[_-]?key[_-]?base|credentials?|[_-]pass|[_-]pwd|[_-]pw|[_-]pat|passw(?:or)?d[_-]?hash)(?:[_-]?\d{1,3})?"
)
SECRET_NAME = re.compile(r"(?:.*" + SECRET_WORD + r"|pass)\Z", re.I | re.S)
# `const PASSWORD=...` is code, where only a value that looks random goes.
DECLARED = re.compile(r"\b(?:const|let|var|val|final|static|[Ss]tring)[ \t]{1,8}\Z")
# A cursor into a list, or the id-and-scope half of a signed URL: not credentials.
NOT_SECRET_NAME = re.compile(
    r"(?:(?:page|next|continuation|sync|pagination|cursor|cancell?(?:ation)?)[_-]?token|x-(?:amz|goog)-credential)\Z", re.I
)
WEAK_KEY = re.compile(r"(?:.*_)?KEY\Z")
# A provider makes these up, so a real value never reads as words. Someone may have
# chosen a password, and even a "secret", by hand.
MACHINE_NAME = re.compile(r"(?:token|key|pat)(?:[_-]?\d{1,3})?\Z", re.I)


def secret_name(name):
    return bool(SECRET_NAME.match(name)) and not NOT_SECRET_NAME.search(name)


# --- what a value says --------------------------------------------------------
#
# Every exemption here is a value that goes to the model, so each one is a closed form
# that a random string does not take. A score for "readable" was tried and dropped: it
# let 10-26% of random base36 and base32 strings through.

WEAK = {
    "password", "passwd", "postgres", "root", "admin", "test", "example", "secret", "changeme", "guest",
    "true", "false", "null", "none", "undefined", "string", "required", "optional", "redacted",
}
NOT_A_VALUE = re.compile(
    r"`|\{\{|<[%?/<=]|op://|\[REDACTED:|-----BEGIN |[*xX.\u2022]+\Z|(?:[*\u2022]{3,}|[xX]{6,})\s"
    r"|\[[A-Z][A-Z _-]*\]|\{[\w. ()-]*\}\Z"
    r"|(?:os\.)?(?:getenv|environ|env)\b[(\[.]|[A-Za-z_]\w*(?:\.\w+)+[(\[]|[A-Za-z_]\w*\[(?:\"[^\"]*\"|'[^']*')\]|(?:process|import\.meta)\.env\b"
)
BUILT = re.compile(r"\$[({]")  # put together by the shell: what is here is code
# $NAME, $1: a real value can start with "$" too, so what is left without them must be words.
VARIABLE = re.compile(r"\$(?:[A-Za-z_]\w*|\d(?!\w)|[@*#?$!-](?!\w))(?:\[[\"']?\w*[\"']?\]|->\w+)*")
FORMAT = re.compile(r"%(?:\[\d+\]|\(\w+\)|\{\w+\})?[-+#0]*\d*(?:\.\d+)?(?:[a-zA-Z]|(?<=\}))")
FORMATTED = re.compile(r"%(?:[({\[]|[a-z](?![0-9A-Fa-f]))")
BLANK = re.compile(r"<([A-Za-z][\w .-]*)[>;,)\]}\"'`]*\Z")  # <your password>
CALL = re.compile(r"([A-Za-z_][\w.]*)\((?:[^()]*\)[;,)\]}]*|[\w.,\"'&*\[\]]*)\Z")  # get_token(ctx,
MADE_UP = re.compile(r"fake|dummy|sentinel|placeholder|example|not-?a-?real", re.I)
PATH = re.compile(r"(?:~|\.{1,2})?/[\w.@-]+(?:/[\w.@-]+)+/?\Z")
FIELD = re.compile(r"[a-z][A-Za-z0-9]{0,15}(?:\.[A-Za-z_][A-Za-z0-9_]{0,40}){1,5}\Z")  # cfg.S3SecretKey
WORD = re.compile(r"(?:[a-z]{1,14}|[A-Z]{1,14}|[A-Z][a-z]{1,14}|[a-z]+(?:[A-Z][a-z]+)+|(?:[A-Z][a-z]+)+)\d{0,2}\Z|\d{1,8}\Z|\Z")
MARKER = re.compile(
    r"(?:secrets?|tokens?|passwords?|passwd|pass|pwd?|keys?|creds?|credentials?|test|mock|stub|sample|local|dev)\d{0,2}\Z", re.I
)
SPLIT = re.compile(r"[-_./: ]")


def words(value):
    """Only words and short numbers, joined by punctuation: acme-prod-123."""
    return all(WORD.match(part) for part in SPLIT.split(value.rstrip(";,")))


def labelled(value):
    """Says what it is: acme-staging-secrets, test-token-01ab. Not test-<32 random>."""
    parts = SPLIT.split(value.rstrip(";,`."))
    return len(parts) > 1 and " " not in value and any(map(MARKER.match, parts)) and all(WORD.match(p) or len(p) <= 6 for p in parts)


def looks_random(value):
    if len(value) < 16 or not re.search(r"[A-Za-z]", value) or re.search(r"\s", value):
        return False
    if not re.search(r"\d", value):
        # One in a few hundred random values has no digit. Its case then changes every
        # other letter, which no identifier does: TokenProvider is two long runs.
        runs = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", value)
        return len(value) >= 24 and bool(re.search(r"[a-z]", value)) and sum(map(len, runs)) < 3 * len(runs)
    return not words(value)


def is_code(value):
    """A variable, a format verb, a call: the value itself is somewhere else."""
    if value[:1] == "$" and VARIABLE.match(value):
        return words(VARIABLE.sub("", value).strip("\"'()[]{}"))
    if FORMATTED.match(value):
        return words(FORMAT.sub("", value).strip("\"'()[]{}"))
    if value[:1] == "<":
        blank = BLANK.match(value)
        return bool(blank) and not looks_random(blank[1])
    call = CALL.match(value)
    return bool(call) and not re.search(r"\d", re.sub(r"[vV]?\d{1,2}(?=[_.]|\Z)", "", call[1]))


def is_placeholder(value):
    if value.lower() in WEAK or NOT_A_VALUE.match(value) or BUILT.search(value) or MADE_UP.search(value):
        return True
    if labelled(value) or is_code(value):
        return True
    return bool(PATH.match(value)) and not any(looks_random(part) for part in value.split("/"))


# --- the redactor -------------------------------------------------------------


class Redactor:
    def __init__(self):
        self.kinds = []
        self.spared = set()

    def mark(self, kind):
        if kind not in self.kinds:
            self.kinds.append(kind)
        return MARK % kind

    def text(self, text):
        for step in (self.private_keys, self.kubernetes, self.env, self.credential_files, self.urls, self.headers,
                     self.assigned, self.tokens):
            text = step(text)
        return text

    # -- private keys

    KEY_BEGIN = re.compile(r"-----BEGIN (?:[A-Z0-9]{1,12} ){0,3}PRIVATE KEY(?: BLOCK)?-----")
    KEY_END = re.compile(r"-----END (?:[A-Z0-9]{1,12} ){0,3}PRIVATE KEY(?: BLOCK)?-----")
    # What stands in front of a line: `12:`, `path:12:` and `path-12-` from grep, a number
    # and a tab from cat -n, a sign from git diff.
    PREFIX = r"(?:(?:[^\r\n:\\]{1,300}[:-])?\d{1,7}[:-]|\d{1,7}\t|[-+](?!----))?"
    NEWLINE = r"(?:\\+[nr]|\r\n|\n|\r)"
    KEY_BODY = re.compile(
        r"(?:" + NEWLINE + r"[ \t]*" + PREFIX + r"[ \t]*(?:(?:[A-Z][A-Za-z-]{2,30}: [^\r\n\\]{0,300}|[A-Za-z0-9+/=]+)[ \t]*"
        r"(?=\\|[\r\n\"',]|\Z))?|[ \t]+[A-Za-z0-9+/=]{32,})*"
    )
    KEY_LINE = re.compile(r"[ \t]*" + PREFIX + r"[ \t]*[A-Za-z0-9+/=]+[ \t]*\Z")
    KEY_START = re.compile(r"(?<=[\"'])[A-Za-z0-9+/=]{16,}\Z")
    KEY_FOOT = re.compile(r"[ \t]*" + PREFIX + r"[ \t]*\Z")
    LINE_MAX = 1000

    def private_keys(self, text):
        if "PRIVATE KEY" not in text:
            return text
        out, pos = [], 0
        for begin in self.KEY_BEGIN.finditer(text):
            if begin.start() < pos:
                continue
            body = self.KEY_BODY.match(text, begin.end())
            if not body.group().strip("\\nr \t\r\n"):
                continue
            out += [text[pos:begin.end()], self.mark("private-key")]
            pos = body.end()
            if not self.KEY_END.match(text, pos) and text[pos - 1] in "\r\n":
                pos -= 1  # END is missing: leave the last line break where it was
        text = "".join(out) + text[pos:]

        # `tail` of a key: an END with its body and no BEGIN. Walk back line by line.
        out, pos = [], 0
        for end in self.KEY_END.finditer(text):
            sep = "\\n" if text.endswith("\\n", pos, end.start()) else "\n"
            foot = end.start()
            if sep == "\n":
                foot = max(text.rfind("\n", pos, end.start()) + 1, pos)
                if not self.KEY_FOOT.match(text, foot, end.start()):
                    continue
            start = foot
            while start - len(sep) >= pos:
                stop = start - len(sep)
                floor = max(pos, stop - self.LINE_MAX)
                cut = text.rfind(sep, floor, stop)
                if cut < 0 and floor != pos:
                    break
                cut = cut + len(sep) if cut >= 0 else pos
                line = text[cut:stop].rstrip("\r")
                if sep == "\\n" and line.endswith("\\r"):
                    line = line[:-2]
                if not self.KEY_LINE.match(line) or (start != foot and len(line.strip()) < 16):
                    first = self.KEY_START.search(line)  # {"key": "MIIE...
                    if first and start != foot:
                        start = cut + first.start()
                    break
                start = cut
            if start < foot:
                out += [text[pos:start], self.mark("private-key"), sep]
                pos = foot
        return "".join(out) + text[pos:]

    # -- Kubernetes Secrets: base64 under any key name, so the names say nothing

    K8S_KIND = re.compile(r"\bkind\\{0,8}[\"']?\s{0,4}:\s{0,4}\\{0,8}[\"']?Secret(?:List)?(?![A-Za-z])")
    K8S_DATA = re.compile(r"(?<![\w./-])(?:data|stringData)\\{0,8}[\"']?[ \t]{0,4}:")
    K8S_LINE = re.compile(r"([ ]*[\"']?[\w./-]{1,253}[\"']?:[ \t]+)(\S[^\r\n]*)")
    K8S_ITEMS = re.compile(r"(?m)^items:[ \t]*\r?\n([ ]{0,16})- ")
    FLOW = re.compile(r"[\"'{},:]")

    def kubernetes(self, text):
        if not self.K8S_KIND.search(text):
            return text
        self.spared = self.other_data(text)
        docs = re.split(r"(?m)^(---[ \t]*\r?\n)", text)
        return "".join(self.k8s_items(d) if self.K8S_KIND.search(d) else d for d in docs)

    @staticmethod
    def other_data(text):
        """In JSON, the values under `data` of objects that say they are not a Secret."""
        try:
            todo = [json.loads(text)]
        except (ValueError, RecursionError):
            return set()
        secret, other = set(), set()
        while todo:
            node = todo.pop()
            if isinstance(node, list):
                todo += node
            elif isinstance(node, dict):
                kind = node.get("kind")
                into = other if isinstance(kind, str) and kind != "Secret" else secret
                for key, value in node.items():
                    if key in ("data", "stringData") and isinstance(value, dict):
                        into.update(v for v in value.values() if isinstance(v, str))
                    else:
                        todo.append(value)
        return other - secret

    def k8s_items(self, text):
        """A YAML List: each item has a kind of its own."""
        items = self.K8S_ITEMS.search(text)
        if not items:
            return self.k8s_doc(text)
        indent = items[1]
        kind = re.compile(r"(?m)^%s(?:- |  )kind:[ \t]*[\"']?(\w+)" % indent)
        out = []
        for part in re.split(r"(?m)^(?=%s- )" % indent, text):
            found = kind.search(part)  # none when the output was cut off: take it for a Secret
            out.append(part if found and found[1] != "Secret" else self.k8s_doc(part))
        return "".join(out)

    def k8s_value(self, value):
        bare = value.strip("\"'")
        return value if bare in self.spared or is_placeholder(bare) else self.mark("kubernetes-secret")

    @staticmethod
    def quote_end(text, at, quote, level):
        """The quote that closes a string opened by `level` backslashes and a quote."""
        while True:
            end = text.find(quote, at)
            if end < 0:
                return len(text)
            run = end
            while run > at and text[run - 1] == "\\":
                run -= 1
            extra = end - run - level
            if extra >= 0 and extra % (2 * level + 2) == 0:
                return end
            at = end + 1

    def k8s_flow(self, text, at):
        """{a: b, "c": "d"} from the brace on -> (redacted, where it ends)"""
        out, done, i, start, depth, value = [], at, at, at, 0, False

        def put(first, last):
            nonlocal done
            new = self.k8s_value(text[first:last])
            if new != text[first:last]:
                out.extend((text[done:first], new))
                done = last

        while True:
            found = self.FLOW.search(text, i)
            here = found.start() if found else len(text)
            char = found[0] if found else ""
            i = here + 1
            if char and char in "\"'":
                level = 0
                while here - level > start and text[here - level - 1] == "\\":
                    level += 1
                end = self.quote_end(text, i, char, level)
                if value:
                    put(i, max(i, end - level) if end < len(text) else end)
                    value = False
                i = start = end + 1
                continue
            if char == ":" and value:
                continue  # part of an unquoted value
            if value and char != "{":
                bare = text[start:here]
                first = start + len(bare) - len(bare.lstrip(" \t\r\n"))
                if bare.strip():
                    put(first, first + len(bare.strip()))
            value, start = char == ":", i
            depth += (char == "{") - (char == "}")
            if not char or char == "}" and depth <= 0:
                return "".join(out) + text[done:here], here

    def k8s_doc(self, text):
        out, pos = [], 0
        for key in self.K8S_DATA.finditer(text):
            if key.start() < pos:
                continue
            at = key.end()
            while at < len(text) and text[at] in " \t\r\n" and at - key.end() < 200:
                at += 1
            if text[at : at + 1] == "{":
                region, close = self.k8s_flow(text, at)
                out += [text[pos:at], region]
                pos = close
                continue
            line_start = text.rfind("\n", 0, key.start()) + 1
            lead = text[line_start : key.start()]
            if lead.strip(" -"):
                continue
            indent = len(lead)
            here = text.find("\n", key.end())
            if here < 0:
                break
            here += 1
            out.append(text[pos:here])
            pos, level = here, None
            while pos < len(text):
                stop = text.find("\n", pos)
                stop = len(text) if stop < 0 else stop + 1
                line = text[pos:stop]
                depth = len(line) - len(line.lstrip(" "))
                comment = line.lstrip().startswith("#") and (level is None or depth <= level)
                if line.strip() and depth <= indent and not comment:
                    break
                level = depth if level is None and line.strip() and not comment else level
                pair = self.K8S_LINE.match(line)
                if pair and depth == level:
                    value = pair[2].rstrip()
                    if value not in ("|", "|-", ">", ">-"):
                        line = pair[1] + self.k8s_value(value) + line[pair.start(2) + len(value) :]
                elif line.strip() and level is not None and depth > level:
                    line = " " * depth + self.mark("kubernetes-secret") + ("\n" if line.endswith("\n") else "")
                out.append(line)
                pos = stop
        return "".join(out) + text[pos:]

    # -- NAME=value

    # In a JSON string, the n of a \\n stands right before the name.
    ENV_NAME = re.compile(r"(?:(?<![A-Za-z0-9_$])|(?<=\\[nrt]))([A-Z][A-Z0-9_]{1,80})=(?!=)")
    ENV_DOUBLE = re.compile(r'"((?:[^"\\]|\\.){0,8192})"(?=[\s,;)\]}]|\Z)', re.S)
    ENV_SINGLE = re.compile(r"'([^']{0,8192})'(?=[\s,;)\]}]|\Z)")
    ENV_ESCAPED = re.compile(r"(\\{1,7}[\"'])([^\"'\\\r\n]{1,8192})\1")
    ENV_BARE = re.compile(r"\S{0,1024}")
    ENV_REST = re.compile(r"\S*")
    # Inside a string ("DB_PASSWORD=..." in a JSON array) the end of the string, or of the
    # line it spells with \\n, is the value's end.
    ENV_IN = {
        '"': re.compile(r'(?:[^"\\\r\n]|\\(?!["nrt]))*(?=\\?"|\\[nrt])|(?:[^\s"\\]|\\(?!["nrt]))*'),
        "'": re.compile(r"[^'\r\n]*(?=')|[^\s']*"),
    }
    ENV_NEXT = re.compile(r"([^\s,;&]{0,1024})[,;&]+[A-Za-z_][\w.-]{0,80}=")  # ******,port=1234
    ENV_SCHEME = re.compile(r"(?:bearer|basic|token) {1,4}(?=\S{8})", re.I)
    ENV_LINE = re.compile(r"[A-Za-z_]\w{0,80}=")

    def dumped(self, text, start, end):
        """The rest of the line, when this is a line of `env` or of an .env file.

        There a value runs to the end of the line, spaces included. On a command line
        (`PASSWORD=x npm test`) it does not, so a neighbour must be NAME=value as well.
        """
        if start and text[start - 1] != "\n":
            return None
        stop = text.find("\n", end)
        stop = len(text) if stop < 0 else stop
        before = text.rfind("\n", max(0, start - 9000), max(0, start - 1)) + 1
        if not (self.ENV_LINE.match(text, stop + 1) or start and self.ENV_LINE.match(text, before)):
            return None
        line = text[end:stop]
        if re.match(r"\S*(?:;| +(?:[;|]|&&))(?:\s|\Z)", line):  # x=1; cmd   x=1 && cmd
            return None
        comment = text.find(" #", end, stop)
        return text[end : comment if comment >= 0 else stop].rstrip()

    def env(self, text):
        out, pos, at = [], 0, 0
        while True:
            name = self.ENV_NAME.search(text, at)
            if not name:
                break
            at = start = name.end()
            strong = secret_name(name[1]) and name[1] != "PASS"  # PASS=TestLogin is a test log
            if not strong and not WEAK_KEY.match(name[1]) and name[1] != "PASS":
                continue
            before = text[name.start() - 1 : name.start()]
            if before in ("n", "r", "t"):
                before = '"'
            strong = strong and not DECLARED.search(text, max(0, name.start() - 20), name.start())
            judged = None  # what says whether this is a placeholder, when that is not the whole value
            scheme = self.ENV_SCHEME.match(text, start)
            if scheme:
                start = scheme.end()
            if NOT_A_VALUE.match(text, start):  # said first, it costs nothing on a long line of these
                continue
            found = self.ENV_ESCAPED.match(text, start)
            if found:
                start, value, end = found.start(2), found[2], found.end(2)
            elif before in self.ENV_IN and before:
                value = self.ENV_IN[before].match(text, start)[0].rstrip("\\")
                end = start + len(value)
            else:
                found = self.ENV_DOUBLE.match(text, start) or self.ENV_SINGLE.match(text, start)
                if found:
                    start, value, end = found.start(1), found[1], found.end(1)
                else:
                    follows = self.ENV_NEXT.match(text, start)
                    if follows and is_placeholder(follows[1]):
                        continue
                    judged = follows and follows[1]
                    value = self.ENV_BARE.match(text, start)[0]
                    end = start + len(value)
                    line = self.dumped(text, name.start(), start)
                    weak = value.lower() in WEAK  # "test" says nothing about a line "test 8f3k..."
                    if line and len(line) > len(value) and (weak or not is_placeholder(value)):
                        judged = line[len(value) :].strip() if weak else judged
                        value, end = line, start + len(line)
                    elif line is None:  # code: `;` and `)` close something else
                        while end > start and text[end - 1] in ";,)":
                            end -= 1
            bare = judged or value.strip("\"'").rstrip(";,")
            if is_placeholder(bare) or not (len(value) >= 6 if strong else looks_random(value)) or (
                MACHINE_NAME.search(name[1]) and words(bare)
            ):
                continue  # from the start of the value: it may itself hold NAME=value
            if len(value) == 1024:
                end = max(end, self.ENV_REST.match(text, start).end())
            out += [text[pos:start], self.mark("env-secret")]
            at = pos = end
        return "".join(out) + text[pos:]

    # -- the files that hold one credential a line, in formats without a NAME=

    NETRC = re.compile(r"(?<![\w\"'.-])password[ \t]{1,8}(\S{1,1024})")
    NETRC_WORDS = {"machine", "login", "account", "default"}
    LINE_NUMBER = re.compile(r"(?:\S*[:-])?\d{1,7}[:-]?\Z|[-+]\Z")
    LINE_START = re.compile(r"[ \t]*" + PREFIX + r"[ \t]*\Z")
    LINE_END = re.compile(r"[ \t]*(?:[\r\n]|\Z|(?:login|account|machine)[ \t])")
    PGPASS = re.compile(
        r"(?m)^(" + PREFIX + r"(?=[^\s:]*[A-Za-z*.])[^\s:]{1,253}:(\*|\d{4,5}):(?!\d+:)[^\s:]{1,128}:([^\s:]{1,128}):)(\S{1,1024})[ \t]*\r?$"
    )
    NPMRC = re.compile(r"(?m)((?:^|:)_(?:authToken|auth|password)[ \t]{0,4}=[ \t]{0,4}[\"']?)([^\s\"']{6,1024})")

    def credential_files(self, text):
        def netrc(m):
            start, value = m.start(), m[1]
            above = text[max(0, start - 300) : start]
            chosen = len(value) >= 6 and not words(value.rstrip(".,;:!?)"))  # not a word of prose
            if not chosen and "machine" not in above:
                return m[0]
            near = [w for w in above.rsplit(None, 14)[-14:] if not self.LINE_NUMBER.match(w)][-7:]
            host = near[near.index("machine") + 1 :][:1] if "machine" in near else []
            if host and re.search(r"[.:\d]|\Alocalhost\Z", host[0]) and ("login" in near or near[-2:-1] == ["machine"]):
                sure = True  # `machine <host> login <user> password <value>`
            else:  # part of an entry, or prose: "the login page password expired"
                line = text.rfind("\n", max(0, start - 400), start) + 1
                entry = near[-1:] == ["default"] or near[-2:-1] and near[-2] in self.NETRC_WORDS
                sure = chosen and (entry or self.LINE_START.match(text, line, start) and self.LINE_END.match(text, m.end()))
            return m[0][: -len(value)] + self.mark("netrc-password") if sure and not is_placeholder(value) else m[0]

        def pgpass(m):
            # With another port than PostgreSQL's this may be `file.go:1234:a:b:c` from grep,
            # or `ci.yml:1234:postgres:17@sha256:<digest>`.
            usual = m[2] == "*" or "543" in m[2] or m[2] == "6432"
            if len(m[4]) < 4 or not (usual or looks_random(m[4]) and re.fullmatch(r"[\w-]+", m[3])) or is_placeholder(m[4]):
                return m[0]
            return m[1] + self.mark("pgpass-password") + m[0][len(m[1] + m[4]) :]

        text = self.NETRC.sub(netrc, text)
        text = self.PGPASS.sub(pgpass, text)
        return self.NPMRC.sub(lambda m: m[0] if is_placeholder(m[2]) else m[1] + self.mark("npm-token"), text)

    # -- URLs and headers

    # Up to the last @ before the host: a password can hold one.
    URL_PASSWORD = re.compile(r"://([^\s/:@\"'<>\\]{0,256}):([^\s/@\"'<>]{1,512}(?:@[^\s/@\"'<>?#,]{1,256}(?=@)){0,8})@")
    QUERY = re.compile(r"([?&]([A-Za-z0-9_.-]{1,60})=)([^&\s\"'<>\\#]{16,})")
    QUERY_NAMES = {"key", "sig", "signature", "auth", "x-amz-signature", "x-goog-signature"}
    HEADER = re.compile(
        r"(authorization\\*[\"']?[ \t]{0,4}[:=][ \t]{0,4}\\*[\"']?(?:([a-z][\w-]{0,30})[ \t]{1,4})?)([^\s\"'\]\\,;]{16,})", re.I
    )

    def urls(self, text):
        def password(m):
            if len(m[2]) < 6 or m[2] == m[1] or is_placeholder(m[2]):
                return m[0]
            return "://%s:%s@" % (m[1], self.mark("url-password"))

        def query(m):
            if is_placeholder(m[3]) or not (secret_name(m[2]) or m[2].lower() in self.QUERY_NAMES):
                return m[0]
            if m[2].lower() == "key" and not looks_random(m[3]):
                return m[0]
            return m[1] + self.mark("url-secret")

        return self.QUERY.sub(query, self.URL_PASSWORD.sub(password, text))

    def headers(self, text):
        def one(m):
            # Any scheme, or none; but after a word that is no known scheme this may be prose.
            known = (m[2] or "").lower() in ("bearer", "basic", "token")
            if is_placeholder(m[3]) or not (known or looks_random(m[3])):
                return m[0]
            return m[1] + self.mark("authorization")

        return self.HEADER.sub(one, text)

    # -- name: value in code and config

    ASSIGNED = re.compile(
        r"(?<![A-Za-z0-9_-])([A-Za-z][A-Za-z0-9_-]{2,60})(\\*[\"']?[ \t]{0,4}(?::=|=>|[:=])[ \t]{0,4})"
        r"(?:(\\*[\"'`](?:(?:[Bb]earer|[Bb]asic|[Tt]oken) {1,4})?)((?:[^\s\"'`\\]|\\/){16,})(?=\\*[\"'`])"
        r"|((?:[Bb]earer|[Bb]asic|[Tt]oken) {1,4})?([^\s\"'`,;(){}<>\[\]$\\]{16,}))"
    )

    def assigned(self, text):
        def one(m):
            value = (m[4] or m[6]).replace("\\/", "/")  # as PHP writes a slash in JSON
            # `PASS: TestLogin500...` is a test log.
            if not secret_name(m[1]) or m[1].lower() == "pass" or is_placeholder(value) or not looks_random(value):
                return m[0]
            if m[6] and FIELD.match(value):
                return m[0]
            return m[1] + m[2] + (m[3] or m[5] or "") + self.mark("assigned-secret")

        return self.ASSIGNED.sub(one, text)

    # -- tokens a provider gave a shape. (kind, pattern); group 1, if any, stays.

    TOKENS = [
        ("1password-token", re.compile(r"(?<![A-Za-z0-9_-])ops_eyJ[A-Za-z0-9_-]{40,}")),
        ("jwt", re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?")),
        ("aws-access-key", re.compile(r"(?<![A-Za-z0-9])A(?:KIA|SIA)[0-9A-Z]{16}(?![A-Za-z0-9])")),
        ("github-token", re.compile(r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{30,}")),
        ("github-token", re.compile(r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}")),
        ("gitlab-token", re.compile(r"(?<![A-Za-z0-9])glpat-[A-Za-z0-9_-]{15,}")),
        ("npm-token", re.compile(r"(?<![A-Za-z0-9])npm_[A-Za-z0-9]{30,}")),
        ("slack-token", re.compile(r"(?<![A-Za-z0-9])xox[abeprs]-[A-Za-z0-9-]{10,}")),
        ("slack-webhook", re.compile(r"(hooks\.slack\.com/(?:services|workflows|triggers)/)[A-Za-z0-9/_-]{20,}")),
        ("discord-webhook", re.compile(r"(discord(?:app)?\.com/api/webhooks/\d{5,25}/)[A-Za-z0-9_-]{20,}")),
        ("stripe-key", re.compile(r"(?<![A-Za-z0-9])[rs]k_(?:live|test)_[A-Za-z0-9]{16,}")),
        ("google-api-key", re.compile(r"(?<![A-Za-z0-9])AIza[A-Za-z0-9_-]{35}")),
        ("api-key", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}")),
    ]

    def tokens(self, text):
        for kind, pattern in self.TOKENS:
            def one(m, kind=kind):
                if kind == "aws-access-key" and m[0].endswith("EXAMPLE"):
                    return m[0]
                if kind == "api-key" and words(m[0][3:]):  # a CSS class
                    return m[0]
                return (m[1] if pattern.groups else "") + self.mark(kind)

            text = pattern.sub(one, text)
        return text


# --- the hook -----------------------------------------------------------------


def redact_response(redactor, response):
    """A copy of tool_response with only its text strings changed."""
    if isinstance(response, str):
        return redactor.text(response)
    if not isinstance(response, dict):
        return response
    new = dict(response)
    for key in ("stdout", "stderr", "content"):
        if isinstance(new.get(key), str):
            new[key] = redactor.text(new[key])
    inner = new.get("file")
    if isinstance(inner, dict) and isinstance(inner.get("content"), str):
        new["file"] = dict(inner, content=redactor.text(inner["content"]))
    return new


def answer(payload):
    redactor = Redactor()
    if payload.get("hook_event_name") == "PostToolUseFailure":
        error = payload.get("error")
        if not isinstance(error, str) or redactor.text(error) == error:
            return None
        return {
            "systemMessage": FAILED % ", ".join(redactor.kinds),
            "hookSpecificOutput": {"hookEventName": "PostToolUseFailure", "additionalContext": FAILED_CONTEXT},
        }
    response = payload.get("tool_response")
    new = redact_response(redactor, response)
    if new == response:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "updatedToolOutput": new,
            "additionalContext": CONTEXT,
        }
    }


def finite(node):
    """1e400 parses as infinity, which JSON cannot say."""
    if isinstance(node, dict):
        return {key: finite(value) for key, value in node.items()}
    if isinstance(node, list):
        return [finite(value) for value in node]
    return None if isinstance(node, float) and not math.isfinite(node) else node


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read())
        if not isinstance(payload, dict):
            raise TypeError
        result = answer(payload)
        text = json.dumps(finite(result), allow_nan=False) if result else ""
    except Exception as error:  # the type only: a message can quote the text it failed on
        text = json.dumps({"systemMessage": "opgate: the output redactor failed (%s); this output was NOT checked for secrets."
                           % type(error).__name__})
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
