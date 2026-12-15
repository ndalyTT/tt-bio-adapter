# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""The tt that started this command, and everything only it knows.

`tt bio` is a thin command in tt-cli: it starts this package and stays out of the
way. Three things remain tt's, because they are about the whole machine and not
about tt-bio:

* **which chips a container holds** -- tt tracks served models through the devices
  their containers mount, and tt-bio cannot see that;
* **the tt-bio install** -- the pin, the environment under tt's tool directory and
  the record of what is installed are tt's (`tools/supplement.toml`, its registry);
* **the notebook launcher** -- `tt launch jupyter` and `tt bio start` open a
  notebook the same way, with the same port, token and `ssh -L` handling.

They are reached through one interface, written down in the README:

* `TT_BIO_ADAPTER_HOST`, a JSON document tt sets when it starts this command: how to
  call tt back, what it found on the chips, and where tt-bio is;
* three hidden tt commands for what has to be asked or done later:
  `tt host chips`, `tt host tool tt-bio [--ensure|--install]`, `tt host notebook`.

Nothing of tt-cli that holds state is imported here. Without `TT_BIO_ADAPTER_HOST`
this is `tt-bio-adapter` run by itself (`Standalone`): tt-bio is whichever one is on
PATH, and no chip is kept off a served model, because nobody is there to ask.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NoReturn

from tenstorrent.errors import ExitCode, TTError

ENV = "TT_BIO_ADAPTER_HOST"
# Where this command leaves the reason slug of a failure for tt's usage statistics.
RESULT_ENV = "TT_BIO_ADAPTER_RESULT"
VERSION = 1

TOOL = "tt-bio"
# The tt-bio release this package's chip flags, failure patterns and help handling
# were checked against. tt's pin (`[tools.tt-bio]` in supplement.toml) should match.
CHECKED_TT_BIO = "0.49.0"


@dataclass(frozen=True)
class Chips:
    """What tt found out about who holds the chips.

    `free` is None when that could not be determined, and `problem` then says why:
    "no_chips", "no_runtime", "denied", "unreachable", "failed" (with the runtime's
    own words in `said`), or "no_host" when there is no tt to ask.
    """

    present: list[int] = field(default_factory=list)
    free: list[int] | None = None
    leased: frozenset[int] = frozenset()
    problem: str | None = None
    runtime: str | None = None
    said: str | None = None

    @classmethod
    def from_doc(cls, doc: dict) -> "Chips":
        free = doc.get("free")
        return cls(
            present=[int(c) for c in doc.get("present") or []],
            free=None if free is None else [int(c) for c in free],
            leased=frozenset(int(c) for c in doc.get("leased") or []),
            problem=doc.get("problem"),
            runtime=doc.get("runtime"),
            said=doc.get("said"),
        )


def error_from(doc: dict) -> TTError:
    """A TTError tt raised, as `TTError.to_dict()["error"]` carried it here."""
    try:
        code = ExitCode(int(doc.get("exit_code", ExitCode.ERROR)))
    except ValueError:
        code = ExitCode.ERROR
    return TTError(
        str(doc.get("what") or "tt reported an error."),
        why=doc.get("why"),
        next_step=doc.get("next_step"),
        exit_code=code,
        details=doc.get("details") or {},
        reason=doc.get("reason"),
    )


class Standalone:
    """No tt: `tt-bio-adapter` installed and run by itself."""

    hosted = False
    offline = False

    # The output flags of this command (`--json`, `--quiet`, ...), for a tt that is
    # called back, so that what it prints is in the same mode. Set by the context.
    output_flags = staticmethod(lambda: [])

    # -- chips ------------------------------------------------------------------------
    def chips(self, *, fresh: bool = False) -> Chips:
        # The device nodes can be listed without tt. Which chips a container
        # holds cannot be known, so nothing is reported free and no run is
        # constrained: tt-bio behaves as it does when run by hand.
        try:
            root = Path(os.environ.get("TT_DEVICE_ROOT") or "/dev/tenstorrent")
            present = sorted(int(p.name) for p in root.iterdir() if p.name.isdigit())
        except OSError:
            present = []
        if not present:
            return Chips(problem="no_chips")
        return Chips(present=present, problem="no_host")

    # -- tt-bio -----------------------------------------------------------------------
    def tool(self) -> dict:
        found = os.environ.get("TT_TOOL_BIN_TT_BIO") or shutil.which(TOOL)
        if found:
            return {"name": TOOL, "path": found, "source": "env", "pinned": CHECKED_TT_BIO,
                    "behind": None, "error": None}
        missing = TTError(
            f"Required tool {TOOL!r} is not installed.",
            why="tt-bio-adapter is running without tt, so it looks for tt-bio on PATH "
            "(or at $TT_TOOL_BIN_TT_BIO) and installs nothing itself.",
            next_step=f"`uv tool install 'tt-bio[tenstorrent]=={CHECKED_TT_BIO}'` installs "
            "it. Through `tt bio`, tt installs and pins it for you.",
            exit_code=ExitCode.TOOL_MISSING,
            reason="tool.missing.tt_bio",
            details={"tool": TOOL},
        )
        return {"name": TOOL, "path": None, "source": None, "pinned": CHECKED_TT_BIO,
                "behind": None, "error": missing.to_dict()["error"]}

    def ensure(self) -> dict:
        return self.tool()

    def install(self) -> dict:
        return self.tool()

    # -- the notebook -----------------------------------------------------------------
    def open_notebook(self, argv: list[str], env: dict[str, str]) -> NoReturn:
        raise TTError(
            "Opening the notebook needs tt.",
            why="The notebook server is started by tt's own launcher (the one behind "
            "`tt launch jupyter`), and tt-bio-adapter is running without tt.",
            next_step="Run `tt bio start`.",
            exit_code=ExitCode.UNSUPPORTED,
            reason="bio.start.no_host",
        )


