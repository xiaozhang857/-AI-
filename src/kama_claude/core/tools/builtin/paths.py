from pathlib import Path


def workspace_path(value: str) -> Path:
    path = Path(value)
    if path.anchor or ".." in path.parts or ":" in value or path.is_reserved():
        raise PermissionError(f"path traversal or non-relative path: {value}")
    root = Path.cwd().resolve()
    if not (root / path).resolve().is_relative_to(root):
        raise PermissionError(f"path leaves the workspace: {value}")
    return path
