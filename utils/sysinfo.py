"""Tiny system/library introspection used by /stats and scripts/verify_env.py."""

from __future__ import annotations

from importlib import metadata


def memory_usage() -> str | None:
    """Resident memory of this process (Linux), e.g. '212 MB'."""
    try:
        with open("/proc/self/status", encoding="ascii") as handle:
            for line in handle:
                if line.startswith("VmRSS:"):
                    return f"{int(line.split()[1]) / 1024:.0f} MB"
    except (OSError, ValueError):
        pass
    return None


def dist_version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def lib_versions() -> str:
    parts = []
    for dist, label in (("kurigram", "kurigram"), ("py-tgcalls", "py-tgcalls"), ("yt-dlp", "yt-dlp")):
        version = dist_version(dist)
        if version:
            parts.append(f"{label} {version}")
    return " · ".join(parts)
