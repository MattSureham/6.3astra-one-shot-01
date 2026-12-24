import hashlib
import os
import secrets
import stat
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from astra import workspace as ws


@pytest.fixture()
def root(tmp_path):
    workspace = tmp_path / "书稿"
    workspace.mkdir()
    return str(workspace.resolve())


def test_inspection_git_plain_and_detached(root):
    src = Path(root, "src")
    src.mkdir()
    (src / "token.py").write_text("x = 1")
    Path(root, "guide.md").write_text("hello")
    plain = ws.inspect_root(root)
    assert plain == {
        "path": root,
        "name": "书稿",
        "git": False,
        "branch": "",
        "files": ["src/", "guide.md"],
    }
    assert ws.list_files(root, "src") == [
        {"name": "token.py", "path": "src/token.py", "kind": "file", "size": 5}
    ]
    assert ws.list_files(root, plain["files"][0]) == ws.list_files(root, "src")
    with pytest.raises(ValueError):
        ws.list_files(root, "/")
    subprocess.run(["git", "init", "-b", "story/chapter-2", root], check=True)
    git = ws.inspect_root(root)
    assert git["git"] and git["branch"] == "story/chapter-2"
    assert git["files"] == plain["files"]
    oid = secrets.token_hex(20)
    Path(root, ".git", "HEAD").write_text(oid + "\n")
    assert ws.inspect_root(root)["branch"] == oid[:12]


def test_git_pointer_not_followed(root):
    Path(root, ".git").write_text("gitdir: ../outside\n")
    assert ws.inspect_root(root)["git"] and ws.inspect_root(root)["branch"] == ""


@pytest.mark.parametrize("bad", ["", "/", "~", "missing-dir", "file"])
def test_reject_nonproject_root(root, bad):
    Path(root, "file").write_text("data")
    with pytest.raises(ValueError):
        ws.inspect_root(str(Path(root, bad)) if bad in {"missing-dir", "file"} else bad)


def test_nonsymlink_root_required_after_initial_selection(root, tmp_path):
    alias = tmp_path / "chosen"
    alias.symlink_to(root, target_is_directory=True)
    canonical = ws.inspect_root(str(alias))["path"]
    assert canonical == root
    Path(root).rename(tmp_path / "moved")
    Path(root).symlink_to(tmp_path / "moved", target_is_directory=True)
    with pytest.raises(ValueError):
        ws.list_files(canonical)


@pytest.mark.parametrize(
    "path",
    [
        "",
        ".",
        "..",
        "/etc/passwd",
        "a//b",
        "a/../x",
        "a/./x",
        "a/.git/config",
        "a/..",
        r"a\..\b",
        "C:/output",
        "a/\0",
        "a/\n",
        "a/ x",
        "secret.key",
        ".env",
        "src/.ENV.production",
        "src/．env",
        "src/key.PEM",
        "API-Key.json",
        "id_RSA",
        "credentials.json",
        "firebase-adminsdk-abc123.json",
        "services/billing-secret.yaml",
        "service-account.json",
        "data.SQLite-WAL",
        "notes.db-shm",
        "a" * 256,
        "dir/" * 65 + "a",
    ],
)
def test_unsafe_paths_rejected_before_any_mutation(root, path):
    with pytest.raises(ValueError):
        ws.read_file(root, path)
    with pytest.raises(ValueError):
        ws.draft_write(root, path, "new")
    with pytest.raises(ValueError):
        ws.apply_write(root, path, "unsafe", "")
    assert not list(Path(root).iterdir())


