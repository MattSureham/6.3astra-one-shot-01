"""Descriptor-relative reads and reviewed, optimistic text writes.

Only the project owner chooses root. Persist inspect_root's canonical path.
All other paths are untrusted, relative to that directory.
"""

import difflib
import fcntl
import hashlib
import os
import re
import secrets
import stat
import sys
import time
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

PREVIEW_BYTES = 64 * 1024
MAX_WRITE_BYTES = 1024 * 1024
MAX_READ_BYTES = 8 * MAX_WRITE_BYTES
MAX_ENTRIES = 500
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
_PRIVATE = re.compile(
    r"^\.|^(node_modules|__pycache__|__macosx|auth\.json|session\.json|ssh_config|credential-store)$"
    r"|(^|[._-])(credentials?|secrets?|tokens?|passwords?|api[-_]?key|private[-_]?key|env|"
    r"service[-_]?account|firebase-adminsdk)(?:$|[._-].*\.(?:json|txt|toml|ya?ml|xml|ini|conf)$|"
    r"\.(?:json|txt|toml|ya?ml|xml|ini|conf)$)"
    r"|(^|[._-])(id_(rsa|ed25519|ecdsa|dsa)|authorized_keys|known_hosts|kubeconfig|env)([._-]|$)"
    r"|\.(key|pem|der|pfx|p12|crt|cer|jks|keystore|kdbx|db|sqlite3?|keychain)(-[a-z]+)?$"
)


class WorkspaceConflict(ValueError):
    """An approval no longer describes the file in the workspace."""


def _safe(name: str) -> bool:
    folded = unicodedata.normalize("NFKC", name).casefold()
    return bool(
        folded
        and folded.strip() == folded
        and not _PRIVATE.search(folded)
        and not any(c in "/\\:" or not c.isprintable() for c in folded)
        and len(name.encode()) <= 255
    )


def _parts(path: str, *, directory: bool = False) -> list[str]:
    if directory and path in ("", "."):
        return []
    if not isinstance(path, str) or len(path) > 4096:
        raise ValueError("请提供相对工作区的有效路径")
    # The project overview presents directories with a trailing slash.
    parts = (path.removesuffix("/") if directory else path).split("/")
    if len(parts) > 64 or not all(map(_safe, parts)):
        raise ValueError("禁止访问此路径。请使用工作区内的普通文件，避开隐藏目录和凭据")
    return parts


def check_file_path(path: str) -> None:
    """Validate a promised path without opening any file or creating directories."""
    _parts(path)


