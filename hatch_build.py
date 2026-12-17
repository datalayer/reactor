# Copyright (c) 2026-Present Datalayer, Inc.
#
# BSD 3-Clause License

"""Build the page a bare ``reactor`` serves when a wheel or an sdist lacks it.

The page (``apps/base``) is an ``npm`` build whose output lives in the package,
under ``reactor/share``. A release builds it in a step of its own, and an sdist
carries it, so this only runs npm for a wheel built straight from a checkout.

An editable install is a development checkout: its page is built by
``make base-app``, when the developer wants it. ``REACTOR_SKIP_JS=1`` builds the
package without the page.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

ROOT = Path(__file__).parent
APP = ROOT / "apps" / "base"
PAGE = ROOT / "reactor" / "share" / "datalayer" / "reactor" / "apps" / "reactor" / "index.html"


class BasePageBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:  # noqa: ARG002
        if version == "editable" or os.environ.get("REACTOR_SKIP_JS") or PAGE.is_file():
            return
        npm = shutil.which("npm")
        if npm is None:
            raise RuntimeError(
                "The package needs its plugins page, and npm is not on PATH to build it. "
                "Run `make base-app` first, or set REACTOR_SKIP_JS=1 to build without it."
            )
        if not (APP / "node_modules").is_dir():
            subprocess.run([npm, "install", "--no-audit", "--no-fund"], cwd=APP, check=True)
        subprocess.run([npm, "run", "build"], cwd=APP, check=True)
        if not PAGE.is_file():
            raise RuntimeError(f"The plugins page was built but {PAGE} is not there.")
