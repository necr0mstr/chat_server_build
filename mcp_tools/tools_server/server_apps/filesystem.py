"""File system operations: paths, listing, reading, writing, moving, deleting."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from .core import MAX_FILE_BYTES, MAX_LIST_ENTRIES, WORKSPACE_ROOT, mcp


def _workspace_path(relative_path: str, *, allow_root: bool = False) -> Path:
    """Resolve a workspace-relative path and reject traversal and symlinks."""
    candidate = Path(relative_path)
    if candidate.is_absolute() or "\\" in relative_path or ".." in candidate.parts:
        raise ValueError("Path must be relative to the workspace and must not traverse upward.")

    path = WORKSPACE_ROOT / candidate
    try:
        path.resolve(strict=False).relative_to(WORKSPACE_ROOT)
    except ValueError as exc:
        raise ValueError("Path must remain inside the workspace.") from exc

    current = WORKSPACE_ROOT
    for part in candidate.parts:
        if part == ".":
            continue
        current /= part
        if current.is_symlink():
            raise ValueError("Symbolic links are not supported in the workspace.")
    if path == WORKSPACE_ROOT and not allow_root:
        raise ValueError("The workspace root itself is not a valid target.")
    return path


def _file_metadata(path: Path) -> dict[str, str | int]:
    stat = path.stat(follow_symlinks=False)
    return {
        "path": path.relative_to(WORKSPACE_ROOT).as_posix(),
        "type": "directory" if path.is_dir() else "file",
        "size_bytes": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime).astimezone().isoformat(),
    }


@mcp.tool()
def list_files(path: str = ".", recursive: bool = False) -> list[dict[str, str | int]]:
    """List workspace entries with metadata; results are capped at 500 entries."""
    start = _workspace_path(path, allow_root=True)
    if not start.is_dir():
        raise ValueError("The requested path is not a directory.")

    results: list[dict[str, str | int]] = []
    pending = [start]
    while pending and len(results) < MAX_LIST_ENTRIES:
        directory = pending.pop()
        for entry in sorted(directory.iterdir(), key=lambda item: item.name.lower()):
            if entry.is_symlink():
                continue
            results.append(_file_metadata(entry))
            if recursive and entry.is_dir():
                pending.append(entry)
            if len(results) >= MAX_LIST_ENTRIES:
                break
    return results


@mcp.tool()
def read_file(path: str) -> str:
    """Read a UTF-8 text file in the workspace, up to 1 MB."""
    target = _workspace_path(path)
    if not target.is_file():
        raise ValueError("The requested path is not a regular file.")
    with target.open("rb") as file:
        data = file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("File exceeds the 1 MB read limit.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("File is not valid UTF-8 text.") from exc


@mcp.tool()
def write_file(path: str, content: str, overwrite: bool = False) -> dict[str, str | int]:
    """Write UTF-8 text in the workspace; existing files require overwrite=true."""
    target = _workspace_path(path)
    data = content.encode("utf-8")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Content exceeds the 1 MB write limit.")
    if not target.parent.is_dir():
        raise ValueError("Parent directory does not exist; create it first.")
    if target.exists() and not overwrite:
        raise ValueError("File already exists; pass overwrite=true to replace it.")
    if target.exists() and not target.is_file():
        raise ValueError("The target is not a regular file.")

    with target.open("wb" if overwrite else "xb") as file:
        file.write(data)
    return {"path": target.relative_to(WORKSPACE_ROOT).as_posix(), "bytes_written": len(data)}


@mcp.tool()
def append_file(path: str, content: str) -> dict[str, str | int]:
    """Append UTF-8 text to the end of a workspace file, creating it if it does not exist.

    The whole file may not exceed 1 MB. Use this to write a large file in chunks (first chunk
    with write_file, the rest with append_file) or to add to a log or notes file. Appended text
    is added exactly as given: include a leading or trailing newline yourself if you need one.
    """
    target = _workspace_path(path)
    data = content.encode("utf-8")
    if not target.parent.is_dir():
        raise ValueError("Parent directory does not exist; create it first.")
    if target.exists() and not target.is_file():
        raise ValueError("The target is not a regular file.")
    existing = target.stat().st_size if target.exists() else 0
    if existing + len(data) > MAX_FILE_BYTES:
        raise ValueError("Appending would make the file exceed the 1 MB limit.")

    with target.open("ab") as file:
        file.write(data)
    return {
        "path": target.relative_to(WORKSPACE_ROOT).as_posix(),
        "bytes_appended": len(data),
        "total_bytes": existing + len(data),
    }


@mcp.tool()
def create_directory(path: str, parents: bool = False) -> dict[str, str]:
    """Create a workspace directory; parent creation is opt-in."""
    target = _workspace_path(path)
    target.mkdir(parents=parents, exist_ok=False)
    return {"path": target.relative_to(WORKSPACE_ROOT).as_posix(), "created": "true"}


@mcp.tool()
def search_files(query: str, path: str = ".", case_sensitive: bool = False) -> list[str]:
    """Find files whose names contain query, recursively, with a 500-result cap."""
    if not query:
        raise ValueError("Search query must not be empty.")
    start = _workspace_path(path, allow_root=True)
    if not start.is_dir():
        raise ValueError("The requested path is not a directory.")

    needle = query if case_sensitive else query.casefold()
    matches: list[str] = []
    pending = [start]
    while pending and len(matches) < MAX_LIST_ENTRIES:
        directory = pending.pop()
        for entry in directory.iterdir():
            if entry.is_symlink():
                continue
            name = entry.name if case_sensitive else entry.name.casefold()
            if entry.is_file() and needle in name:
                matches.append(entry.relative_to(WORKSPACE_ROOT).as_posix())
            elif entry.is_dir():
                pending.append(entry)
            if len(matches) >= MAX_LIST_ENTRIES:
                break
    return sorted(matches)


@mcp.tool()
def move_file(source: str, destination: str) -> dict[str, str]:
    """Move or rename a regular file; destination must not already exist."""
    source_path = _workspace_path(source)
    destination_path = _workspace_path(destination)
    if not source_path.is_file():
        raise ValueError("Source must be a regular file.")
    if not destination_path.parent.is_dir():
        raise ValueError("Destination parent directory does not exist.")
    if destination_path.exists():
        raise ValueError("Destination already exists.")
    source_path.rename(destination_path)
    return {
        "source": source_path.relative_to(WORKSPACE_ROOT).as_posix(),
        "destination": destination_path.relative_to(WORKSPACE_ROOT).as_posix(),
    }


@mcp.tool()
def delete_path(path: str) -> dict[str, str]:
    """Delete a file or an empty directory; directories are never deleted recursively."""
    target = _workspace_path(path)
    if target.is_dir():
        target.rmdir()
    elif target.is_file():
        target.unlink()
    else:
        raise ValueError("Target must be a regular file or an empty directory.")
    return {"deleted": target.relative_to(WORKSPACE_ROOT).as_posix()}