@contextmanager
def _walk(start: int, parts: list[str], *, create: bool = False) -> Iterator[int]:
    """Open one component at a time. No user-controlled link is followed."""
    fd = os.dup(start)
    try:
        for part in parts:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, mode=0o700, dir_fd=fd)
            child = os.open(part, _DIR, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _root(root: str) -> Iterator[int]:
    path = Path(root)
    if not path.is_absolute() or path == Path.home() or path == Path("/") or ".." in path.parts:
        raise ValueError("请选择具体项目目录")
    parts = list(path.parts[1:])
    if any(p.casefold() in {".ssh", ".git", ".aws", ".gnupg", ".claude", ".codex"} for p in parts):
        raise ValueError("禁止将凭据、版本库元数据或个人会话目录设为工作区")
    # macOS exposes these temporary directories through system symlinks.
    if sys.platform == "darwin" and parts[0] in ("tmp", "var"):
        parts.insert(0, "private")
    try:
        anchor = os.open("/", _DIR)
        try:
            with _walk(anchor, parts) as fd:
                if Path.home().exists() and os.path.samestat(os.fstat(fd), Path.home().stat()):
                    raise ValueError("请选择具体项目目录")
                yield fd
        finally:
            os.close(anchor)
    except FileNotFoundError as exc:
        raise ValueError("文件或目录不存在") from exc
    except OSError as exc:
        raise ValueError(f"无法操作工作区路径，请检查链接和权限（{exc.strerror}）") from exc


def _regular(meta: os.stat_result) -> bool:
    return stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1


def _entries(fd: int, prefix: list[str]) -> list[dict]:
    found = []
    with os.scandir(fd) as entries:
        for entry in entries:
            if not _safe(entry.name):
                continue
            try:
                meta = entry.stat(follow_symlinks=False)
            except OSError:
                continue  # Deleted during the listing.
            is_dir = stat.S_ISDIR(meta.st_mode)
            if is_dir or _regular(meta):
                found.append(
                    {
                        "name": entry.name,
                        "path": "/".join([*prefix, entry.name]),
                        "kind": "dir" if is_dir else "file",
                        "size": 0 if is_dir else meta.st_size,
                    }
                )
            if len(found) >= MAX_ENTRIES:
                break
    return sorted(found, key=lambda x: (x["kind"], x["name"].casefold()))


def _git_head(fd: int) -> tuple[bool, str]:
    # Do not execute project hooks or follow arbitrary gitdir pointers in worktrees.
    try:
        meta = os.stat(".git", dir_fd=fd, follow_symlinks=False)
        if _regular(meta):
            with os.fdopen(os.open(".git", _READ, dir_fd=fd), "rb") as marker:
                return marker.read(8) == b"gitdir: ", ""
        if stat.S_ISDIR(meta.st_mode):
            with _walk(fd, [".git"]) as git_fd:
                head = os.stat("HEAD", dir_fd=git_fd, follow_symlinks=False)
                if _regular(head):
                    with os.fdopen(os.open("HEAD", _READ, dir_fd=git_fd), "rb") as file:
                        ref = file.read(512).decode("utf-8", "replace").strip()
                    if ref.startswith("ref: refs/heads/") and ref.isprintable():
                        return True, ref.removeprefix("ref: refs/heads/")
                    if re.fullmatch("[a-f0-9]{40,64}", ref):
                        return True, ref[:12]
            return True, ""
    except OSError:
        pass
    return False, ""


def inspect_root(root: str) -> dict:
    if not root or not str(root).strip():
        raise ValueError("请提供项目目录")
    try:
        path = Path(root).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("项目目录不存在或不可访问") from exc
    with _root(str(path)) as fd:
        git, branch = _git_head(fd)
        files = [x["path"] + ("/" if x["kind"] == "dir" else "") for x in _entries(fd, [])[:80]]
    return {"path": str(path), "name": path.name, "git": git, "branch": branch, "files": files}


def list_files(root: str, path: str = "") -> list[dict]:
    parts = _parts(path, directory=True)
    with _root(root) as fd, _walk(fd, parts) as directory:
        return _entries(directory, parts)


@dataclass(frozen=True)
class _File:
    text: str
    digest: str
    mode: int


def _snapshot(fd: int, name: str, limit: int = MAX_WRITE_BYTES) -> _File | None:
    try:
        meta = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not _regular(meta):
        raise ValueError("仅支持普通文件，拒绝链接、设备和特殊文件")
    with os.fdopen(os.open(name, _READ, dir_fd=fd), "rb") as source:
        meta = os.fstat(source.fileno())
        if not _regular(meta):
            raise ValueError("读取期间文件类型已变化")
        if meta.st_size > limit:
            raise ValueError(f"文件超出本次操作上限（{limit} 字节）")
        data = source.read(limit + 1)
        after = os.fstat(source.fileno())
    if len(data) != meta.st_size or after.st_mtime_ns != meta.st_mtime_ns:
        raise WorkspaceConflict("读取时文件已更改，请重试")
    if b"\0" in data:
        raise ValueError("仅支持 UTF-8 文本文件")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("仅支持 UTF-8 文本文件") from exc
    return _File(text, hashlib.sha256(data).hexdigest(), meta.st_mode & 0o777)


def read_file(root: str, path: str, *, offset: int = 0) -> dict:
    """Read a UTF-8 window. Both offsets are character offsets."""
    *parents, name = _parts(path)
    with _root(root) as fd, _walk(fd, parents) as directory:
        current = _snapshot(directory, name, MAX_READ_BYTES)
    if current is None:
        raise ValueError("文件不存在")
    if not 0 <= offset <= len(current.text):
        raise ValueError("文件偏移量越界")
    text = current.text[offset : offset + PREVIEW_BYTES].encode()[:PREVIEW_BYTES].decode(errors="ignore")
    end = offset + len(text)
    return {
        "path": path,
        "text": text,
        "sha256": current.digest,
        "truncated": end < len(current.text),
        "next_offset": end,
    }


def _encoded(text: str) -> bytes:
    if not isinstance(text, str) or "\0" in text:
        raise ValueError("仅支持 UTF-8 文本")
    data = text.encode()
    if len(data) > MAX_WRITE_BYTES:
        raise ValueError("单次写入不可超过 1 MiB")
    return data


def _diff(path: str, before: str | None, text: str) -> str:
    original = "a/" + path if before is not None else "/dev/null"
    old = (before or "").splitlines(keepends=True)
    new = text.splitlines(keepends=True)
    if before == text:
        return ""
    if len(old) + len(new) > 10_000 or (before is None and not text):
        # Bound SequenceMatcher work on repetitive large files.
        lines = [f"--- {original}\n", f"+++ b/{path}\n", f"@@ -1,{len(old)} +1,{len(new)} @@\n"]
        lines.extend("-" + s for s in old)
        lines.extend("+" + s for s in new)
    else:
        lines = difflib.unified_diff(old, new, original, "b/" + path)
    return "".join(s if s.endswith("\n") else s + "\n\\ No newline at end of file\n" for s in lines)


def _current_text(root: str, path: str) -> _File | None:
    *parents, name = _parts(path)
    with _root(root) as fd:
        try:
            with _walk(fd, parents) as directory:
                return _snapshot(directory, name)
        except FileNotFoundError:
            return None


def compare_write(root: str, draft: dict) -> dict:
    """A point-in-time observation. It cannot prove which process wrote the file."""
    current = _current_text(root, draft["path"])
    actual = current.digest if current else ""
    proposed = hashlib.sha256(_encoded(draft["text"])).hexdigest()
    return {
        "path": draft["path"],
        "current_sha256": actual,
        "proposed_sha256": proposed,
        "matches_proposal": actual == proposed,
        "matches_baseline": actual == draft["base_sha256"],
    }


def draft_write(root: str, path: str, text: str) -> dict:
    """Generate an approval payload without creating files or directories."""
    _encoded(text)
    return _draft(path, _current_text(root, path), text)


def draft_edit(root: str, path: str, old: str, new: str, baseline: str) -> dict:
    """Replace a single literal occurrence without normalizing any other bytes."""
    *parents, name = _parts(path)
    if not old:
        raise ValueError("edit 需要一段包含原文的 old 参数")
    with _root(root) as fd, _walk(fd, parents) as directory:
        current = _check_base(directory, name, baseline)
    if current is None:
        raise WorkspaceConflict("原文件已不存在，请重新读取")
    start = current.text.find(old)
    if start < 0:
        raise ValueError("未找到完全一致的原文，请检查空白和换行")
    if current.text.find(old, start + 1) >= 0:
        raise ValueError("原文出现多次，请加入更多上下文以唯一定位")
    end = start + len(old)
    text = current.text[:start] + new + current.text[end:]
    _encoded(text)
    return {**_draft(path, current, text), "edit_start": start, "edit_end": end}


def _draft(path: str, current: _File | None, text: str) -> dict:
    return {
        "path": path,
        "text": text,
        "base_sha256": current.digest if current else "",
        "diff": _diff(path, current.text if current else None, text),
    }


def _check_base(fd: int, name: str, expected: str) -> _File | None:
    try:
        current = _snapshot(fd, name)
    except ValueError as exc:
        raise WorkspaceConflict("目标文件已变化或无法安全读取，请重新生成提案") from exc
    if (current.digest if current else "") != expected:
        raise WorkspaceConflict("文件在起草后已变化，请重新读取并生成提案")
    if current and not current.mode & 0o222:
        raise ValueError("拒绝替换只读文件")
    return current


def _lock(fd: int) -> None:
    # flock is advisory. External editors are covered by rechecking the content.
    deadline = time.monotonic() + 3
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError as exc:
            if time.monotonic() >= deadline:
                raise WorkspaceConflict("文件夹正在被其他写入占用，请重试") from exc
            time.sleep(0.01)


def apply_write(root: str, path: str, text: str, base_sha256: str) -> dict:
    """Install exactly the reviewed text. No checkout, shell or merge is performed."""
    *parents, name = _parts(path)
    data = _encoded(text)
    if not isinstance(base_sha256, str) or not re.fullmatch(r"(?:[a-f0-9]{64})?", base_sha256):
        raise ValueError("无效的原文件指纹")
    with _root(root) as root_fd:
        try:
            with _walk(root_fd, parents, create=not base_sha256) as fd:
                _lock(fd)  # Released when the directory descriptor is closed.
                current = _check_base(fd, name, base_sha256)
                tmp = ".astra-" + secrets.token_hex(16)
                mode = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                file = os.open(tmp, mode, 0o600, dir_fd=fd)
                try:
                    with os.fdopen(file, "wb") as target:
                        target.write(data)
                        target.flush()
                        if current:
                            os.fchmod(target.fileno(), current.mode)
                        os.fsync(target.fileno())
                    if _check_base(fd, name, base_sha256) != current:
                        raise WorkspaceConflict("写入期间文件权限已更改，请重新生成提案")
                    if current:
                        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
                    else:
                        # Unlike replace, link never clobbers a concurrently created file.
                        os.link(tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                finally:
                    with suppress(FileNotFoundError):
                        os.unlink(tmp, dir_fd=fd)
                with suppress(OSError):
                    os.fsync(fd)
        except (FileNotFoundError, FileExistsError) as exc:
            raise WorkspaceConflict("写入目标已变化，请重新生成提案") from exc
    return {"path": path, "sha256": hashlib.sha256(data).hexdigest()}


def search_files(root: str, query: str, path: str = "", limit: int = 40) -> list[dict]:
    """Bounded literal search. Read neither links nor private or generated paths."""
    if not isinstance(query, str) or not query.strip() or len(query) > 256:
        raise ValueError("检索词须为 1 到 256 个字符")
    needle = query.casefold()
    hits = []
    pending = [path]
    files = total = 0
    for _ in range(128):
        if not pending:
            break
        directory = pending.pop(0)
        for entry in list_files(root, directory):
            relative = entry["path"]
            if entry["kind"] == "dir":
                if len(pending) < 128 and relative.count("/") < 16:
                    pending.append(relative)
                continue
            if entry["size"] > 256 * 1024:
                continue
            if files >= 512 or total + entry["size"] > 12 * MAX_WRITE_BYTES:
                return hits
            files += 1
            total += entry["size"]
            *parents, name = _parts(relative)
            try:
                with _root(root) as fd, _walk(fd, parents) as parent:
                    item = _snapshot(parent, name, 256 * 1024)
            except ValueError:
                continue
            if item is None:
                continue
            for number, line in enumerate(item.text.splitlines(), 1):
                pos = line.casefold().find(needle)
                if pos != -1:
                    hits.append(
                        {"path": relative, "line": number, "text": line[max(0, pos - 96) : pos + 300]}
                    )
                    if len(hits) >= min(100, max(1, limit)):
                        return hits
    return hits
