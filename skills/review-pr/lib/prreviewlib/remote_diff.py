import base64
import binascii
import difflib
import json
import re
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from .errors import PrReviewError
from .util import atomic_write, run_aws, run_gh

CONTEXT = 3
HEAD_MAX_FILES = 60
HEAD_MAX_BYTES = 1536 * 1024
BLOB_MAX_BYTES = 4 * 1024 * 1024
BINARY_SNIFF = 8000
NULL_SHA = "0000000"

_GH_TOO_LARGE = re.compile(r"HTTP 406|diff exceeded|too large|maximum number of (?:lines|files)", re.IGNORECASE)
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}
_C_QUOTE = {7: "a", 8: "b", 9: "t", 10: "n", 11: "v", 12: "f", 13: "r", 34: '"', 92: "\\"}


def safe_relpath(path):
    if not isinstance(path, str) or not path or "\0" in path or "\\" in path:
        return None
    if path.startswith("/"):
        return None
    parts = [p for p in PurePosixPath(path).parts if p != "."]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def is_binary(data):
    return data is not None and b"\0" in data[:BINARY_SNIFF]


def _quote_path(path):
    raw = path.encode("utf-8", "replace")
    if not any(b < 32 or b in (34, 92, 127) for b in raw):
        return path
    out = []
    for b in raw:
        if b in _C_QUOTE:
            out.append("\\" + _C_QUOTE[b])
        elif b < 32 or b == 127:
            out.append(f"\\{b:03o}")
        else:
            out.append(chr(b))
    return '"' + "".join(out).encode("latin-1").decode("utf-8", "replace") + '"'


def _prefixed(prefix, path):
    return _quote_path(prefix + path)


def _file_labels(a_label, b_label):
    def tab(label):
        return label + "\t" if " " in label else label
    return f"--- {tab(a_label)}\n+++ {tab(b_label)}\n"


def _unquote_c(s):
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
            out.append(_C_ESCAPES.get(nxt, ord(nxt) if ord(nxt) < 128 else 63))
            i += 2
            continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return out.decode("utf-8", "replace"), ""


def _header_path(value, prefix):
    if not value.startswith('"'):
        value = value.rstrip("\t")
    if value == "/dev/null":
        return None
    path, _ = _unquote_c(value)
    return path[len(prefix):] if path.startswith(prefix) else path


def _git_line_paths(rest):
    if rest.startswith('"'):
        a, tail = _unquote_c(rest)
        tail = tail.lstrip(" ")
        b, _ = _unquote_c(tail) if tail.startswith('"') else (tail, "")
    else:
        n = (len(rest) - 5) // 2
        if len(rest) >= 5 and (len(rest) - 5) % 2 == 0 and rest == f"a/{rest[2:2 + n]} b/{rest[2:2 + n]}":
            return rest[2:2 + n], rest[2:2 + n]
        if ' "' in rest:
            a, _, q = rest.partition(' "')
            b, _ = _unquote_c('"' + q)
        elif " b/" in rest:
            a, _, b = rest.partition(" b/")
            b = "b/" + b
        else:
            return rest, rest
    return (a[2:] if a.startswith("a/") else a), (b[2:] if b.startswith("b/") else b)


def patch_entries(text):
    entries = []
    cur = None
    rem_old = rem_new = 0
    in_hunk = False
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        if in_hunk and (rem_old > 0 or rem_new > 0):
            c = line[:1]
            if c == "+":
                cur["additions"] += 1
                rem_new -= 1
            elif c == "-":
                cur["deletions"] += 1
                rem_old -= 1
            elif c != "\\":
                rem_old -= 1
                rem_new -= 1
            continue
        if line.startswith("diff --git "):
            old, new = _git_line_paths(line[len("diff --git "):])
            cur = {"old": old, "new": new, "status": "modified", "binary": False, "additions": 0, "deletions": 0}
            entries.append(cur)
            in_hunk = False
            continue
        if cur is None:
            continue
        m = _HUNK_RE.match(line)
        if m:
            in_hunk = True
            rem_old = int(m.group(2)) if m.group(2) is not None else 1
            rem_new = int(m.group(4)) if m.group(4) is not None else 1
            continue
        if in_hunk:
            continue
        if line.startswith("new file mode "):
            cur["status"] = "added"
        elif line.startswith("deleted file mode "):
            cur["status"] = "deleted"
        elif line.startswith("rename from "):
            cur["old"] = _header_path(line[len("rename from "):], "")
            cur["status"] = "renamed"
        elif line.startswith("rename to "):
            cur["new"] = _header_path(line[len("rename to "):], "")
            cur["status"] = "renamed"
        elif line.startswith("--- "):
            p = _header_path(line[4:], "a/")
            if p is not None:
                cur["old"] = p
        elif line.startswith("+++ "):
            p = _header_path(line[4:], "b/")
            if p is not None:
                cur["new"] = p
        elif line.startswith("Binary files ") or line == "GIT binary patch":
            cur["binary"] = True
    return entries


