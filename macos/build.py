"""Build a self-contained macOS Scholium.app (and optional .dmg).

Never copies a developer virtual environment. Downloads pinned official
python-build-standalone CPython 3.12.12 and installs locked binary wheels.
"""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]

RUNTIMES = {
    "arm64": {
        "url": (
            "https://github.com/astral-sh/python-build-standalone/releases/download/20260211/"
            "cpython-3.12.12%2B20260211-aarch64-apple-darwin-install_only_stripped.tar.gz"
        ),
        "sha256": "22625deaf5757e7c266cf1a096c9151a06b598b1e14632a2ec9993d58ec5fe84",
        "uv_platform": "aarch64-apple-darwin",
        "archive_name": "macruntime-arm64.tar.gz",
    },
    "x86_64": {
        "url": (
            "https://github.com/astral-sh/python-build-standalone/releases/download/20260211/"
            "cpython-3.12.12%2B20260211-x86_64-apple-darwin-install_only_stripped.tar.gz"
        ),
        "sha256": "a84ac7a36d465bc6eb68db84540fdb5da04333900e2c3cb34b5d454f2022048c",
        "uv_platform": "x86_64-apple-darwin",
        "archive_name": "macruntime-x86_64.tar.gz",
    },
}

ICONSET_SIZES = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]


def detect_arch() -> str:
    machine = platform.machine().lower()
    if machine in {"arm64", "aarch64"}:
        return "arm64"
    return "x86_64"


def read_default_version() -> str:
    source = (ROOT / "backend" / "app" / "update_check.py").read_text("utf8")
    match = re.search(r'^APP_VERSION\s*=\s*"([^"]+)"', source, re.MULTILINE)
    return match.group(1) if match else "0.1.0"


def local(path: Path) -> Path:
    info = path.lstat()
    if path.is_symlink() or getattr(info, "st_flags", 0) & 0x40000000:
        raise ValueError(f"请先将文件下载到本机并移除链接 {path.name}")
    return path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_icns(icon_path: Path, dest_icns: Path) -> bool:
    if sys.platform != "darwin":
        print("非 macOS 主机，跳过 .icns 图标生成。")
        return False
    if not shutil.which("sips") or not shutil.which("iconutil"):
        print("未找到 sips/iconutil，跳过 .icns 图标生成。")
        return False

    with tempfile.TemporaryDirectory(prefix="scholium-icon-") as tmp_raw:
        tmp = Path(tmp_raw)
        base_png = tmp / "icon_1024.png"
        if icon_path.suffix.lower() == ".png":
            shutil.copyfile(icon_path, base_png)
        else:
            try:
                import fitz  # type: ignore[import-untyped]
            except ImportError:
                print("当前 Python 未安装 pymupdf (fitz)，跳过 .icns 图标生成。")
                return False
            doc = fitz.open(icon_path)
            try:
                page = doc[0]
                rect = page.rect
                scale = 1024.0 / max(rect.width, rect.height, 1.0)
                pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=True)
                pix.save(str(base_png))
            finally:
                doc.close()

        iconset = tmp / "Scholium.iconset"
        iconset.mkdir()
        for filename, size in ICONSET_SIZES:
            out_png = iconset / filename
            subprocess.run(
                ["sips", "-z", str(size), str(size), str(base_png), "--out", str(out_png)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )
        dest_icns.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(dest_icns)],
            check=True,
        )
    if not dest_icns.is_file() or dest_icns.stat().st_size == 0:
        raise RuntimeError(f"图标生成失败：{dest_icns}")
    return True


def write_info_plist(contents_dir: Path, version: str, has_icon: bool) -> None:
    clean_ver = version.lstrip("vV")
    short_ver = clean_ver.split("-", 1)[0] or "0.1.0"
    plist: dict[str, object] = {
        "CFBundleDevelopmentRegion": "zh_CN",
        "CFBundleDisplayName": "Scholium",
        "CFBundleExecutable": "Scholium",
        "CFBundleIdentifier": "com.konstellation.scholium",
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "Scholium",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": short_ver,
        "CFBundleVersion": clean_ver,
        "LSMinimumSystemVersion": "14.0",
        "NSHighResolutionCapable": True,
        "NSPrincipalClass": "NSApplication",
    }
    if has_icon:
        plist["CFBundleIconFile"] = "Scholium"
    with (contents_dir / "Info.plist").open("wb") as fh:
        plistlib.dump(plist, fh)


