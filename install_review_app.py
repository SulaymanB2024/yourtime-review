"""Build and optionally install the native offline review app. No capture grants."""

from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path

from daily_analysis import ZONE

SOURCE = Path(__file__).resolve().parent
NATIVE = SOURCE / "native"
if not NATIVE.is_dir():
    NATIVE = SOURCE.parents[1] / "macos/native"


def build(destination: Path, python: Path, *, install: bool = False,
          fixture_home: Path | None = None) -> Path:
    destination = destination.absolute()
    if destination.suffix != ".app" or destination.is_symlink():
        raise ValueError("Choose a new local .app destination")
    for parent in destination.parents:
        if parent.is_symlink():
            raise ValueError("Application parents must not be symbolic links")
    if destination.exists():
        raise ValueError("Application already exists; preserve it before installing another build")
    if fixture_home and (install or not fixture_home.is_dir()):
        raise ValueError("Fixture bundles need an existing synthetic home and cannot be installed")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".yourtime-review-build-", dir=destination.parent) as temporary:
        app = Path(temporary) / destination.name
        executable = app / "Contents/MacOS/yourtime-review"
        executable.parent.mkdir(parents=True)
        info = plistlib.loads((NATIVE / "Review-Info.plist").read_bytes())
        info.update(YourTimeSource=str(SOURCE), YourTimePython=str(python.absolute()), YourTimeTimeZone=str(ZONE))
        if fixture_home:
            info["YourTimeFixtureHome"] = str(fixture_home.absolute())
            info["CFBundleIdentifier"] += ".fixture"
            info.pop("CFBundleURLTypes", None)
        (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info))
        subprocess.run(["/usr/bin/clang", "-fobjc-arc", "-O2", "-Wall", "-Wextra",
                        "-framework", "Foundation", "-framework", "AppKit",
                        str(NATIVE / "YourTimeReview.m"), "-o", str(executable)], check=True, timeout=120)
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", str(app)], check=True, timeout=30)
        subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(app)], check=True, timeout=30)
        os.replace(app, destination)
    if install:
        registry = "/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
        subprocess.run([registry, "-f", str(destination)], check=True, timeout=30)
    return destination


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--python", type=Path, default=Path(sys.executable))
    parser.add_argument("--install", action="store_true")
    parser.add_argument("--fixture-home", type=Path)
    args = parser.parse_args()
    print(build(args.destination, args.python, install=args.install, fixture_home=args.fixture_home))


if __name__ == "__main__":
    main()
