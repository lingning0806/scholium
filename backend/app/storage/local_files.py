"""Inspect metadata before opening files on macOS or Windows cloud drives."""
import os

# Offline, recall-on-open, recall-on-data-access. A regular local Windows
# stat_result has st_file_attributes and no BSD st_flags.
_WINDOWS_OFFLINE = 0x1000 | 0x40000 | 0x400000


def is_placeholder(info: os.stat_result) -> bool:
    return bool(getattr(info, "st_flags", 0) & 0x40000000 or
                getattr(info, "st_file_attributes", 0) & _WINDOWS_OFFLINE)