def patch_stats(text):
    entries = patch_entries(text)
    return len(entries), sum(e["additions"] for e in entries), sum(e["deletions"] for e in entries)


def _split_lines(text):
    parts = text.split("\n")
    lines = [p + "\n" for p in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    return lines


def _range(start, length):
    if length == 1:
        return f"{start + 1}"
    if length == 0:
        return f"{start},0"
    return f"{start + 1},{length}"


def _body_line(tag, line):
    if line.endswith("\n"):
        return tag + line
    return tag + line + "\n\\ No newline at end of file\n"


def _func_context(lines, before):
    for idx in range(before - 1, -1, -1):
        line = lines[idx]
        if line[:1].isalpha() or line[:1] in ("_", "$"):
            raw = line.rstrip("\n").encode("utf-8")[:80].decode("utf-8", "ignore")
            return " " + raw.rstrip()
    return ""


def unified_hunks(old_text, new_text, context=CONTEXT):
    a = _split_lines(old_text)
    b = _split_lines(new_text)
    out = []
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for group in matcher.get_grouped_opcodes(context):
        first, last = group[0], group[-1]
        old_range = _range(first[1], last[2] - first[1])
        new_range = _range(first[3], last[4] - first[3])
        out.append(f"@@ -{old_range} +{new_range} @@{_func_context(a, first[1])}\n")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out.extend(_body_line(" ", line) for line in a[i1:i2])
                continue
            if tag in ("replace", "delete"):
                out.extend(_body_line("-", line) for line in a[i1:i2])
            if tag in ("replace", "insert"):
                out.extend(_body_line("+", line) for line in b[j1:j2])
    return "".join(out)


def _decode(data):
    return data.decode("utf-8", "replace")


def file_patch(old_path, new_path, old_data, new_data, old_mode=None, new_mode=None,
               old_id=None, new_id=None, too_large=False):
    added = old_path is None
    deleted = new_path is None
    a_path = old_path if old_path is not None else new_path
    b_path = new_path if new_path is not None else old_path
    renamed = not added and not deleted and old_path != new_path
    old_mode = old_mode or "100644"
    new_mode = new_mode or "100644"
    head = [f"diff --git {_prefixed('a/', a_path)} {_prefixed('b/', b_path)}\n"]
    same_content = not too_large and not added and not deleted and (
        (old_id is not None and old_id == new_id) or (old_data is not None and old_data == new_data))
    if added:
        head.append(f"new file mode {new_mode}\n")
    elif deleted:
        head.append(f"deleted file mode {old_mode}\n")
    elif old_mode != new_mode:
        head.append(f"old mode {old_mode}\nnew mode {new_mode}\n")
    if renamed:
        similarity = 100 if same_content else _similarity(old_data, new_data)
        head.append(f"similarity index {similarity}%\n")
        head.append(f"rename from {_quote_path(old_path)}\nrename to {_quote_path(new_path)}\n")
    if same_content:
        return "".join(head)
    short_old = (old_id or NULL_SHA)[:7] if not added else NULL_SHA
    short_new = (new_id or NULL_SHA)[:7] if not deleted else NULL_SHA
    mode_suffix = "" if added or deleted or old_mode != new_mode else f" {new_mode}"
    head.append(f"index {short_old}..{short_new}{mode_suffix}\n")
    if too_large:
        return "".join(head)
    a_label = "/dev/null" if added else _prefixed("a/", a_path)
    b_label = "/dev/null" if deleted else _prefixed("b/", b_path)
    if is_binary(old_data) or is_binary(new_data):
        head.append(f"Binary files {a_label} and {b_label} differ\n")
        return "".join(head)
    body = unified_hunks(_decode(old_data or b""), _decode(new_data or b""))
    if not body:
        return "".join(head)
    head.append(_file_labels(a_label, b_label))
    return "".join(head) + body


def _similarity(old_data, new_data):
    if old_data is None or new_data is None:
        return 50
    if is_binary(old_data) or is_binary(new_data):
        return 50
    ratio = difflib.SequenceMatcher(None, _split_lines(_decode(old_data)), _split_lines(_decode(new_data)),
                                    autojunk=False).ratio()
    return max(1, min(99, int(ratio * 100)))


def pair_differences(differences):
    items = []
    adds = []
    deletes = []
    for diff in differences or []:
        change = diff.get("changeType")
        before = diff.get("beforeBlob") or None
        after = diff.get("afterBlob") or None
        if change == "A" and after:
            adds.append(after)
        elif change == "D" and before:
            deletes.append(before)
        elif before and after:
            items.append((before, after))
        elif after:
            adds.append(after)
        elif before:
            deletes.append(before)
    used = set()
    for before in deletes:
        match = None
        for idx, after in enumerate(adds):
            if idx not in used and after.get("blobId") and after.get("blobId") == before.get("blobId"):
                match = idx
                break
        if match is None:
            items.append((before, None))
        else:
            used.add(match)
            items.append((before, adds[match]))
    items.extend((None, after) for idx, after in enumerate(adds) if idx not in used)
    items.sort(key=lambda item: (item[1] or item[0]).get("path") or "")
    return items


class _HeadWriter:
    def __init__(self, workdir):
        self.root = Path(workdir) / "head"
        self.files = 0
        self.bytes = 0
        self.written = []
        self.skipped = []

    def room_for(self, size):
        return self.files < HEAD_MAX_FILES and self.bytes + size <= HEAD_MAX_BYTES

    def add(self, path, data):
        rel = safe_relpath(path)
        if rel is None or data is None or is_binary(data):
            if rel is None:
                self.skipped.append(path)
            return False
        if not self.room_for(len(data)):
            return False
        atomic_write(self.root / rel, bytes(data))
        self.files += 1
        self.bytes += len(data)
        self.written.append(rel)
        return True


def _blob(pr, blob_id, cache):
    if blob_id in cache:
        return cache[blob_id]
    try:
        reply = run_aws(["codecommit", "get-blob", "--repository-name", pr["repo"], "--blob-id", blob_id],
                        pr.get("region"), pr.get("aws_profile"))
        data = base64.b64decode(reply.get("content") or "", validate=False)
    except PrReviewError as e:
        if e.code != "fetch_failed":
            raise
        data = None
    except (binascii.Error, ValueError, TypeError):
        data = None
    if data is not None and len(data) > BLOB_MAX_BYTES:
        data = None
    cache[blob_id] = data
    return data


def codecommit_diff(pr, workdir):
    before_commit = pr.get("merge_base") or pr.get("base_sha")
    args = ["codecommit", "get-differences", "--repository-name", pr["repo"]]
    if before_commit:
        args += ["--before-commit-specifier", before_commit]
    args += ["--after-commit-specifier", pr["head_sha"]]
    reply = run_aws(args, pr.get("region"), pr.get("aws_profile"))
    cache = {}
    heads = _HeadWriter(workdir)
    sections = []
    too_large = []
    for before, after in pair_differences(reply.get("differences")):
        old_path = before.get("path") if before else None
        new_path = after.get("path") if after else None
        old_id = before.get("blobId") if before else None
        new_id = after.get("blobId") if after else None
        pure = old_id is not None and old_id == new_id
        old_data = new_data = None
        failed = False
        if before and not pure:
            old_data = _blob(pr, old_id, cache)
            failed = failed or old_data is None
        if after and (not pure or heads.room_for(0)):
            new_data = _blob(pr, new_id, cache)
            failed = failed or (new_data is None and not pure)
        if pure and new_data is not None:
            old_data = new_data
        if failed:
            too_large.append(new_path or old_path)
        sections.append(file_patch(
            old_path, new_path, old_data, new_data,
            old_mode=before.get("mode") if before else None, new_mode=after.get("mode") if after else None,
            old_id=old_id, new_id=new_id, too_large=failed,
        ))
        if after and new_data is not None:
            heads.add(new_path, new_data)
    return {"patch": "".join(sections), "too_large": too_large, "head_files": heads.written,
            "unsafe_paths": heads.skipped, "merge_base": pr.get("merge_base")}


def _iter_json_values(text):
    decoder = json.JSONDecoder()
    idx = 0
    text = text.strip()
    while idx < len(text):
        value, end = decoder.raw_decode(text, idx)
        yield value
        idx = end
        while idx < len(text) and text[idx].isspace():
            idx += 1


def _patch_counts(patch):
    adds = dels = 0
    for line in patch.split("\n"):
        if line.startswith("+"):
            adds += 1
        elif line.startswith("-"):
            dels += 1
    return adds, dels


def github_files_patch(items):
    sections = []
    too_large = []
    for item in items:
        status = item.get("status") or "modified"
        new_path = item.get("filename")
        old_path = item.get("previous_filename") or new_path
        if not new_path:
            continue
        added = status == "added"
        deleted = status == "removed"
        a_path = new_path if added else old_path
        b_path = old_path if deleted else new_path
        head = [f"diff --git {_prefixed('a/', a_path)} {_prefixed('b/', b_path)}\n"]
        if added:
            head.append("new file mode 100644\n")
        elif deleted:
            head.append("deleted file mode 100644\n")
        if status == "renamed" and old_path != new_path:
            head.append(f"rename from {_quote_path(old_path)}\nrename to {_quote_path(new_path)}\n")
        patch = item.get("patch")
        changes = int(item.get("additions") or 0) + int(item.get("deletions") or 0)
        a_label = "/dev/null" if added else _prefixed("a/", a_path)
        b_label = "/dev/null" if deleted else _prefixed("b/", b_path)
        if patch is None:
            if changes > 0:
                too_large.append(new_path)
            elif status != "renamed":
                head.append(f"Binary files {a_label} and {b_label} differ\n")
            sections.append("".join(head))
            continue
        if not patch.endswith("\n"):
            patch += "\n"
        adds, dels = _patch_counts(patch)
        if adds < int(item.get("additions") or 0) or dels < int(item.get("deletions") or 0):
            too_large.append(new_path)
            sections.append("".join(head))
            continue
        head.append(_file_labels(a_label, b_label))
        sections.append("".join(head) + patch)
    return "".join(sections), too_large


def _github_merge_base(pr):
    if pr.get("merge_base") or not pr.get("base_sha"):
        return pr.get("merge_base")
    try:
        reply = run_gh(["api", f"repos/{pr['owner']}/{pr['repo']}/compare/{pr['base_sha']}...{pr['head_sha']}"],
                       json=True)
    except PrReviewError:
        return None
    sha = (reply.get("merge_base_commit") or {}).get("sha") if isinstance(reply, dict) else None
    return sha if isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}", sha) else None


