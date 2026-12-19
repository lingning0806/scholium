from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.main import create_app
from app.update_check import (
    APP_VERSION,
    check_for_updates,
    extract_summary,
    is_newer_version,
    reset_update_cache,
    select_download_asset,
)


@pytest.fixture(autouse=True)
def _clear_cache():
    reset_update_cache()
    yield
    reset_update_cache()


@pytest.mark.parametrize(
    ("current", "candidate", "expected"),
    [
        ("0.1.0-alpha", "v0.1.0-alpha", False),
        ("0.1.0-alpha", "0.1.0-alpha.2", True),
        ("0.1.0-alpha.1", "0.1.0-alpha.2", True),
        ("0.1.0-alpha.2", "0.1.0-alpha.10", True),
        ("0.1.0-alpha", "0.1.0-beta.1", True),
        ("0.1.0-alpha", "0.1.0-rc.1", True),
        ("0.1.0-alpha", "0.1.0", True),
        ("0.1.0-alpha", "v0.2.0", True),
        ("0.1.0-beta.1", "0.1.0-alpha.9", False),
        ("0.1.0", "0.1.1-alpha", False),
        ("0.1.0", "0.1.1-rc.1", False),
        ("0.1.0", "0.1.0-alpha", False),
        ("0.1.0", "0.1.1", True),
        ("0.1.0", "invalid-tag", False),
    ],
)
def test_is_newer_version(current: str, candidate: str, expected: bool) -> None:
    assert is_newer_version(current, candidate) is expected


def test_select_download_asset() -> None:
    release_url = "https://github.com/lingning0806/scholium/releases/tag/v0.2.0"
    assets = [
        {
            "name": "Scholium-v0.2.0-win-x64.zip",
            "browser_download_url": "https://github.com/lingning0806/scholium/releases/download/v0.2.0/Scholium-v0.2.0-win-x64.zip",
        },
        {
            "name": "Scholium-v0.2.0-Setup-win-x64.exe",
            "browser_download_url": "https://github.com/lingning0806/scholium/releases/download/v0.2.0/Scholium-v0.2.0-Setup-win-x64.exe",
        },
    ]
    assert select_download_asset(assets, release_url, platform="win32") == (
        assets[1]["browser_download_url"],
        "下载 Windows 安装包",
    )
    assert select_download_asset([assets[0]], release_url, platform="win32") == (
        assets[0]["browser_download_url"],
        "下载 Windows 便携版",
    )
    assert select_download_asset([], release_url, platform="win32") == (
        release_url,
        "前往发布页",
    )
    assert select_download_asset(assets, release_url, platform="darwin") == (
        release_url,
        "前往发布页",
    )
    assert select_download_asset(assets, release_url, platform="linux") == (
        release_url,
        "前往发布页",
    )

    mac_arm = {
        "name": "Scholium-v0.2.0-macos-arm64.dmg",
        "browser_download_url": "https://github.com/lingning0806/scholium/releases/download/v0.2.0/Scholium-v0.2.0-macos-arm64.dmg",
    }
    mac_x64 = {
        "name": "Scholium-v0.2.0-macos-x86_64.dmg",
        "browser_download_url": "https://github.com/lingning0806/scholium/releases/download/v0.2.0/Scholium-v0.2.0-macos-x86_64.dmg",
    }
    mac_universal = {
        "name": "Scholium-v0.2.0-macos.dmg",
        "browser_download_url": "https://github.com/lingning0806/scholium/releases/download/v0.2.0/Scholium-v0.2.0-macos.dmg",
    }
    assert select_download_asset(
        [*assets, mac_x64, mac_arm], release_url, platform="darwin", machine="arm64"
    ) == (mac_arm["browser_download_url"], "下载 macOS 安装包")
    assert select_download_asset(
        [*assets, mac_arm, mac_x64], release_url, platform="darwin", machine="x86_64"
    ) == (mac_x64["browser_download_url"], "下载 macOS 安装包")
    assert select_download_asset(
        [*assets, mac_universal], release_url, platform="darwin", machine="arm64"
    ) == (mac_universal["browser_download_url"], "下载 macOS 安装包")
    assert select_download_asset(
        [*assets, mac_arm], release_url, platform="darwin", machine="x86_64"
    ) == (mac_arm["browser_download_url"], "下载 macOS 安装包")


def test_extract_summary_cleans_markdown() -> None:
    body = """## 更新亮点
> [!NOTE]
> 这段提示引用不应进入摘要
- 新增 **应用内更新检查**（支持 `force` 刷新）
- 优化 [Windows 安装包](https://example.com) 启动报错提示
- 修复若干边界问题
- 第四个条目不应出现
"""
    summary = extract_summary(body)
    assert summary is not None
    assert "[!NOTE]" not in summary
    assert "新增 应用内更新检查（支持 force 刷新）" in summary
    assert "优化 Windows 安装包 启动报错提示" in summary
    assert "修复若干边界问题" in summary
    assert "第四个条目" not in summary