def test_secret_links_fifo_filters_and_approval_race(root, tmp_path):
    outside = tmp_path / "private"
    outside.mkdir()
    valuable = outside / "valuables"
    valuable.write_text("off limits")
    (Path(root) / "hardlink").hardlink_to(valuable)
    (Path(root) / "link").symlink_to(valuable)
    (Path(root) / ".env").write_text("off limits")
    (Path(root) / "credentials.json").write_text("off limits")
    os.mkfifo(Path(root) / "pipe")
    draft = ws.draft_write(root, "docs/valuables", "replace")
    (Path(root) / "docs").symlink_to(outside, target_is_directory=True)
    for name in ["link", "hardlink", "pipe", "docs/valuables"]:
        with pytest.raises(ValueError):
            ws.read_file(root, name)
        with pytest.raises(ValueError):
            ws.draft_write(root, name, "new")
        with pytest.raises(ValueError):
            ws.apply_write(root, name, "replace", draft["base_sha256"])
    assert ws.inspect_root(root)["files"] == []
    assert ws.list_files(root) == []
    assert ws.search_files(root, "off limits") == []
    assert valuable.read_text() == "off limits"


def test_review_creation_update_and_preserve_executable(root):
    path = "新篇章/notes.txt"
    file = Path(root, path)
    draft = ws.draft_write(root, path, "first\nline 2")
    assert not list(Path(root).iterdir())
    assert draft["base_sha256"] == ""
    assert "--- /dev/null" in draft["diff"] and "+line 2\n\\ No newline" in draft["diff"]
    result = ws.apply_write(root, path, draft["text"], "")
    assert file.read_bytes() == draft["text"].encode()
    assert result["sha256"] == hashlib.sha256(file.read_bytes()).hexdigest()
    assert ws.read_file(root, path)["sha256"] == result["sha256"]
    file.chmod(0o754)
    update = ws.draft_write(root, path, "first\nline 3\r\n")
    assert "-line 2" in update["diff"] and "+line 3\r\n" in update["diff"]
    assert update["base_sha256"] == result["sha256"]
    ws.apply_write(root, path, update["text"], update["base_sha256"])
    assert file.read_bytes() == b"first\nline 3\r\n"
    assert stat.S_IMODE(file.stat().st_mode) == 0o754
    assert ws.draft_write(root, path, update["text"])["diff"] == ""
    file.chmod(0o444)
    with pytest.raises(ValueError):
        ws.apply_write(root, path, "new", ws.read_file(root, path)["sha256"])
    assert file.read_bytes() == b"first\nline 3\r\n"


def test_stale_draft_and_deletion(root):
    target = Path(root, "draft")
    target.write_text("initial")
    old = ws.draft_write(root, "draft", "new")
    target.write_text("edited externally")
    with pytest.raises(ws.WorkspaceConflict):
        ws.apply_write(root, "draft", old["text"], old["base_sha256"])
    assert target.read_text() == "edited externally"
    target.unlink()
    with pytest.raises(ws.WorkspaceConflict):
        ws.apply_write(root, "draft", old["text"], old["base_sha256"])
    assert not target.exists()
    with pytest.raises(ValueError):
        ws.apply_write(root, "draft", "new", "wrong")
    assert not target.exists()


def test_external_edit_during_sync_and_cleanup(root, monkeypatch):
    file = Path(root, "chapter.txt")
    file.write_text("draft")
    draft = ws.draft_write(root, file.name, "edited")
    original = os.fsync

    def changes_during_sync(fd):
        file.write_text("external edit")
        original(fd)

    monkeypatch.setattr(ws.os, "fsync", changes_during_sync)
    with pytest.raises(ws.WorkspaceConflict):
        ws.apply_write(root, file.name, draft["text"], draft["base_sha256"])
    assert file.read_text() == "external edit"
    assert list(Path(root).iterdir()) == [file]


@pytest.mark.parametrize("exists", [True, False])
def test_concurrent_conflicting_writes_only_one_succeeds(root, exists):
    path = "parallel/output.txt"
    target = Path(root, path)
    if exists:
        target.parent.mkdir()
        target.write_text("base")
    count = 16
    rendezvous = threading.Barrier(count, timeout=10)
    candidates = [secrets.token_hex(12) for _ in range(count)]

    def writer(text):
        draft = ws.draft_write(root, path, text)
        rendezvous.wait()
        try:
            ws.apply_write(root, path, text, draft["base_sha256"])
            return text
        except ws.WorkspaceConflict:
            return None

    with ThreadPoolExecutor(max_workers=count) as pool:
        winners = [item for item in pool.map(writer, candidates) if item is not None]
    assert winners == [target.read_text()]
    assert winners[0] in candidates
    assert list(target.parent.iterdir()) == [target]