def _github_head(pr, path):
    try:
        reply = run_gh(["api", f"repos/{pr['owner']}/{pr['repo']}/contents/{quote(path, safe='/')}?ref={pr['head_sha']}"],
                       json=True)
    except PrReviewError:
        return None
    if not isinstance(reply, dict) or reply.get("encoding") != "base64":
        return None
    try:
        return base64.b64decode(reply.get("content") or "")
    except (binascii.Error, ValueError):
        return None


def github_diff(pr, workdir):
    slug = f"{pr['owner']}/{pr['repo']}"
    too_large = []
    try:
        patch = run_gh(["pr", "diff", str(pr["id"]), "--repo", slug, "--color", "never"])
    except PrReviewError as e:
        if e.code != "fetch_failed" or not _GH_TOO_LARGE.search(e.message):
            raise
        raw = run_gh(["api", "--paginate", f"repos/{slug}/pulls/{pr['id']}/files?per_page=100"])
        items = []
        try:
            for value in _iter_json_values(raw):
                items.extend(value if isinstance(value, list) else [value])
        except ValueError:
            raise PrReviewError("fetch_failed", f"gh api repos/{slug}/pulls/{pr['id']}/files returned invalid JSON") from None
        patch, too_large = github_files_patch([i for i in items if isinstance(i, dict)])
    if patch and not patch.endswith("\n"):
        patch += "\n"
    heads = _HeadWriter(workdir)
    for entry in patch_entries(patch):
        if entry["status"] == "deleted" or entry["binary"] or entry["new"] in too_large:
            continue
        if not heads.room_for(0):
            break
        rel = safe_relpath(entry["new"])
        if rel is None:
            heads.skipped.append(entry["new"])
            continue
        data = _github_head(pr, rel)
        if data is not None:
            heads.add(rel, data)
    return {"patch": patch, "too_large": too_large, "head_files": heads.written, "unsafe_paths": heads.skipped,
            "merge_base": _github_merge_base(pr)}


def build(pr, workdir):
    if pr.get("host") == "github":
        return github_diff(pr, workdir)
    if pr.get("host") == "codecommit":
        return codecommit_diff(pr, workdir)
    raise PrReviewError("unsupported_host", f"unsupported PR host: {pr.get('host')!r}")
