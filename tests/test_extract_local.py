"""Local harness: exercises extract_patch.py against good and hostile archives."""
import io, json, os, re, shutil, sys, tarfile, tempfile, time, uuid, zipfile
from pathlib import Path

WORKSPACE_ROOT = Path(tempfile.mkdtemp()).resolve()


class _MCP:
    def tool(self):
        return lambda fn: fn


mcp = _MCP()


def _workspace_path(relative_path, *, allow_root=False):
    candidate = Path(relative_path)
    if candidate.is_absolute() or "\\" in relative_path or ".." in candidate.parts:
        raise ValueError("bad path")
    path = WORKSPACE_ROOT / candidate
    path.resolve(strict=False).relative_to(WORKSPACE_ROOT)
    current = WORKSPACE_ROOT
    for part in candidate.parts:
        current /= part
        if current.is_symlink():
            raise ValueError("symlink")
    return path


exec(compile(open(os.path.join(os.path.dirname(__file__), "extract_patch.py")).read(), "extract_patch", "exec"))

W = WORKSPACE_ROOT
results = []


def check(label, fn, expect_error=None):
    try:
        out = fn()
        ok = expect_error is None
        results.append((ok, label, "ok" if ok else f"UNEXPECTED SUCCESS: {out}"))
    except ValueError as exc:
        ok = expect_error is not None and expect_error in str(exc)
        results.append((ok, label, str(exc)[:90]))


# good archives
with zipfile.ZipFile(W / "good.zip", "w") as z:
    z.writestr("pkg/a.txt", "hello"); z.writestr("pkg/sub/b.py", "print(1)")
with tarfile.open(W / "good.tar.gz", "w:gz") as t:
    data = b"tar hello"; ti = tarfile.TarInfo("pkg/c.txt"); ti.size = len(data)
    t.addfile(ti, io.BytesIO(data))
with tarfile.open(W / "good.tar.xz", "w:xz") as t:
    ti = tarfile.TarInfo("d.txt"); ti.size = 2; t.addfile(ti, io.BytesIO(b"hi"))

# hostile archives
with zipfile.ZipFile(W / "traversal.zip", "w") as z:
    z.writestr("../evil.txt", "x")
with zipfile.ZipFile(W / "abs.zip", "w") as z:
    z.writestr("/tmp/evil_abs.txt", "x")
with zipfile.ZipFile(W / "winpath.zip", "w") as z:
    z.writestr("..\\evil2.txt", "x")
with tarfile.open(W / "symlink.tar", "w") as t:
    ti = tarfile.TarInfo("link"); ti.type = tarfile.SYMTYPE; ti.linkname = "/etc/passwd"
    t.addfile(ti)
with tarfile.open(W / "hardlink.tar", "w") as t:
    ti = tarfile.TarInfo("hl"); ti.type = tarfile.LNKTYPE; ti.linkname = "x"; t.addfile(ti)
with tarfile.open(W / "tartrav.tar", "w") as t:
    ti = tarfile.TarInfo("a/../../evil3.txt"); ti.size = 1; t.addfile(ti, io.BytesIO(b"x"))
with zipfile.ZipFile(W / "bomb.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.writestr("zeros.bin", b"\0" * 60_000_000)
with zipfile.ZipFile(W / "many.zip", "w") as z:
    for i in range(2100):
        z.writestr(f"f{i}.txt", "x")
with zipfile.ZipFile(W / "bigtotal.zip", "w", zipfile.ZIP_STORED) as z:
    for i in range(4):
        z.writestr(f"p{i}.bin", os.urandom(14_000_000))
(W / "notarchive.zip").write_text("just text")
(W / "sym_real").mkdir(); os.symlink(W / "good.zip", W / "linkarchive.zip")

r = extract_archive("good.zip")
results.append((sorted(r["files"]) == ["pkg/a.txt", "pkg/sub/b.py"] and r["file_count"] == 2, "zip extracts", r["extracted_to"]))
good_dest = W / r["extracted_to"]
results.append(((good_dest / "pkg/a.txt").read_text() == "hello", "zip content correct", ""))
r = extract_archive("good.tar.gz", name="my pkg!")
results.append((r["extracted_to"].startswith(".extracted/my-pkg-"), "tar.gz extracts, name sanitized", r["extracted_to"]))
r = extract_archive("good.tar.xz")
results.append((r["file_count"] == 1, "tar.xz extracts", ""))

check("zip ../ traversal rejected", lambda: extract_archive("traversal.zip"), "Unsafe path")
check("zip absolute path rejected", lambda: extract_archive("abs.zip"), "Unsafe path")
check("zip backslash traversal rejected", lambda: extract_archive("winpath.zip"), "Unsafe path")
check("tar symlink rejected", lambda: extract_archive("symlink.tar"), "regular files")
check("tar hardlink rejected", lambda: extract_archive("hardlink.tar"), "regular files")
check("tar a/../../ traversal rejected", lambda: extract_archive("tartrav.tar"), "Unsafe path")
check("zip bomb (ratio/size) rejected", lambda: extract_archive("bomb.zip"), "")
check("too many files rejected", lambda: extract_archive("many.zip"), "more than")
check("total size cap rejected", lambda: extract_archive("bigtotal.zip"), "size limits")
check("not-an-archive rejected", lambda: extract_archive("notarchive.zip"), "Unsupported")
check("symlinked archive path rejected", lambda: extract_archive("linkarchive.zip"), "")

# nothing escaped, nothing left behind from failures
escaped = [p for p in W.rglob("evil*")] + list(Path("/tmp").glob("evil_abs.txt"))
results.append((not escaped, "no escaped files", str(escaped)))
dirs = sorted(p.name for p in (W / ".extracted").iterdir())
results.append((len(dirs) == 3, "failed extractions left no folders", str(dirs)))

# remove_extracted
check("remove outside .extracted rejected", lambda: remove_extracted("sym_real"), "directly inside")
rel = (W / ".extracted").iterdir().__next__().relative_to(W).as_posix()
remove_extracted(rel)
results.append((not (W / rel).exists(), "remove_extracted deletes", rel))

# purge of old folders
old = W / ".extracted" / "old-folder"; old.mkdir()
os.utime(old, (time.time() - 90000, time.time() - 90000))
extract_archive("good.zip")
results.append((not old.exists(), "folders older than 24h purged", ""))

bad = 0
for ok, label, detail in results:
    print(("PASS " if ok else "FAIL ") + label + (f"  [{detail}]" if detail else ""))
    bad += not ok
shutil.rmtree(W, ignore_errors=True)
sys.exit(1 if bad else 0)
