import hashlib
import os
import re

MAX_CHANGED_LINES = 3000

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

LANGUAGES = {
    "py": "python", "pyi": "python", "js": "javascript", "mjs": "javascript", "cjs": "javascript",
    "jsx": "javascript", "ts": "typescript", "tsx": "typescript", "mts": "typescript", "cts": "typescript",
    "json": "json", "jsonc": "json", "md": "markdown", "markdown": "markdown", "sh": "bash", "bash": "bash",
    "zsh": "bash", "yml": "yaml", "yaml": "yaml", "toml": "ini", "ini": "ini", "cfg": "ini", "conf": "ini",
    "html": "xml", "htm": "xml", "xml": "xml", "svg": "xml", "vue": "xml", "css": "css", "scss": "scss",
    "less": "less", "go": "go", "rs": "rust", "java": "java", "kt": "kotlin", "kts": "kotlin", "swift": "swift",
    "rb": "ruby", "php": "php", "c": "c", "h": "c", "cc": "cpp", "cpp": "cpp", "cxx": "cpp", "hpp": "cpp",
    "hh": "cpp", "m": "objectivec", "mm": "objectivec", "cs": "csharp", "sql": "sql", "lua": "lua",
    "pl": "perl", "pm": "perl", "r": "r", "dart": "dart", "scala": "scala", "graphql": "graphql",
    "gql": "graphql", "diff": "diff", "patch": "diff", "ps1": "powershell", "dockerfile": "dockerfile",
    "mk": "makefile", "txt": "plaintext",
}
NAMES = {"dockerfile": "dockerfile", "makefile": "makefile", "gnumakefile": "makefile", "rakefile": "ruby",
         "gemfile": "ruby", "cmakelists.txt": "cmake"}

C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


def language(path):
    base = os.path.basename(path or "").lower()
    if base in NAMES:
        return NAMES[base]
    if base.startswith("dockerfile"):
        return "dockerfile"
    _, ext = os.path.splitext(base)
    return LANGUAGES.get(ext[1:], "plaintext") if ext else "plaintext"


