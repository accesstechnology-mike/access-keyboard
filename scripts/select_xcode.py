#!/usr/bin/env python3
"""Select the newest Xcode 27 and make it the active toolchain.

GitHub's ``xcode-27`` runner installs more than one Xcode 27. The image
default (``xcode-select``) is not always the newest. This asks every Xcode
under ``/Applications`` for its version and its iOS SDK, switches to the
newest Xcode 27 whose iOS SDK is also 27, and exits non-zero when that
Xcode is missing or any installed Xcode cannot be read.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

# App Store uploads need the iOS 27 SDK, which ships with Xcode 27.
REQUIRED_MAJOR = 27

_XCODE_VERSION = re.compile(r"^Xcode\s+(\d+(?:\.\d+)*)\s*$", re.MULTILINE)
_BUILD_VERSION = re.compile(r"^Build version\s+(\S+)\s*$", re.MULTILINE)
_SDK_VERSION = re.compile(r"^\d+(?:\.\d+)*$")
_BUILD_PARTS = re.compile(r"(\d+)([A-Z])(\d+)([a-z]?)")


@dataclass(frozen=True)
class XcodeInstall:
    path: Path
    version: tuple[int, ...] | None = None
    build: str = ""
    sdk_version: tuple[int, ...] | None = None
    error: str | None = None


def format_version(version: tuple[int, ...] | None) -> str:
    if not version:
        return "unknown"
    return ".".join(str(part) for part in version)


def version_sort_key(version: tuple[int, ...]) -> tuple[int, ...]:
    trimmed = version
    while len(trimmed) > 1 and trimmed[-1] == 0:
        trimmed = trimmed[:-1]
    return trimmed


def build_sort_key(build: str) -> tuple:
    match = _BUILD_PARTS.fullmatch(build)
    if match:
        return (
            1,
            int(match.group(1)),
            match.group(2),
            int(match.group(3)),
            match.group(4),
        )
    return (0, build)


def parse_xcodebuild_version(text: str) -> tuple[tuple[int, ...], str]:
    version_match = _XCODE_VERSION.search(text)
    build_match = _BUILD_VERSION.search(text)
    if not version_match or not build_match:
        raise RuntimeError(f"could not parse xcodebuild -version output:\n{text}")
    version = tuple(int(part) for part in version_match.group(1).split("."))
    return version, build_match.group(1)


def parse_sdk_version(text: str) -> tuple[int, ...]:
    found: tuple[int, ...] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if _SDK_VERSION.fullmatch(stripped):
            found = tuple(int(part) for part in stripped.split("."))
    if found is None:
        raise RuntimeError(f"could not parse the iOS SDK version from:\n{text}")
    return found


def format_inventory(installs: Sequence[XcodeInstall], applications: Path) -> str:
    if not installs:
        return f"Xcode installations in {applications}: none"
    lines = [f"Xcode installations in {applications}:"]
    for install in installs:
        if install.error:
            lines.append(f"  {install.path}: {install.error}")
            continue
        lines.append(
            f"  {install.path}: Xcode {format_version(install.version)} "
            f"({install.build}), iOS SDK {format_version(install.sdk_version)}"
        )
    return "\n".join(lines)


def choose_xcode(
    installs: Sequence[XcodeInstall],
    applications: Path,
    major: int = REQUIRED_MAJOR,
) -> XcodeInstall:
    inventory = format_inventory(installs, applications)
    broken = [install for install in installs if install.error]
    if broken:
        raise RuntimeError(
            "An installed Xcode could not be read, so no Xcode was selected.\n"
            + inventory
        )
    matching = [
        install
        for install in installs
        if install.version and install.version[0] == major
    ]
    if not matching:
        raise RuntimeError(
            f"Xcode {major} with the iOS {major} SDK is not installed. "
            "The build stops here.\n" + inventory
        )
    chosen = max(
        matching,
        key=lambda install: (
            version_sort_key(install.version or ()),
            build_sort_key(install.build),
            str(install.path),
        ),
    )
    if not chosen.sdk_version or chosen.sdk_version[0] != major:
        raise RuntimeError(
            f"Newest Xcode {format_version(chosen.version)} ({chosen.build}) "
            f"at {chosen.path} has iOS SDK {format_version(chosen.sdk_version)}. "
            f"The iOS {major} SDK is required.\n" + inventory
        )
    return chosen


def discover_xcode_installs(
    applications: Path,
    query: Callable[[Path], tuple[tuple[int, ...], str, tuple[int, ...]]],
) -> list[XcodeInstall]:
    if not applications.is_dir():
        raise RuntimeError(
            f"Xcode applications directory does not exist: {applications}"
        )
    installs: list[XcodeInstall] = []
    seen: set[Path] = set()
    for path in sorted(applications.glob("Xcode*.app")):
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            installs.append(XcodeInstall(path=path, error=f"could not resolve: {exc}"))
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if not resolved.is_dir():
            installs.append(XcodeInstall(path=resolved, error="not an Xcode app bundle"))
            continue
        developer_dir = resolved / "Contents" / "Developer"
        if not developer_dir.is_dir():
            installs.append(
                XcodeInstall(path=resolved, error=f"missing {developer_dir}")
            )
            continue
        try:
            version, build, sdk_version = query(developer_dir)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
            installs.append(XcodeInstall(path=resolved, error=str(exc)))
            continue
        installs.append(
            XcodeInstall(
                path=resolved,
                version=version,
                build=build,
                sdk_version=sdk_version,
            )
        )
    installs.sort(key=lambda install: str(install.path))
    return installs


def _run(
    args: list[str],
    env: dict[str, str] | None = None,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            args,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"{' '.join(args)} timed out after {timeout}s") from exc


def query_xcode_install(developer_dir: Path) -> tuple[tuple[int, ...], str, tuple[int, ...]]:
    env = os.environ.copy()
    env["DEVELOPER_DIR"] = str(developer_dir)
    version_run = _run(["xcodebuild", "-version"], env=env, timeout=180)
    if version_run.returncode != 0:
        raise RuntimeError(
            "xcodebuild -version failed "
            f"(exit {version_run.returncode}):\n{version_run.stdout}{version_run.stderr}"
        )
    sdk_run = _run(
        ["xcodebuild", "-version", "-sdk", "iphoneos", "SDKVersion"],
        env=env,
        timeout=180,
    )
    if sdk_run.returncode != 0:
        raise RuntimeError(
            "xcodebuild -version -sdk iphoneos SDKVersion failed "
            f"(exit {sdk_run.returncode}):\n{sdk_run.stdout}{sdk_run.stderr}"
        )
    version, build = parse_xcodebuild_version(version_run.stdout)
    sdk_version = parse_sdk_version(sdk_run.stdout)
    return version, build, sdk_version


def _paths_match(reported: str, expected: Path) -> bool:
    if not reported:
        return False
    try:
        return Path(reported).resolve() == expected.resolve()
    except OSError:
        return False


def switch_xcode(developer_dir: Path) -> None:
    print(f"+ sudo xcode-select -s {developer_dir}", flush=True)
    selected = _run(["sudo", "xcode-select", "-s", str(developer_dir)])
    if selected.returncode != 0:
        raise RuntimeError(
            "xcode-select failed "
            f"(exit {selected.returncode}):\n{selected.stdout}{selected.stderr}"
        )
    current = _run(["xcode-select", "-p"])
    reported = current.stdout.strip()
    if current.returncode != 0 or not _paths_match(reported, developer_dir):
        raise RuntimeError(
            f"xcode-select -p is {reported or '(empty)'}, expected {developer_dir}.\n"
            f"{current.stderr}"
        )
    # sudo clears DEVELOPER_DIR, so this prepares the Xcode xcode-select now points at.
    # Output stays in the job log; a first launch can take several minutes.
    print("+ sudo xcodebuild -runFirstLaunch", flush=True)
    try:
        first_launch = subprocess.run(
            ["sudo", "xcodebuild", "-runFirstLaunch"],
            check=False,
            timeout=900,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("xcodebuild -runFirstLaunch timed out after 900s") from exc
    if first_launch.returncode != 0:
        raise RuntimeError(
            f"xcodebuild -runFirstLaunch failed (exit {first_launch.returncode})"
        )


def publish_developer_dir(developer_dir: Path) -> None:
    value = str(developer_dir)
    os.environ["DEVELOPER_DIR"] = value
    github_env = os.environ.get("GITHUB_ENV")
    if not github_env:
        return
    with open(github_env, "a", encoding="utf-8") as handle:
        handle.write(f"DEVELOPER_DIR={value}\n")


def active_toolchain_versions() -> tuple[tuple[int, ...], str, tuple[int, ...]]:
    """Read the toolchain ``xcode-select`` points at, ignoring ``DEVELOPER_DIR``."""
    env = os.environ.copy()
    env.pop("DEVELOPER_DIR", None)
    version_run = _run(["xcodebuild", "-version"], env=env, timeout=180)
    if version_run.returncode != 0:
        raise RuntimeError(
            "xcodebuild -version failed after xcode-select "
            f"(exit {version_run.returncode}):\n{version_run.stdout}{version_run.stderr}"
        )
    sdk_run = _run(
        ["xcodebuild", "-version", "-sdk", "iphoneos", "SDKVersion"],
        env=env,
        timeout=180,
    )
    if sdk_run.returncode != 0:
        raise RuntimeError(
            "iOS SDK check failed after xcode-select "
            f"(exit {sdk_run.returncode}):\n{sdk_run.stdout}{sdk_run.stderr}"
        )
    version, build = parse_xcodebuild_version(version_run.stdout)
    return version, build, parse_sdk_version(sdk_run.stdout)


def select_and_switch(applications: Path, major: int = REQUIRED_MAJOR) -> XcodeInstall:
    installs = discover_xcode_installs(applications, query_xcode_install)
    chosen = choose_xcode(installs, applications, major=major)
    developer_dir = chosen.path / "Contents" / "Developer"
    print(format_inventory(installs, applications))
    print(
        f"Selected Xcode {format_version(chosen.version)} ({chosen.build}) "
        f"at {chosen.path}"
    )
    switch_xcode(developer_dir)
    version, build, sdk_version = active_toolchain_versions()
    if not version or version[0] != major or not sdk_version or sdk_version[0] != major:
        raise RuntimeError(
            "The active toolchain is "
            f"Xcode {format_version(version)} ({build}), "
            f"iOS SDK {format_version(sdk_version)}. "
            f"Xcode {major} with the iOS {major} SDK is required."
        )
    if version_sort_key(version) != version_sort_key(chosen.version or ()) or build != chosen.build:
        raise RuntimeError(
            "xcode-select activated "
            f"Xcode {format_version(version)} ({build}), "
            f"but the selected install is "
            f"Xcode {format_version(chosen.version)} ({chosen.build})."
        )
    publish_developer_dir(developer_dir)
    print(f"DEVELOPER_DIR={developer_dir}")
    print(f"iOS SDK {format_version(sdk_version)}")
    return chosen


def main() -> int:
    try:
        select_and_switch(Path("/Applications"))
    except RuntimeError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
