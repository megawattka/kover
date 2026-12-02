"""Script to check and verify release tag."""

import os
from pathlib import Path
import re
import runpy
import tomllib
from typing import Any


def main() -> None:
    """Main entry for script.

    Raises:
        SystemExit: if something goes wrong.

    """
    with Path("pyproject.toml").open("rb") as pyproject:
        version: object = tomllib.load(pyproject)["project"]["version"]

    code: dict[str, Any] = runpy.run_path("kover/__version__.py")
    runtime_version = code["__version__"]
    if not isinstance(version, str) or not isinstance(runtime_version, str):
        msg = "The package and runtime versions must be strings"
        raise SystemExit(msg)

    tag = os.environ["RELEASE_TAG"]
    if tag != f"v{version}" or runtime_version != version:
        msg_0 = (
            f"Tag {tag!r}, package version {version!r}, and runtime version "
            f"{runtime_version!r} must match (with v only in the tag)"
        )
        raise SystemExit(
            msg_0,
        )

    number = r"(?:0|[1-9][0-9]*)"
    match = re.fullmatch(
        rf"{number}\.{number}\.{number}((?:a|b|rc){number})?",
        version,
    )
    if match is None:
        msg_1 = "Use a vX.Y.Z tag or a PEP 440 prerelease such as vX.Y.Zrc1"
        raise SystemExit(msg_1)

    prerelease = "true" if match.lastindex is not None else "false"
    output = os.environ["GITHUB_OUTPUT"]
    with Path(output).open("a", encoding="utf-8") as output:
        print(f"prerelease={prerelease}", file=output)


if __name__ == "__main__":
    main()