async def test_check_for_updates_disabled_makes_no_request() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=[])

    settings = Settings(SCHOLIUM_UPDATE_CHECK_ENABLED=False)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await check_for_updates(settings, force=True, client=client)

    assert calls == 0
    assert result.status == "disabled"
    assert result.has_update is False
    assert result.current_version == APP_VERSION


async def test_check_for_updates_filters_draft_and_picks_highest() -> None:
    payload = [
        {
            "tag_name": "v9.9.9",
            "draft": True,
            "prerelease": False,
            "html_url": "https://github.com/lingning0806/scholium/releases/tag/v9.9.9",
            "assets": [],
        },
        {
            "tag_name": "v0.1.0-alpha.3",
            "name": "Scholium v0.1.0-alpha.3",
            "draft": False,
            "prerelease": True,
            "published_at": "2026-12-20T00:00:00Z",
            "body": "- 修复更新检查缓存\n- 改善书架提示条",
            "html_url": "https://github.com/lingning0806/scholium/releases/tag/v0.1.0-alpha.3",
            "assets": [
                {
                    "name": "Scholium-v0.1.0-alpha.3-Setup-win-x64.exe",
                    "browser_download_url": "https://github.com/lingning0806/scholium/releases/download/v0.1.0-alpha.3/Scholium-v0.1.0-alpha.3-Setup-win-x64.exe",
                }
            ],
        },
        {
            "tag_name": "v0.1.0-alpha",
            "draft": False,
            "prerelease": True,
            "html_url": "https://github.com/lingning0806/scholium/releases/tag/v0.1.0-alpha",
            "assets": [],
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    settings = Settings(SCHOLIUM_UPDATE_CHECK_ENABLED=True)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        result = await check_for_updates(settings, client=client, platform="win32")

    assert result.status == "ok"
    assert result.has_update is True
    assert result.latest_version == "0.1.0-alpha.3"
    assert result.is_prerelease is True
    assert result.download_label == "下载 Windows 安装包"
    assert result.summary == "修复更新检查缓存；改善书架提示条"


async def test_check_for_updates_handles_rate_limit_and_timeout() -> None:
    settings = Settings(SCHOLIUM_UPDATE_CHECK_ENABLED=True)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(403, json={"message": "rate limit"}))
    ) as client:
        res_403 = await check_for_updates(settings, client=client)
    assert res_403.status == "error"
    assert res_403.has_update is False
    assert "暂时无法连接 GitHub" in (res_403.message or "")

    def raise_timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timeout", request=req)

    async with httpx.AsyncClient(transport=httpx.MockTransport(raise_timeout)) as client:
        res_timeout = await check_for_updates(settings, client=client)
    assert res_timeout.status == "error"
    assert res_timeout.has_update is False


async def test_check_for_updates_cache_and_force_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url: str, headers: dict):
            nonlocal calls
            calls += 1
            return httpx.Response(
                200,
                json=[
                    {
                        "tag_name": f"v{APP_VERSION}",
                        "draft": False,
                        "prerelease": True,
                        "html_url": f"https://github.com/lingning0806/scholium/releases/tag/v{APP_VERSION}",
                        "assets": [],
                    }
                ],
                request=httpx.Request("GET", url, headers=headers),
            )

    import app.update_check as uc

    now = [1000.0]
    monkeypatch.setattr(uc.time, "time", lambda: now[0])
    monkeypatch.setattr(uc.httpx, "AsyncClient", FakeAsyncClient)

    settings = Settings(SCHOLIUM_UPDATE_CHECK_ENABLED=True)
    first = await check_for_updates(settings)
    assert first.status == "ok"
    assert first.cached is False
    assert calls == 1

    # TTL 内非 force 命中缓存
    now[0] = 1005.0
    second = await check_for_updates(settings)
    assert second.cached is True
    assert calls == 1

    # 10 秒防抖内 force 也命中缓存
    third = await check_for_updates(settings, force=True)
    assert third.cached is True
    assert calls == 1

    # 超过 10 秒防抖后 force 刷新
    now[0] = 1015.0
    fourth = await check_for_updates(settings, force=True)
    assert fourth.cached is False
    assert calls == 2


def test_system_endpoints_health_and_update_check(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCHOLIUM_DATA_DIR", str(tmp_path / "bookpacks"))
    monkeypatch.setenv("SCHOLIUM_CLI_SANDBOX_DIR", str(tmp_path / "sandbox"))
    monkeypatch.setenv("SCHOLIUM_UPDATE_CHECK_ENABLED", "false")
    get_settings.cache_clear()
    try:
        app = create_app()
        with TestClient(app) as client:
            health = client.get("/api/v1/system/health")
            assert health.status_code == 200
            assert health.json()["version"] == APP_VERSION

            update = client.get("/api/v1/system/update-check")
            assert update.status_code == 200
            body = update.json()
            assert body["status"] == "disabled"
            assert body["current_version"] == APP_VERSION
            assert body["has_update"] is False
    finally:
        get_settings.cache_clear()