def assemble(
    out_dir: Path,
    cache: Path,
    dist: Path,
    arch: str,
    version: str,
    dmg_path: Path | None,
    offline: bool,
    skip_codesign: bool,
) -> Path:
    if arch not in RUNTIMES:
        raise ValueError(f"不支持的架构：{arch}（可选：{', '.join(RUNTIMES)}）")
    if not (dist / "index.html").is_file():
        raise ValueError("请先构建前端（未找到 dist/index.html）")

    runtime_spec = RUNTIMES[arch]
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / runtime_spec["archive_name"]
    if not archive.exists():
        if offline:
            raise ValueError(f"离线模式缺少缓存运行时：{archive}")
        print(f"下载 CPython 3.12.12 ({arch})...")
        urllib.request.urlretrieve(runtime_spec["url"], archive)
    if sha256_file(local(archive)) != runtime_spec["sha256"]:
        raise ValueError(f"macOS Python 运行时 SHA-256 校验失败：{archive}")

    env = dict(os.environ, UV_CACHE_DIR=str(cache / f"uvcache-{arch}"), UV_NO_CONFIG="1")
    if offline:
        env["UV_OFFLINE"] = "1"

    project = cache / "locked"
    project.mkdir(exist_ok=True)
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(local(ROOT / "backend" / name), project / name)
    subprocess.run(
        [
            "uv",
            "export",
            "--frozen",
            "--no-dev",
            "--no-emit-project",
            "--output-file",
            "requirements.txt",
        ],
        cwd=project,
        env=env,
        stdout=subprocess.DEVNULL,
        check=True,
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    app_dir = out_dir / "Scholium.app"
    if app_dir.exists():
        raise FileExistsError(f"输出目标已存在，请先清理或换新目录：{app_dir}")

    contents_dir = app_dir / "Contents"
    macos_dir = contents_dir / "MacOS"
    resources_dir = contents_dir / "Resources"
    runtime_dir = resources_dir / "runtime"
    macos_dir.mkdir(parents=True)
    runtime_dir.mkdir(parents=True)

    print(f"解压独立 Python 运行时 ({arch})...")
    with tarfile.open(archive) as tar:
        tar.extractall(runtime_dir, filter="data")

    bundled_python = runtime_dir / "python" / "bin" / "python3"
    site_packages = runtime_dir / "python" / "lib" / "python3.12" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    print(f"安装锁定依赖 wheel ({runtime_spec['uv_platform']})...")
    install_cmd = [
        "uv",
        "pip",
        "install",
        "--target",
        str(site_packages),
        "--link-mode",
        "copy",
        "--require-hashes",
        "--only-binary",
        ":all:",
    ]
    if arch == detect_arch():
        install_cmd.extend(["--python", str(bundled_python)])
    else:
        install_cmd.extend([
            "--python-version",
            "3.12",
            "--python-platform",
            runtime_spec["uv_platform"],
        ])
    install_cmd.extend(["-r", "requirements.txt"])
    subprocess.run(
        install_cmd,
        cwd=project,
        env=env,
        check=True,
    )

    # Remove console scripts that may embed build-host interpreter paths.
    for directory in ("bin", "Scripts"):
        bin_dir = site_packages / directory
        if bin_dir.is_dir():
            for path in bin_dir.glob("*"):
                if path.is_file():
                    path.unlink()

    shutil.copyfile(local(ROOT / "windows" / "launch.py"), runtime_dir / "launch.py")
    (runtime_dir / "SCHOLIUM-MACOS-APP.txt").write_text(
        f"Konstellation · Scholium macOS App ({version}, {arch})\n",
        encoding="utf8",
    )

    launcher_dst = macos_dir / "Scholium"
    shutil.copyfile(local(ROOT / "macos" / "Scholium"), launcher_dst)
    os.chmod(launcher_dst, 0o755)

    for base, target in [(ROOT / "backend" / "app", "app"), (dist, "dist")]:
        for path in base.rglob("*"):
            local(path)
            if not path.is_file():
                continue
            relative = path.relative_to(base)
            if target == "app":
                if path.suffix != ".py" or any(p.startswith(".") for p in relative.parts):
                    continue
            elif relative != Path("index.html") and not (
                (relative.parts[0] == "assets" and path.suffix in {".js", ".mjs", ".css", ".svg", ".woff2"})
                or (relative.parts[0] == "brand" and path.suffix == ".svg")
                or (relative.parts[0] == "pdfjs" and not any(p.startswith(".") for p in relative.parts))
            ):
                continue
            data = path.read_bytes()
            if relative == Path("config.py"):
                data = re.sub(rb'"/Users/[^"]+"', b'"~/.local/share/scholium/unconfigured"', data)
            if re.search(rb"/Users/(?!\.\.\./)[a-zA-Z0-9_.-]+/", data):
                raise ValueError(f"发现本机绝对路径泄漏：{relative}")
            output = runtime_dir / target / relative
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)

    icon_png = ROOT / "docs" / "brand" / "scholium_app_icon.png"
    icon_src = icon_png if icon_png.is_file() else ROOT / "docs" / "brand" / "scholium_logo_badge.svg"
    has_icon = build_icns(local(icon_src), resources_dir / "Scholium.icns")
    write_info_plist(contents_dir, version, has_icon)

    if not skip_codesign and sys.platform == "darwin" and shutil.which("codesign"):
        print("执行 ad-hoc 签名...")
        subprocess.run(
            ["codesign", "--force", "--deep", "--sign", "-", str(app_dir)],
            check=True,
        )

    print("macOS .app 构建完成：", app_dir)

    if dmg_path is not None:
        if sys.platform != "darwin" or not shutil.which("hdiutil"):
            raise RuntimeError("生成 .dmg 需要 macOS 与 hdiutil。")
        dmg_path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="scholium-dmg-") as stage_raw:
            stage = Path(stage_raw)
            subprocess.run(["ditto", str(app_dir), str(stage / "Scholium.app")], check=True)
            os.symlink("/Applications", stage / "Applications")
            print(f"制作 DMG：{dmg_path}")
            subprocess.run(
                [
                    "hdiutil",
                    "create",
                    "-volname",
                    "Scholium",
                    "-srcfolder",
                    str(stage),
                    "-ov",
                    "-format",
                    "UDZO",
                    str(dmg_path),
                ],
                check=True,
            )
        size_mb = dmg_path.stat().st_size / (1024 * 1024)
        digest = sha256_file(dmg_path)
        print(f"DMG 构建完成：{dmg_path} ({size_mb:.2f} MiB) sha256={digest}")

    return app_dir


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--arch", choices=sorted(RUNTIMES), default=detect_arch())
    parser.add_argument("--version", default=read_default_version())
    parser.add_argument("--dmg", type=Path, default=None)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--skip-codesign", action="store_true")
    args = parser.parse_args()
    assemble(
        args.out.resolve(),
        args.cache.resolve(),
        args.dist.resolve(),
        args.arch,
        args.version,
        args.dmg.resolve() if args.dmg else None,
        args.offline,
        args.skip_codesign,
    )