def file_id(path):
    return hashlib.sha1(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def unquote_c(s):
    if not s.startswith('"'):
        return s, ""
    out = bytearray()
    i = 1
    while i < len(s):
        ch = s[i]
        if ch == '"':
            return out.decode("utf-8", "replace"), s[i + 1:]
        if ch == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt in "01234567":
                j = i + 1
                while j < len(s) and j < i + 4 and s[j] in "01234567":
                    j += 1
                out.append(int(s[i + 1:j], 8) & 0xFF)
                i = j
                continue
            out.append(C_ESCAPES.get(nxt, ord(nxt) if ord(nxt) < 128 else 63))
            i += 2
            continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return out.decode("utf-8", "replace"), ""


def header_path(value, prefix):
    value = value.rstrip("\t") if not value.startswith('"') else value
    if value == "/dev/null":
        return None
    path, _ = unquote_c(value)
    return path[len(prefix):] if path.startswith(prefix) else path


def git_line_paths(rest):
    if rest.startswith('"'):
        a, tail = unquote_c(rest)
        tail = tail.lstrip(" ")
        b, _ = unquote_c(tail) if tail.startswith('"') else (tail, "")
        return a[2:] if a.startswith("a/") else a, b[2:] if b.startswith("b/") else b
    if len(rest) >= 5 and (len(rest) - 5) % 2 == 0:
        n = (len(rest) - 5) // 2
        p = rest[2:2 + n]
        if rest == f"a/{p} b/{p}":
            return p, p
    if ' "' in rest:
        a, _, q = rest.partition(' "')
        b, _ = unquote_c('"' + q)
    elif " b/" in rest:
        a, _, b = rest.partition(" b/")
        b = "b/" + b
    else:
        return rest, rest
    return (a[2:] if a.startswith("a/") else a), (b[2:] if b.startswith("b/") else b)


def _new_hunk(line, m):
    old_start, new_start = int(m.group(1)), int(m.group(3))
    old_lines = int(m.group(2)) if m.group(2) is not None else 1
    new_lines = int(m.group(4)) if m.group(4) is not None else 1
    return {"header": line, "old_start": old_start, "old_lines": old_lines, "new_start": new_start,
            "new_lines": new_lines, "lines": []}


def parse_patch(text):
    entries = []
    cur = None
    hunk = None
    rem_old = rem_new = 0
    o = n = 0
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if hunk is not None and (rem_old > 0 or rem_new > 0):
            c = line[:1]
            if c == "+":
                hunk["lines"].append({"type": "add", "old": None, "new": n, "text": line[1:]})
                n += 1
                rem_new -= 1
                cur["additions"] += 1
            elif c == "-":
                hunk["lines"].append({"type": "del", "old": o, "new": None, "text": line[1:]})
                o += 1
                rem_old -= 1
                cur["deletions"] += 1
            elif c == "\\":
                hunk["lines"].append({"type": "meta", "old": None, "new": None, "text": line})
            else:
                hunk["lines"].append({"type": "context", "old": o, "new": n, "text": line[1:]})
                o += 1
                n += 1
                rem_old -= 1
                rem_new -= 1
            continue
        if line.startswith("\\") and hunk is not None:
            hunk["lines"].append({"type": "meta", "old": None, "new": None, "text": line})
            continue
        if line.startswith("diff --git "):
            a, b = git_line_paths(line[len("diff --git "):])
            cur = {"old": a, "new": b, "status": "modified", "binary": False, "mode": None, "hunks": [],
                   "additions": 0, "deletions": 0}
            entries.append(cur)
            hunk = None
            continue
        if cur is None:
            continue
        m = HUNK_RE.match(line)
        if m:
            hunk = _new_hunk(line, m)
            cur["hunks"].append(hunk)
            rem_old, rem_new = hunk["old_lines"], hunk["new_lines"]
            o, n = hunk["old_start"], hunk["new_start"]
            continue
        if hunk is not None:
            continue
        if line.startswith("new file mode "):
            cur["status"] = "added"
            cur["mode"] = line.split()[-1]
        elif line.startswith("deleted file mode "):
            cur["status"] = "deleted"
        elif line.startswith("new mode "):
            cur["mode"] = line.split()[-1]
        elif line.startswith("index "):
            parts = line.split()
            if len(parts) >= 3 and cur["mode"] is None:
                cur["mode"] = parts[2]
        elif line.startswith("rename from "):
            cur["old"] = header_path(line[len("rename from "):], "")
            cur["status"] = "renamed"
        elif line.startswith("rename to "):
            cur["new"] = header_path(line[len("rename to "):], "")
            cur["status"] = "renamed"
        elif line.startswith("--- "):
            p = header_path(line[4:], "a/")
            if p is not None:
                cur["old"] = p
        elif line.startswith("+++ "):
            p = header_path(line[4:], "b/")
            if p is not None:
                cur["new"] = p
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            cur["binary"] = True
    return entries


def payload_file(entry):
    status = entry["status"]
    path = entry["old"] if status == "deleted" else entry["new"]
    old_path = None if status == "added" else entry["old"]
    binary = bool(entry["binary"])
    additions, deletions = entry["additions"], entry["deletions"]
    return {
        "id": file_id(path),
        "path": path,
        "old_path": old_path,
        "status": "binary" if binary else status,
        "additions": additions,
        "deletions": deletions,
        "language": language(path),
        "too_large": not binary and additions + deletions > MAX_CHANGED_LINES,
        "omitted": False,
        "hunks": [] if binary else entry["hunks"],
    }


def payload_files(text):
    files = []
    seen = set()
    for entry in parse_patch(text or ""):
        f = payload_file(entry)
        base, k = f["id"], 2
        while f["id"] in seen:
            f["id"] = f"{base}-{k}"
            k += 1
        seen.add(f["id"])
        files.append(f)
    return files
