from __future__ import annotations

import platform as _platform
import re
import sys
import time
from typing import Literal

import httpx
from pydantic import BaseModel

from app.config import Settings

APP_VERSION = "0.1.0-alpha.6"
DEFAULT_UPDATE_REPO = "lingning0806/scholium"
CACHE_TTL_SECONDS = 6 * 3600
FORCE_DEBOUNCE_SECONDS = 10
REQUEST_TIMEOUT_SECONDS = 4.0

_SEMVER_RE = re.compile(
    r"^[vV]?(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


class ParsedVersion(BaseModel):
    major: int
    minor: int
    patch: int
    prerelease: tuple[str, ...] = ()

    @property
    def is_prerelease(self) -> bool:
        return bool(self.prerelease)


class UpdateCheckResult(BaseModel):
    status: Literal["ok", "disabled", "error"]
    current_version: str = APP_VERSION
    has_update: bool = False
    latest_version: str | None = None
    release_name: str | None = None
    is_prerelease: bool = False
    published_at: str | None = None
    summary: str | None = None
    release_url: str
    download_url: str | None = None
    download_label: str | None = None
    checked_at: float | None = None
    cached: bool = False
    message: str | None = None


_cache: dict[tuple[str, str, str, str], tuple[float, UpdateCheckResult]] = {}


def reset_update_cache() -> None:
    _cache.clear()


def _releases_page_url(repo: str) -> str:
    return f"https://github.com/{repo}/releases"


def parse_version(raw: str | None) -> ParsedVersion | None:
    if not raw:
        return None
    match = _SEMVER_RE.match(raw.strip())
    if not match:
        return None
    pre_raw = match.group("pre")
    pre_parts = tuple(pre_raw.split(".")) if pre_raw else ()
    return ParsedVersion(
        major=int(match.group("major")),
        minor=int(match.group("minor")),
        patch=int(match.group("patch")),
        prerelease=pre_parts,
    )


def _compare_prerelease(left: tuple[str, ...], right: tuple[str, ...]) -> int:
    if not left and not right:
        return 0
    if not left:
        return 1  # 正式版 > 预发布版
    if not right:
        return -1
    for a, b in zip(left, right):
        if a == b:
            continue
        a_num = a.isdigit()
        b_num = b.isdigit()
        if a_num and b_num:
            return -1 if int(a) < int(b) else 1
        if a_num != b_num:
            return -1 if a_num else 1
        return -1 if a < b else 1
    if len(left) == len(right):
        return 0
    return -1 if len(left) < len(right) else 1


def compare_versions(left: ParsedVersion, right: ParsedVersion) -> int:
    left_core = (left.major, left.minor, left.patch)
    right_core = (right.major, right.minor, right.patch)
    if left_core != right_core:
        return -1 if left_core < right_core else 1
    return _compare_prerelease(left.prerelease, right.prerelease)


def is_newer_version(current: str, candidate: str) -> bool:
    cur = parse_version(current)
    cand = parse_version(candidate)
    if cur is None or cand is None:
        return False
    # 正式版默认不推送预发布版；预发布版用户可接收更高预发布版和正式版。
    if not cur.is_prerelease and cand.is_prerelease:
        return False
    return compare_versions(cand, cur) > 0


def select_download_asset(
    assets: list[dict],
    release_url: str,
    platform: str | None = None,
    machine: str | None = None,
) -> tuple[str, str]:
    target_platform = sys.platform if platform is None else platform
    target_machine = (_platform.machine() if machine is None else machine).lower()
    if target_platform == "win32":
        installer_url = None
        portable_url = None
        for asset in assets:
            name = str(asset.get("name") or "")
            url = str(asset.get("browser_download_url") or "")
            if not url.startswith("https://"):
                continue
            if "Setup-win-x64.exe" in name:
                installer_url = url
                break
            if "win-x64.zip" in name and portable_url is None:
                portable_url = url
        if installer_url:
            return installer_url, "下载 Windows 安装包"
        if portable_url:
            return portable_url, "下载 Windows 便携版"
    elif target_platform == "darwin":
        arch = "arm64" if target_machine in {"arm64", "aarch64"} else "x86_64"
        arch_dmg_url = None
        macos_dmg_url = None
        any_dmg_url = None
        for asset in assets:
            name = str(asset.get("name") or "")
            name_lower = name.lower()
            url = str(asset.get("browser_download_url") or "")
            if not url.startswith("https://"):
                continue
            if f"macos-{arch}.dmg" in name_lower:
                arch_dmg_url = url
                break
            if "macos" in name_lower and name_lower.endswith(".dmg") and macos_dmg_url is None:
                macos_dmg_url = url
            elif name_lower.endswith(".dmg") and any_dmg_url is None:
                any_dmg_url = url
        chosen = arch_dmg_url or macos_dmg_url or any_dmg_url
        if chosen:
            return chosen, "下载 macOS 安装包"
    return release_url, "前往发布页"


def extract_summary(body: str | None, max_len: int = 180) -> str | None:
    if not body:
        return None
    points: list[str] = []
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(("#", "---", "```", ">")):
            continue
        line = re.sub(r"^(?:[-*+]|\d+\.)\s+", "", line)
        line = re.sub(r"`([^`]+)`", r"\1", line)
        line = re.sub(r"\*\*([^*]+)\*\*", r"\1", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = " ".join(line.split())
        if not line:
            continue
        points.append(line)
        if len(points) >= 3:
            break
    if not points:
        return None
    summary = "；".join(points)
    if len(summary) > max_len:
        summary = summary[: max_len - 1].rstrip("；，。 ") + "…"
    return summary


def _pick_best_release(releases: list[dict], current_version: str) -> tuple[ParsedVersion, dict] | None:
    cur = parse_version(current_version)
    if cur is None:
        return None
    best: tuple[ParsedVersion, dict] | None = None
    for item in releases:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        tag = str(item.get("tag_name") or "").strip()
        parsed = parse_version(tag)
        if parsed is None:
            continue
        if not cur.is_prerelease and (parsed.is_prerelease or item.get("prerelease")):
            continue
        if best is None or compare_versions(parsed, best[0]) > 0:
            best = (parsed, item)
    return best


def _clean_version_tag(raw: str) -> str:
    return raw.strip().lstrip("vV")


def _safe_release_url(raw: str | None, fallback: str) -> str:
    candidate = (raw or "").strip()
    if candidate.startswith("https://"):
        return candidate
    return fallback


async def check_for_updates(
    settings: Settings,
    *,
    force: bool = False,
    client: httpx.AsyncClient | None = None,
    platform: str | None = None,
    machine: str | None = None,
) -> UpdateCheckResult:
    repo = (settings.update_repo or DEFAULT_UPDATE_REPO).strip() or DEFAULT_UPDATE_REPO
    fallback_url = _releases_page_url(repo)
    target_platform = sys.platform if platform is None else platform
    target_machine = (_platform.machine() if machine is None else machine).lower()

    if not settings.update_check_enabled:
        return UpdateCheckResult(
            status="disabled",
            current_version=APP_VERSION,
            has_update=False,
            release_url=fallback_url,
            message="当前模式已禁用联网检查更新。",
        )

    now = time.time()
    cache_key = (repo, APP_VERSION, target_platform, target_machine)
    use_cache = client is None
    if use_cache and cache_key in _cache:
        ts, cached_result = _cache[cache_key]
        age = now - ts
        if (not force and age < CACHE_TTL_SECONDS) or (force and age < FORCE_DEBOUNCE_SECONDS):
            return cached_result.model_copy(update={"cached": True})

    api_url = f"https://api.github.com/repos/{repo}/releases?per_page=10"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": f"Scholium/{APP_VERSION}",
    }

    try:
        if client is not None:
            resp = await client.get(api_url, headers=headers)
        else:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=True) as owned:
                resp = await owned.get(api_url, headers=headers)
        if resp.status_code != 200:
            raise httpx.HTTPStatusError(
                f"GitHub API returned {resp.status_code}",
                request=resp.request,
                response=resp,
            )
        payload = resp.json()
        if not isinstance(payload, list):
            raise ValueError("Unexpected releases payload")
    except Exception:
        return UpdateCheckResult(
            status="error",
            current_version=APP_VERSION,
            has_update=False,
            release_url=fallback_url,
            checked_at=now,
            cached=False,
            message="暂时无法连接 GitHub 检查更新，请稍后再试或直接访问发布页。",
        )

    best = _pick_best_release(payload, APP_VERSION)
    if best is None:
        result = UpdateCheckResult(
            status="ok",
            current_version=APP_VERSION,
            has_update=False,
            release_url=fallback_url,
            checked_at=now,
            cached=False,
            message="已是最新版本。",
        )
    else:
        _, release = best
        tag_name = str(release.get("tag_name") or "").strip()
        latest_version = _clean_version_tag(tag_name)
        has_update = is_newer_version(APP_VERSION, tag_name)
        release_url = _safe_release_url(release.get("html_url"), fallback_url)
        raw_assets = release.get("assets")
        assets = raw_assets if isinstance(raw_assets, list) else []
        download_url, download_label = select_download_asset(
            assets, release_url, platform=target_platform, machine=target_machine
        )
        result = UpdateCheckResult(
            status="ok",
            current_version=APP_VERSION,
            has_update=has_update,
            latest_version=latest_version,
            release_name=str(release.get("name") or "").strip() or f"v{latest_version}",
            is_prerelease=bool(release.get("prerelease")) or bool(parse_version(tag_name) and parse_version(tag_name).is_prerelease),  # type: ignore[union-attr]
            published_at=str(release.get("published_at") or "").strip() or None,
            summary=extract_summary(release.get("body")),
            release_url=release_url,
            download_url=download_url,
            download_label=download_label,
            checked_at=now,
            cached=False,
            message=f"发现新版本 v{latest_version}。" if has_update else "已是最新版本。",
        )

    if use_cache:
        _cache[cache_key] = (now, result)
    return result
