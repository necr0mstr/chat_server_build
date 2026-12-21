"""Code tools: viewing, editing, validation, linting, and outlining Python files."""
from __future__ import annotations

import ast
import bisect
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

import pyflakes.api as pyflakes_api

from .core import DEFAULT_SKIP_DIRS, MAX_FILE_BYTES, WORKSPACE_ROOT, mcp
from .filesystem import _workspace_path

EDIT_BACKUP_DIR = ".edit_backups"
EDIT_BACKUP_KEEP_SECONDS = 7 * 24 * 3600


def _read_code_file(path: str) -> tuple[Path, str, str]:
    target = _workspace_path(path)
    if not target.is_file():
        raise ValueError("The requested path is not a regular file.")
    data = target.read_bytes()
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("File exceeds the 1 MB code-tool limit.")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Code tools only support UTF-8 text files.") from exc
    return target, content, hashlib.sha256(data).hexdigest()


def _load_for_edit(path: str, expected_sha256: str) -> tuple[Path, str, str]:
    target, content, digest = _read_code_file(path)
    if digest.lower() != expected_sha256.lower():
        raise ValueError(
            f"File changed since it was viewed. Current SHA-256 is {digest}; "
            "view it again before editing."
        )
    return target, content, digest


def _atomic_write_bytes(target: Path, encoded: bytes) -> None:
    temp_path: str | None = None
    try:
        file_descriptor, temp_path = tempfile.mkstemp(prefix=".mcp-edit-", dir=target.parent)
        with os.fdopen(file_descriptor, "wb") as file:
            file.write(encoded)
        os.chmod(temp_path, stat.S_IMODE(target.stat().st_mode))
        os.replace(temp_path, target)
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)


@mcp.tool()
def view_code(path: str, start_line: int = 1, end_line: int = 200) -> dict[str, object]:
    """View numbered source lines (up to 1 MB / 1000 lines) and get a SHA-256 edit token."""
    if start_line < 1 or end_line < start_line or end_line - start_line >= 1000:
        raise ValueError("Use a valid one-based line range of at most 1000 lines.")
    target, content, digest = _read_code_file(path)
    lines = content.splitlines()
    selected = lines[start_line - 1 : end_line]
    return {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "sha256": digest,
        "start_line": start_line,
        "end_line": min(end_line, len(lines)),
        "total_lines": len(lines),
        "content": "\n".join(f"{line_number}: {line}" for line_number, line in enumerate(
            selected, start=start_line
        )),
    }


@mcp.tool()
def edit_code(path: str, old_text: str, new_text: str, expected_sha256: str) -> dict[str, str | object]:
    """Replace one exact, unique source snippet; require the SHA-256 from the latest view_code."""
    if not old_text:
        raise ValueError("old_text must not be empty; include a unique snippet to replace.")
    target, content, _current_digest = _load_for_edit(path, expected_sha256)
    occurrences = content.count(old_text)
    if occurrences != 1:
        raise ValueError(
            f"Expected exactly one occurrence of old_text, found {occurrences}; no changes made."
        )

    updated = content.replace(old_text, new_text, 1)
    encoded = updated.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("Updated file exceeds the 1 MB code-tool limit.")

    backup_path = _backup_before_edit(target, content.encode("utf-8"))
    _atomic_write_bytes(target, encoded)

    return {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "bytes_written": len(encoded),
        "backup": backup_path,
    }


@mcp.tool()
def review_code(path: str) -> dict[str, object]:
    """Run simple deterministic source checks; this is not a semantic or security review."""
    target, content, digest = _read_code_file(path)
    findings: list[dict[str, str | int]] = []
    lines = content.splitlines()
    for line_number, line in enumerate(lines, start=1):
        if target.suffix.lower() == ".gd" and line.strip() and line[:1] == " ":
            findings.append({
                "line": line_number,
                "severity": "low",
                "rule": "gdscript-space-indentation",
                "message": "GDScript indentation should use tabs; this line starts with spaces.",
            })
        if line.rstrip() != line:
            findings.append({
                "line": line_number,
                "severity": "low",
                "rule": "trailing-whitespace",
                "message": "Line has trailing whitespace.",
            })
        if len(line) > 120:
            findings.append({
                "line": line_number,
                "severity": "low",
                "rule": "long-line",
                "message": f"Line has {len(line)} characters; suggested maximum is 120.",
            })
        if re.search(r"\b(TODO|FIXME|XXX)\b", line):
            findings.append({
                "line": line_number,
                "severity": "info",
                "rule": "unfinished-marker",
                "message": "Line contains a TODO, FIXME, or XXX marker.",
            })
        if (
            line_number > 1
            and line.strip()
            and line.strip() == lines[line_number - 2].strip()
        ):
            findings.append({
                "line": line_number,
                "severity": "info",
                "rule": "duplicate-adjacent-line",
                "message": "This non-empty line duplicates the previous line.",
            })
    return {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "sha256": digest,
        "lines_reviewed": len(lines),
        "findings": findings,
        "note": "Heuristic checks only; these results do not establish correctness or security.",
    }