class Tt(Standalone):
    """The tt that set `TT_BIO_ADAPTER_HOST`."""

    hosted = True

    def __init__(self, doc: dict) -> None:
        self._tt = [str(part) for part in doc["tt"]]
        self.offline = bool(doc.get("offline"))
        self._chips = Chips.from_doc(doc.get("chips") or {})
        self._tool = dict(doc.get("tool") or {})

    def _ask(self, *args: str) -> dict:
        """Run a `tt host` command and read the JSON document it prints.

        Its progress (an install, say) is tt's own and goes straight to the
        terminal on stderr. An error comes back in the document rather than on
        the screen, so that it is rendered once, here, in this command's mode.
        """
        argv = [*self._tt, *self.output_flags(), "host", *args]
        try:
            asked = subprocess.run(argv, stdout=subprocess.PIPE, text=True, check=False)
        except OSError as exc:
            raise TTError(
                "tt could not be called back.",
                why=f"{argv[0]}: {exc}",
                next_step="Run the `tt bio` command again.",
                exit_code=ExitCode.ERROR,
                reason="bio.host.unreachable",
            ) from exc
        try:
            doc = json.loads(asked.stdout)
        except ValueError:
            doc = None
        if not isinstance(doc, dict):
            raise TTError(
                f"`tt host {args[0]}` did not answer.",
                why=f"It exited with status {asked.returncode} and printed no document.",
                next_step="`tt --version` shows which tt this is; `tt bio` needs one "
                "that has the `tt host` commands.",
                exit_code=ExitCode.ERROR,
                reason="bio.host.no_answer",
            )
        return doc

    def chips(self, *, fresh: bool = False) -> Chips:
        if fresh:
            self._chips = Chips.from_doc(self._ask("chips"))
        return self._chips

    def tool(self) -> dict:
        return self._tool

    def _tool_step(self, action: str) -> dict:
        args = ["tool", TOOL, action]
        if self.offline:
            args.append("--offline")
        self._tool = self._ask(*args)
        return self._tool

    def ensure(self) -> dict:
        return self._tool_step("--ensure")

    def install(self) -> dict:
        return self._tool_step("--install")

    def open_notebook(self, argv: list[str], env: dict[str, str]) -> NoReturn:
        full = [*self._tt, *self.output_flags(), "host", "notebook", *argv]
        os.execvpe(full[0], full, env)
        raise AssertionError("exec returned")  # pragma: no cover


def from_environ(environ: dict[str, str] | None = None) -> Standalone:
    environ = os.environ if environ is None else environ
    raw = environ.get(ENV)
    if not raw:
        return Standalone()
    try:
        doc = json.loads(raw)
        if not isinstance(doc, dict) or int(doc.get("version", 0)) != VERSION:
            raise ValueError("version")
        return Tt(doc)
    except (ValueError, KeyError, TypeError) as exc:
        raise TTError(
            f"{ENV} is not a document this tt-bio-adapter understands.",
            why=f"It needs version {VERSION} of the interface ({exc}).",
            next_step="tt and tt-bio-adapter are out of step: `tt update` brings them "
            "back together.",
            exit_code=ExitCode.CONFIG,
            reason="bio.host.bad_document",
        ) from None


_current: Standalone | None = None


def current() -> Standalone:
    global _current
    if _current is None:
        _current = from_environ()
    return _current


def use(host: Standalone | None) -> None:
    """Set the host for this process (tests, and `main`)."""
    global _current
    _current = host


class Tools:
    """tt's tool registry, as much of it as `tt bio` used, answered by the host.

    Shaped like `tenstorrent.tools.registry.ToolRegistry` so the code that moved
    here from tt-cli reads as it did there.
    """

    @dataclass(frozen=True)
    class _Spec:
        name: str
        golden_version: str | None

    @dataclass(frozen=True)
    class _Installed:
        path: Path

    def _path(self, doc: dict) -> Path:
        if doc.get("error"):
            raise error_from(doc["error"])
        return Path(doc["path"])

    def spec(self, name: str) -> "Tools._Spec":
        return self._Spec(name, current().tool().get("pinned"))

    def resolve(self, name: str) -> Path:
        return self._path(current().tool())

    def ensure(self, name: str, *, offline: bool = False) -> Path:
        return self._path(current().ensure())

    def install(self, spec: Any, *, offline: bool = False) -> "Tools._Installed":
        return self._Installed(self._path(current().install()))

    def behind_pin(self, name: str) -> tuple[str, str] | None:
        behind = current().tool().get("behind")
        return (str(behind[0]), str(behind[1])) if behind else None
