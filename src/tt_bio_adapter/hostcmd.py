# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""`tt-bio-adapter host ...`: what tt asks this package, as opposed to what a person does.

Hidden, and not reachable through `tt bio` (tt's own `bio` group lists the
commands it passes on, and `host` is not one of them). tt calls these from
`tt model` and `tt serve` and after `tt update`; the README has the contract.

    host models [--no-disk]        the tt-bio models, as catalogue rows (JSON)
    host served [--no-probe]       the running controllers, as `tt model ps` rows (JSON)
    host model <verb> <name>       do `tt model <verb>` / `tt serve` for a tt-bio model
    host after-update              put the compiler in place after tt installed tt-bio
"""

from __future__ import annotations

import json

import typer
from tenstorrent.errors import ExitCode, TTError

from .context import get_app_context, handle_tt_errors

host_app = typer.Typer(help="For tt, not for people: see the README.", no_args_is_help=True)


@host_app.command("models")
def models(
    no_disk: bool = typer.Option(
        False, "--no-disk", help="Leave out what is on disk (the copy tt-cli checks in)."
    ),
) -> None:
    from . import catalogue

    sizes = None if no_disk else catalogue.on_disk()
    typer.echo(json.dumps(catalogue.listing(on_disk_sizes=sizes), indent=1))


@host_app.command("served")
def served(
    ctx: typer.Context,
    no_probe: bool = typer.Option(False, "--no-probe", help="Do not ask each for its health."),
) -> None:
    from . import serving

    rows = serving.served_rows(get_app_context(ctx).paths, probe=not no_probe)
    typer.echo(json.dumps({"version": 1, "rows": rows}, indent=1))


@host_app.command("model")
@handle_tt_errors
def model(
    ctx: typer.Context,
    verb: str = typer.Argument(..., help="pull, stop, logs, rm, serve, bundle-only, not-openai."),
    name: str = typer.Argument(..., help="The model, as `tt model list` names it."),
    options: str = typer.Option("{}", "--options", help="The command's options, as JSON."),
) -> None:
    from . import models as verbs

    run = verbs.VERBS.get(verb)
    try:
        given = json.loads(options)
        if not isinstance(given, dict):
            raise ValueError("not an object")
    except ValueError as exc:
        raise TTError(
            "`--options` is not a JSON object.",
            why=str(exc),
            exit_code=ExitCode.USAGE,
            reason="bio.host.bad_options",
        ) from None
    if run is None:
        raise TTError(
            f"tt-bio-adapter has no `{verb}` for a model.",
            why="tt asked for something this version of tt-bio-adapter does not do.",
            next_step="tt and tt-bio-adapter are out of step: `tt update` brings them "
            "back together.",
            exit_code=ExitCode.UNSUPPORTED,
            reason="bio.host.unknown_verb",
        )
    run(get_app_context(ctx), name, given)


@host_app.command("after-update")
@handle_tt_errors
def after_update(ctx: typer.Context) -> None:
    from . import models as verbs

    verbs.after_update(get_app_context(ctx))


_registered = False


def register(app: typer.Typer) -> None:
    global _registered
    if not _registered:
        app.add_typer(host_app, name="host", hidden=True)
        _registered = True