@mcp.tool()
def validate_code(path: str) -> dict[str, object]:
    """Validate Python, JSON, TOML, or GDScript without executing the program."""
    target, content, digest = _read_code_file(path)
    suffix = target.suffix.lower()
    try:
        if suffix in (".py", ".pyw"):
            ast.parse(content, filename=target.name)
        elif suffix == ".gd":
            godot = shutil.which(os.environ.get("GODOT_BIN", "godot"))
            if not godot:
                return {
                    "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
                    "sha256": digest,
                    "supported": False,
                    "message": "GDScript validation requires Godot 4 on PATH or GODOT_BIN set.",
                }
            project_file = _workspace_path("project.godot")
            if not project_file.is_file():
                return {
                    "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
                    "sha256": digest,
                    "supported": False,
                    "message": "GDScript validation requires project.godot at the workspace root.",
                }
            resource_path = "res://" + target.relative_to(WORKSPACE_ROOT).as_posix()
            try:
                process = subprocess.run(
                    [
                        godot,
                        "--headless",
                        "--path",
                        str(WORKSPACE_ROOT),
                        "--check-only",
                        "--script",
                        resource_path,
                    ],
                    cwd=WORKSPACE_ROOT,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return {
                    "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
                    "sha256": digest,
                    "supported": True,
                    "valid": None,
                    "message": "Godot script validation timed out after 20 seconds.",
                }
            output = (process.stdout + "\n" + process.stderr).strip()
            if "SCRIPT ERROR: Parse Error:" in output or "Failed to load script" in output:
                errors = [
                    line.strip()
                    for line in output.splitlines()
                    if "SCRIPT ERROR: Parse Error:" in line
                    or "at: GDScript::reload" in line
                    or "Failed to load script" in line
                ]
                line_match = re.search(r"GDScript::reload \(res://[^:]+:(\d+)\)", output)
                result: dict[str, object] = {
                    "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
                    "sha256": digest,
                    "supported": True,
                    "valid": False,
                    "message": "\n".join(errors[:10]) or "Godot reported a GDScript parse error.",
                }
                if line_match:
                    result["line"] = int(line_match.group(1))
                return result
            if process.returncode != 0:
                return {
                    "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
                    "sha256": digest,
                    "supported": True,
                    "valid": None,
                    "message": f"Godot could not complete validation: {output[-2000:]}",
                }
        elif suffix == ".json":
            json.loads(content)
        elif suffix == ".toml":
            try:
                import tomllib
            except ImportError:
                return {
                    "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
                    "sha256": digest,
                    "supported": False,
                    "message": "TOML validation requires Python 3.11 or newer.",
                }
            tomllib.loads(content)
        else:
            return {
                "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
                "sha256": digest,
                "supported": False,
                "message": "Validation is available for Python, JSON, TOML, and GDScript files.",
            }
    except (SyntaxError, json.JSONDecodeError, ValueError) as exc:
        result: dict[str, object] = {
            "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
            "sha256": digest,
            "supported": True,
            "valid": False,
            "message": str(exc),
        }
        if isinstance(exc, SyntaxError):
            result["line"] = exc.lineno
            result["column"] = exc.offset
        elif isinstance(exc, json.JSONDecodeError):
            result["line"] = exc.lineno
            result["column"] = exc.colno
        return result
    return {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "sha256": digest,
        "supported": True,
        "valid": True,
        "message": "Godot accepted the GDScript." if suffix == ".gd" else "Syntax is valid.",
    }


def _backup_before_edit(target: Path, original: bytes) -> str:
    """Keep a copy of the file as it was before a line edit; old copies expire after 7 days."""
    directory = WORKSPACE_ROOT / EDIT_BACKUP_DIR
    directory.mkdir(exist_ok=True)
    cutoff = time.time() - EDIT_BACKUP_KEEP_SECONDS
    for old in directory.iterdir():
        try:
            if old.is_file() and not old.is_symlink() and old.stat().st_mtime < cutoff:
                old.unlink()
        except OSError:
            pass
    relative = target.relative_to(WORKSPACE_ROOT).as_posix().replace("/", "__")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = directory / f"{relative}.{stamp}.bak"
    backup.write_bytes(original)
    return backup.relative_to(WORKSPACE_ROOT).as_posix()


def _numbered(lines: list[str], first_number: int) -> list[str]:
    return [
        f"{number}: {line.rstrip(chr(13) + chr(10))[:100]}"
        for number, line in enumerate(lines, start=first_number)
    ]


def _preview_block(lines: list[str], first_number: int) -> list[str]:
    if len(lines) <= 6:
        return _numbered(lines, first_number)
    last_number = first_number + len(lines) - 3
    return (
        _numbered(lines[:3], first_number)
        + [f"... ({len(lines) - 6} more lines) ..."]
        + _numbered(lines[-3:], last_number)
    )


def _apply_line_edit(
    target: Path,
    content: str,
    start_line: int,
    end_line: int,
    new_text: str,
    expected_first_line: str,
    expected_last_line: str,
    dry_run: bool,
) -> dict[str, object]:
    lines = content.splitlines(keepends=True)
    total = len(lines)
    if start_line < 1 or start_line > total + 1 or end_line < start_line - 1 or end_line > total:
        raise ValueError(
            f"Line range {start_line}-{end_line} is out of bounds; the file has {total} lines. "
            "Use end_line = start_line - 1 to insert without removing anything."
        )
    removed = lines[start_line - 1 : end_line]
    if removed and (expected_first_line or expected_last_line):
        if expected_first_line and removed[0].strip() != expected_first_line.strip():
            actual = removed[0].strip()[:100] if removed else "(no lines in range)"
            raise ValueError(
                f"The first line in the range is {actual!r}, not what you expected; "
                "no changes made. View the file again and recheck the line numbers."
            )
        if expected_last_line and removed[-1].strip() != expected_last_line.strip():
            actual = removed[-1].strip()[:100] if removed else "(no lines in range)"
            raise ValueError(
                f"The last line in the range is {actual!r}, not what you expected; "
                "no changes made. View the file again and recheck the line numbers."
            )
    elif not removed and (expected_first_line or expected_last_line) and start_line <= end_line:
        # A removal range that came out empty is a miscounted range, not a legal insert.
        raise ValueError(
            f"The range {start_line}-{end_line} contains no lines, but lines were expected to "
            "be removed; no changes made. View the file again and recheck the line numbers."
        )

    newline = "\r\n" if "\r\n" in content else "\n"
    insert = ""
    if new_text:
        normalized = new_text.replace("\r\n", "\n").replace("\r", "\n")
        if not normalized.endswith("\n"):
            normalized += "\n"
        insert = normalized.replace("\n", newline)
    inserted_count = len(insert.splitlines()) if insert else 0

    base = list(lines)
    if start_line == total + 1 and base and not base[-1].endswith(("\n", "\r")):
        base[-1] += newline
    updated = "".join(base[: start_line - 1] + ([insert] if insert else []) + base[end_line:])
    encoded = updated.encode("utf-8")
    if len(encoded) > MAX_FILE_BYTES:
        raise ValueError("Updated file would exceed the 1 MB code-tool limit; no changes made.")

    new_lines = updated.splitlines()
    first_context = max(1, start_line - 2)
    last_context = min(len(new_lines), start_line - 1 + inserted_count + 2)
    result: dict[str, object] = {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "removed_lines": len(removed),
        "inserted_lines": inserted_count,
        "range_removed": f"{start_line}-{end_line}" if removed else "none",
        "removed_preview": _preview_block(removed, start_line),
        "total_lines_after": len(new_lines),
        "context_after_edit": _numbered(new_lines[first_context - 1 : last_context], first_context),
    }
    if dry_run:
        result["dry_run"] = True
        result["message"] = "Nothing was changed. Repeat the call without dry_run to apply it."
        return result

    result["backup"] = _backup_before_edit(target, content.encode("utf-8"))
    _atomic_write_bytes(target, encoded)
    result["sha256"] = hashlib.sha256(encoded).hexdigest()
    result["dry_run"] = False
    return result


@mcp.tool()
def edit_lines(
    path: str,
    start_line: int,
    end_line: int,
    new_text: str,
    expected_sha256: str,
    expected_first_line: str = "",
    expected_last_line: str = "",
    dry_run: bool = False,
) -> dict[str, object]:
    """Replace or delete a range of lines by line number, without retyping the old text.

    Use the line numbers and sha256 from the latest view_code. Lines start_line..end_line
    (inclusive) are replaced by new_text. To DELETE, pass new_text="". To INSERT without
    removing anything, pass end_line = start_line - 1 (start_line = total lines + 1 appends).
    For big deletions pass expected_first_line and expected_last_line (the text of those
    lines) so a wrong line number is caught, and use dry_run=true to preview first.
    The old file is kept in .edit_backups/ for 7 days. Returns a preview of what was
    removed and the lines around the edit, and the new sha256.
    """
    target, content, _digest = _load_for_edit(path, expected_sha256)
    return _apply_line_edit(
        target, content, start_line, end_line, new_text,
        expected_first_line, expected_last_line, dry_run,
    )


@mcp.tool()
def delete_between(
    path: str,
    start_text: str,
    end_text: str,
    expected_sha256: str,
    keep_markers: bool = False,
    dry_run: bool = False,
    expected_first_line: str = "",
    expected_last_line: str = "",
) -> dict[str, object]:
    """Delete a whole block of lines by naming where it starts and ends (no line numbers needed).

    start_text must appear exactly once in the file (e.g. 'def old_function('); end_text is
    the first place it appears AFTER start_text (e.g. a unique closing line). By default the
    full lines containing both markers are deleted too; keep_markers=true deletes only the lines
    strictly between them. Use dry_run=true first to see exactly what would go. Use the sha256
    from the latest view_code. The old file is kept in .edit_backups/ for 7 days.
    For a large block, pass expected_first_line and expected_last_line (the text of the first and
    last lines being removed) so a miscounted marker match is caught before anything is deleted.
    """
    if not start_text or not end_text:
        raise ValueError("start_text and end_text must not be empty.")
    target, content, _digest = _load_for_edit(path, expected_sha256)

    occurrences = content.count(start_text)
    if occurrences != 1:
        raise ValueError(
            f"start_text must appear exactly once; found {occurrences}. "
            "Include more of the line so it is unique. No changes made."
        )
    start_offset = content.find(start_text)
    end_offset = content.find(end_text, start_offset + len(start_text))
    if end_offset == -1:
        raise ValueError("end_text was not found after start_text; no changes made.")

    lines = content.splitlines(keepends=True)
    starts: list[int] = []
    position = 0
    for line in lines:
        starts.append(position)
        position += len(line)

    def line_of(offset: int) -> int:
        return bisect.bisect_right(starts, offset)

    start_marker_first = line_of(start_offset)
    start_marker_last = line_of(start_offset + len(start_text) - 1)
    end_marker_first = line_of(end_offset)
    end_marker_last = line_of(end_offset + len(end_text) - 1)
    if keep_markers:
        first_line, last_line = start_marker_last + 1, end_marker_first - 1
        if last_line < first_line:
            raise ValueError("There are no lines between the markers; no changes made.")
    else:
        first_line, last_line = start_marker_first, end_marker_last
    return _apply_line_edit(
        target, content, first_line, last_line, "",
        expected_first_line, expected_last_line, dry_run,
    )


@mcp.tool()
def outline_code(path: str) -> dict[str, object]:
    """List the top-level definitions of a Python file with exact line ranges.

    The file is PARSED, never run, so it works even when its imports (PIL, prompt_toolkit,
    etc.) are not installed here. Each symbol has kind, name, start_line, end_line (decorators
    included) and lines. Classes also list their methods. Use these ranges with copy_lines
    and edit_lines. Comments and blank lines between symbols belong to no symbol: they are
    not in any range, so include them yourself when you move code.
    """
    target, content, digest = _read_code_file(path)
    if target.suffix.lower() not in (".py", ".pyw"):
        raise ValueError("outline_code only supports Python (.py) files.")
    try:
        tree = ast.parse(content, filename=target.name)
    except SyntaxError as exc:
        raise ValueError(f"Cannot parse {target.name}: {exc.msg} (line {exc.lineno})") from exc

    symbols: list[dict[str, object]] = []
    for node in tree.body:
        entry: dict[str, object]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            is_class = isinstance(node, ast.ClassDef)
            entry = {"kind": "class" if is_class else "function", "name": node.name}
            if is_class:
                entry["methods"] = [
                    member.name for member in node.body
                    if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
                ]
            start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            entry = {
                "kind": "import",
                "name": ", ".join(alias.asname or alias.name for alias in node.names),
            }
            start = node.lineno
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = sorted({
                sub.id for target_node in targets for sub in ast.walk(target_node)
                if isinstance(sub, ast.Name)
            })
            entry = {"kind": "assignment", "name": ", ".join(names)}
            start = node.lineno
        else:
            entry = {"kind": "statement", "name": type(node).__name__}
            start = node.lineno
        end = node.end_lineno or start
        entry.update({"start_line": start, "end_line": end, "lines": end - start + 1})
        symbols.append(entry)

    return {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "sha256": digest,
        "total_lines": len(content.splitlines()),
        "symbols": symbols,
        "note": "Parsed, not executed. Top-level symbols only; pass the sha256 to copy_lines or edit_lines.",
    }


@mcp.tool()
def copy_lines(
    source: str,
    start_line: int,
    end_line: int,
    expected_sha256: str,
    destination: str,
) -> dict[str, object]:
    """Append an exact range of lines from one workspace file to the end of another, verbatim.

    Use line numbers and the sha256 from outline_code or view_code for the SOURCE. The
    destination must be an existing folder; the file is created if it does not exist. Line
    endings are kept, and a missing newline is added where needed so the copy never runs two
    lines together. The source is not changed. To move code, copy it, then delete the original
    with edit_lines (delete bottom-up, or re-outline after each deletion, because line
    numbers shift).
    """
    if start_line < 1 or end_line < start_line:
        raise ValueError("Use a valid one-based line range (start_line <= end_line).")
    src, content, digest = _read_code_file(source)
    if digest.lower() != expected_sha256.lower():
        raise ValueError(
            f"Source changed since it was viewed. Current SHA-256 is {digest}; "
            "outline or view it again before copying."
        )
    lines = content.splitlines(keepends=True)
    if end_line > len(lines):
        raise ValueError(f"end_line {end_line} is past the end of the source ({len(lines)} lines).")

    dst = _workspace_path(destination)
    if dst == src:
        raise ValueError("Source and destination must be different files.")
    if not dst.parent.is_dir():
        raise ValueError("Destination folder does not exist; create it first.")
    if dst.exists() and not dst.is_file():
        raise ValueError("Destination is not a regular file.")

    newline = "\r\n" if "\r\n" in content else "\n"
    block = "".join(lines[start_line - 1 : end_line])
    if not block.endswith(("\n", "\r")):
        block += newline

    existing = dst.read_bytes() if dst.exists() else b""
    try:
        existing_text = existing.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("Destination is not UTF-8 text.") from exc
    prefix = newline if existing_text and not existing_text.endswith(("\n", "\r")) else ""
    addition = (prefix + block).encode("utf-8")
    if len(existing) + len(addition) > MAX_FILE_BYTES:
        raise ValueError("Copying would make the destination exceed the 1 MB limit; nothing was copied.")

    with dst.open("ab") as file:
        file.write(addition)
    final = dst.read_bytes()
    return {
        "source": src.relative_to(WORKSPACE_ROOT).as_posix(),
        "destination": dst.relative_to(WORKSPACE_ROOT).as_posix(),
        "lines_copied": end_line - start_line + 1,
        "destination_total_lines": len(final.decode("utf-8").splitlines()),
        "destination_sha256": hashlib.sha256(final).hexdigest(),
    }


LINT_ERROR_RULES = {"UndefinedName", "UndefinedExport", "UndefinedLocal", "SyntaxError", "InternalError"}
LINT_SKIP_DIRS = DEFAULT_SKIP_DIRS
LINT_MAX_FILES = 200
LINT_MAX_FINDINGS_PER_FILE = 50


class _PyflakesCollector:
    """Receives pyflakes messages. Parses only; nothing from the file is executed."""

    def __init__(self) -> None:
        self.findings: list[dict[str, object]] = []

    def _add(self, rule: str, line: int, column: int, message: str) -> None:
        self.findings.append({
            "line": line,
            "column": column,
            "severity": "error" if rule in LINT_ERROR_RULES else "warning",
            "rule": rule,
            "message": message[:300],
        })

    def flake(self, message) -> None:
        text = message.message % message.message_args
        self._add(type(message).__name__, message.lineno, message.col + 1, text)

    def syntaxError(self, filename, msg, lineno, offset, text) -> None:
        self._add("SyntaxError", lineno or 0, offset or 0, str(msg))

    def unexpectedError(self, filename, msg) -> None:
        self._add("InternalError", 0, 0, str(msg))


def _lint_one(relative_path: str) -> list[dict[str, object]]:
    try:
        _, content, _ = _read_code_file(relative_path)
    except ValueError as exc:
        return [{"line": 0, "column": 0, "severity": "error", "rule": "ReadError", "message": str(exc)}]
    collector = _PyflakesCollector()
    pyflakes_api.check(content, relative_path, collector)
    collector.findings.sort(key=lambda item: (int(item["line"]), int(item["column"])))
    return collector.findings


@mcp.tool()
def lint_code(path: str = ".") -> dict[str, object]:
    """Static checks with pyflakes: undefined names, unused imports, redefinitions, syntax errors.

    Give a .py file, or a folder to check every Python file under it (up to 200 files).
    Files are PARSED, never run, so missing third-party packages do not matter here.
    severity "error" means the code will fail at runtime (for example a name that is used but
    no longer imported after code was moved to another file). "warning" means dead or suspicious
    code. These are parser findings: a clean result does not prove the code is correct.
    """
    target = _workspace_path(path, allow_root=True)
    if target.is_file():
        if target.suffix.lower() != ".py":
            raise ValueError("lint_code only checks Python (.py) files.")
        files = [target]
    elif target.is_dir():
        files = []
        for candidate in sorted(target.rglob("*.py")):
            if candidate.is_symlink() or not candidate.is_file():
                continue
            if any(part in LINT_SKIP_DIRS for part in candidate.relative_to(target).parts):
                continue
            files.append(candidate)
        if not files:
            raise ValueError("No Python files found in that folder.")
        if len(files) > LINT_MAX_FILES:
            raise ValueError(f"Folder has more than {LINT_MAX_FILES} Python files; lint a subfolder.")
    else:
        raise ValueError("Path must be a Python file or a folder in the workspace.")

    reports: list[dict[str, object]] = []
    errors = warnings = clean = 0
    for file in files:
        relative = file.relative_to(WORKSPACE_ROOT).as_posix()
        findings = _lint_one(relative)
        for item in findings:
            if item["severity"] == "error":
                errors += 1
            else:
                warnings += 1
        if not findings:
            clean += 1
            continue
        shown = findings[:LINT_MAX_FINDINGS_PER_FILE]
        reports.append({
            "path": relative,
            "findings": shown,
            "more_findings": len(findings) - len(shown),
        })
    return {
        "files_checked": len(files),
        "files_clean": clean,
        "errors": errors,
        "warnings": warnings,
        "reports": reports,
        "note": "Static analysis only. The code was parsed, not run.",
    }


RUFF_DEFAULT_SELECT = "E4,E7,E9,F"          # ruff's own default set: imports, statements, syntax, pyflakes
RUFF_SELECT_PATTERN = re.compile(r"^[A-Z]{1,4}[0-9]{0,3}(,[A-Z]{1,4}[0-9]{0,3}){0,19}$")
RUFF_TIMEOUT_SECONDS = 60
RUFF_MAX_VIOLATIONS = 300
# Codes that mean the code is broken or will fail at runtime. Everything else is a warning.
RUFF_ERROR_CODES = {"F821", "F822", "F823", "F831", "invalid-syntax"}


def _ruff_binary() -> str:
    binary = shutil.which("ruff")
    if not binary:
        raise ValueError("ruff is not installed in this image. Rebuild tools_server with ruff pinned.")
    return binary


@mcp.tool()
def ruff_check(path: str = ".", select: str = RUFF_DEFAULT_SELECT, ignore: str = "") -> dict[str, object]:
    """Run ruff (fast linter) over a Python file or folder. Reports bugs and style problems.

    select: comma-separated rule codes or prefixes to enable (default E4,E7,E9,F: the same
      checks pyflakes makes, plus syntax errors). Examples: "B" for bugbear bug patterns,
      "E501" for long lines, "UP" for modernization. ignore: codes to skip.
    Runs with --isolated, so no project configuration file is read. Nothing is fixed or run.
    Severity "error" is for syntax errors and undefined-name codes (F821 and similar); others are warnings.
    """
    if not RUFF_SELECT_PATTERN.match(select.replace(" ", "")):
        raise ValueError("select must be comma-separated rule codes, e.g. E4,F or B.")
    if ignore and not RUFF_SELECT_PATTERN.match(ignore.replace(" ", "")):
        raise ValueError("ignore must be comma-separated rule codes, e.g. E501.")
    target = _workspace_path(path, allow_root=True)
    if not (target.is_file() or target.is_dir()):
        raise ValueError("Path must be a file or folder in the workspace.")
    if target.is_file() and target.suffix.lower() != ".py":
        raise ValueError("ruff_check only checks Python (.py) files.")

    command = [
        _ruff_binary(), "check", "--isolated", "--no-cache", "--no-fix",
        "--output-format", "json",
        "--extend-exclude", ".extracted,.edit_backups,loop_reports,.venv,node_modules",
        "--select", select.replace(" ", ""),
    ]
    if ignore:
        command += ["--ignore", ignore.replace(" ", "")]
    command.append(target.relative_to(WORKSPACE_ROOT).as_posix() if target != WORKSPACE_ROOT else ".")

    try:
        process = subprocess.run(
            command, cwd=WORKSPACE_ROOT, capture_output=True, text=True,
            timeout=RUFF_TIMEOUT_SECONDS, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"ruff did not finish within {RUFF_TIMEOUT_SECONDS} seconds.") from exc
    if process.returncode not in (0, 1):
        raise ValueError(f"ruff failed: {process.stderr.strip()[:500]}")
    try:
        raw = json.loads(process.stdout or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError("ruff returned output that could not be read.") from exc

    violations: list[dict[str, object]] = []
    for item in raw:
        raw_code = item.get("code")
        code = str(raw_code) if raw_code else ""
        # ruff reports syntax/parse errors with code=null and an E9xx-style message; treat
        # any finding without a code as an error so severity matches the documented behavior.
        is_syntax_error = raw_code is None or code in RUFF_ERROR_CODES or code.startswith("E9")
        filename = Path(str(item.get("filename", "")))
        # ruff outputs paths relative to its cwd (WORKSPACE_ROOT), so make them absolute
        # by joining with WORKSPACE_ROOT before checking symlinks and containment.
        if not filename.is_absolute():
            filename = WORKSPACE_ROOT / filename
        # Resolve WITHOUT following symlinks first, then reject anything that is itself a
        # link. The plain resolve() below would otherwise let a link pointing outside the
        # workspace escape; this ordering closes that gap instead of re-checking a path that
        # is already known to be inside.
        link_target = Path(os.path.realpath(filename, strict=False))
        if filename.is_symlink() or not link_target.is_relative_to(WORKSPACE_ROOT):
            continue
        try:
            relative = filename.resolve().relative_to(WORKSPACE_ROOT).as_posix()
        except ValueError:
            continue
        location = item.get("location") or {}
        violations.append({
            "path": relative,
            "line": int(location.get("row") or 0),
            "column": int(location.get("column") or 0),
            "code": code,
            "severity": "error" if is_syntax_error else "warning",
            "message": str(item.get("message", ""))[:300],
        })
    violations.sort(key=lambda v: (str(v["path"]), int(v["line"]), int(v["column"])))
    errors = sum(1 for v in violations if v["severity"] == "error")
    return {
        "select": select.replace(" ", ""),
        "total": len(violations),
        "errors": errors,
        "warnings": len(violations) - errors,
        "violations": violations[:RUFF_MAX_VIOLATIONS],
        "truncated": len(violations) > RUFF_MAX_VIOLATIONS,
        "note": "Static analysis only. Nothing was fixed or executed.",
    }