def test_utf8_paging_full_digest_and_caps(root):
    text = "一" * (ws.PREVIEW_BYTES // 3) + "终点"
    file = Path(root, "chapter.txt")
    file.write_text(text)
    first = ws.read_file(root, file.name)
    second = ws.read_file(root, file.name, offset=first["next_offset"])
    assert first["truncated"] and not second["truncated"]
    assert first["text"] + second["text"] == text
    assert first["sha256"] == second["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    with pytest.raises(ValueError):
        ws.read_file(root, file.name, offset=-1)
    with file.open("wb") as f:
        f.truncate(ws.MAX_READ_BYTES + 1)
    with pytest.raises(ValueError):
        ws.read_file(root, file.name)
    with pytest.raises(ValueError):
        ws.draft_write(root, "large", "x" * (ws.MAX_WRITE_BYTES + 1))
    with pytest.raises(ValueError):
        ws.apply_write(root, "other", "a\0b", "")
    for data in [b"\x00", b"\xff"]:
        file.write_bytes(data)
        with pytest.raises(ValueError):
            ws.read_file(root, file.name)
        with pytest.raises(ValueError):
            ws.draft_write(root, file.name, "changed")


def test_bounded_literal_search(root):
    notes = Path(root, "notes")
    notes.mkdir()
    (notes / "memory.md").write_text("胡同\nS.*a\ns.*a\n")
    (notes / "image.jpg").write_bytes(b"\xffS.*a")
    Path(root, "main.py").write_text("S.*a")
    assert ws.search_files(root, "s.*a", "notes", 1) == [
        {"path": "notes/memory.md", "line": 2, "text": "S.*a"}
    ]
    assert len(ws.search_files(root, "s.*a")) == 3
    with pytest.raises(ValueError):
        ws.search_files(root, "")


@pytest.mark.parametrize(
    ("prior", "search"), [("one", ""), ("aaa", "aa"), ("left and left", "left"), ("text", "absent")]
)
def test_edit_requires_one_exact_match(tmp_path, prior, search):
    from astra.workspace import draft_edit, read_file

    file = tmp_path / "file.txt"
    file.write_text(prior)
    base = read_file(str(tmp_path), file.name)
    with pytest.raises(ValueError):
        draft_edit(str(tmp_path), file.name, search, "change", base["sha256"])
    assert file.read_text() == prior


def test_checking_an_approval_is_read_only_and_does_not_assume_attribution(root, tmp_path):
    path = "sub/final.txt"
    name = Path(root, path)
    after = secrets.token_hex(8)
    draft = ws.draft_write(root, path, after)
    check = ws.compare_write(root, draft)
    assert check["matches_baseline"] and not check["matches_proposal"] and not check["current_sha256"]
    assert not name.parent.exists()
    name.parent.mkdir()
    name.write_text("independent change")
    external = name.stat()
    check = ws.compare_write(root, draft)
    assert not check["matches_baseline"] and not check["matches_proposal"]
    assert name.stat().st_mtime_ns == external.st_mtime_ns and name.read_text() == "independent change"
    name.write_text(after)
    check = ws.compare_write(root, draft)
    assert check["matches_proposal"] and not check["matches_baseline"]
    assert (
        check["current_sha256"] == check["proposed_sha256"] == hashlib.sha256(after.encode()).hexdigest()
    )
    # The same text might have been installed externally. No approval state is inferred.
    assert "state" not in check and "approved" not in check
    replacement = ws.draft_write(root, path, "next")
    assert ws.compare_write(root, replacement)["matches_baseline"]
    name.unlink()
    assert not ws.compare_write(root, replacement)["matches_baseline"]
    outside = tmp_path / "outside"
    outside.write_text(after)
    name.symlink_to(outside)
    with pytest.raises(ValueError):
        ws.compare_write(root, replacement)
