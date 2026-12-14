# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""What a command here needs, hung on `ctx.obj` by the root callback.

The same shape as tt-cli's `AppContext`, so the commands read as they did in
tt-cli, built from tt-cli's own toolkit: its paths, its output manager and its
runner. That is what keeps a message printed here looking like one printed by tt.
What tt-cli's context got from its registry and its chip module comes from the
host instead (`host.py`).
"""

from __future__ import annotations

import functools
import json
import os
from dataclasses import dataclass, field
from typing import Callable, TypeVar

import typer
from tenstorrent.config.paths import Paths, get_paths
from tenstorrent.errors import TTError, render_error
from tenstorrent.output import OutputManager
from tenstorrent.tools.runner import Runner

from . import host

F = TypeVar("F", bound=Callable)


@dataclass
class AppContext:
    paths: Paths
    output: OutputManager
    offline: bool = False
    registry: host.Tools = field(default_factory=host.Tools)
    _runner: Runner | None = None

    @property
    def host(self) -> host.Standalone:
        return host.current()

    @property
    def runner(self) -> Runner:
        if self._runner is None:
            # release_ui first, as tt does before it hands the terminal over: a
            # spinner thread left running would paint over the child's display.
            self._runner = Runner(before_exec=self.output.release_ui, log_dir=self.paths.logs_dir)
        return self._runner

    @classmethod
    def create(
        cls,
        *,
        json_mode: bool = False,
        quiet: bool = False,
        verbose: bool = False,
        no_color: bool = False,
        offline: bool = False,
        no_pager: bool = False,
    ) -> "AppContext":
        output = OutputManager(
            json_mode=json_mode, quiet=quiet, verbose=verbose, no_color=no_color, no_pager=no_pager
        )
        # Read when tt is called back, not now: a command sets `--json` and the rest
        # from its own options after this context exists.
        host.current().output_flags = lambda: output_flags(output)
        return cls(paths=get_paths(), output=output, offline=offline or host.current().offline)


def get_app_context(ctx: typer.Context) -> AppContext:
    root = ctx.find_root()
    if not isinstance(root.obj, AppContext):
        root.obj = AppContext.create()
    return root.obj


def output_flags(output: OutputManager) -> list[str]:
    """This command's output mode as tt's own global flags, for a tt called back."""
    flags = []
    if output.json_mode:
        flags.append("--json")
    if output.quiet:
        flags.append("--quiet")
    if output.verbose:
        flags.append("--verbose")
    if output.no_color:
        flags.append("--no-color")
    return flags


def report(err: TTError) -> None:
    """Leave the failure's reason slug where tt asked for it (`host.RESULT_ENV`).

    tt counts a failed command by its exit code and this slug, never by its text.
    The slug is this package's, so it has to be handed back."""
    path = os.environ.get(host.RESULT_ENV)
    if not path:
        return
    try:
        with open(path, "w", encoding="utf-8") as out:
            json.dump({"reason": err.reason, "exit_code": int(err.exit_code)}, out)
    except OSError:
        pass


def handle_tt_errors(fn: F) -> F:
    """Render a TTError the way tt does and exit with its code.

    tt-cli's decorator of the same name also counts the command and checks for an
    update. Those stay with tt, which is this command's parent and does both when
    it returns."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        # Duck-typed, as tt's own is: the context class differs across click and
        # typer versions, so `isinstance(value, typer.Context)` cannot be trusted.
        ctx = next(
            (v for v in (*args, *kwargs.values()) if callable(getattr(v, "find_root", None))),
            None,
        )
        try:
            return fn(*args, **kwargs)
        except TTError as err:
            output = get_app_context(ctx).output if ctx is not None else OutputManager()
            render_error(err, output)
            report(err)
            raise typer.Exit(int(err.exit_code)) from err

    return wrapper  # type: ignore[return-value]
