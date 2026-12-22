"""Inspect metadata before opening files on macOS or Windows cloud drives."""
import os
from pathlib import Path

# Offline, recall-on-open, recall-on-data-access. A regular local Windows
# stat_result has st_file_attributes and no BSD st_flags.
_WINDOWS_OFFLINE = 0x1000 | 0x40000 | 0x400000
_SYSTEM_ROOT_SYMLINKS = {"/tmp", "/var", "/etc"}


def is_placeholder(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_flags", 0) & 0x40000000 or
                getattr(info, "st_file_attributes", 0) & _WINDOWS_OFFLINE)


def reject_symlink_path(raw_path: Path, message: str = "不允许通过符号链接挂载或绑定文件。") -> Path:
    """Reject symlinks on the target file or any non-system ancestor directory."""
    expanded = raw_path.expanduser()
    target = Path(os.path.abspath(str(expanded)))
    cur = target
    seen: set[str] = set()
    while True:
        cur_str = str(cur)
        if cur_str in seen:
            break
        seen.add(cur_str)
        if cur_str not in _SYSTEM_ROOT_SYMLINKS and cur.is_symlink():
            raise ValueError(message)
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return target.resolve()


def is_inside_bookpack(path: Path, data_root: Path) -> bool:
    """Return True if path resolves inside any *.bookpack directory under data_root."""
    try:
        resolved = path.resolve()
        root = data_root.resolve()
        rel = resolved.relative_to(root)
    except ValueError:
        return False
    return bool(rel.parts) and rel.parts[0].lower().endswith(".bookpack")
