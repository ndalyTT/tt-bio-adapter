# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""What `tt model` and `tt serve` do for a tt-bio model.

In tt-cli these were branches inside `commands/model.py` and `commands/serve.py`.
tt now knows only that a model belongs to tt-bio, and hands the command over:

    tt-bio-adapter host model <verb> <name> --options '<json>'

with the options the user gave it, already parsed. Each verb here does what the
branch it replaces did, and says what it said: `pull`, `stop`, `logs`, `rm`,
`serve`, `bundle-only` (a `tt model` command that only exists for tt-model
bundles) and `not-openai` (a client asked for an OpenAI endpoint and only tt-bio
controllers are up).
"""

from __future__ import annotations

import shlex
import time
from pathlib import Path

import typer
from rich.console import Group
from rich.table import Table
from rich.text import Text
from tenstorrent.errors import ExitCode, TTError

from . import catalogue, serving
from . import cli as bio_cmd
from .context import AppContext
from .wording import as_tt

# The phases of `tt serve`, as tt-cli's `commands/serve.py` names them. A tt-bio
# model is served under the same three headings as any other.
START_PHASE = "Start"
PHASES = ["Checks", "Prepare", START_PHASE]


def _applies(flags: list[str]) -> str:
    return "only applies" if len(flags) == 1 else "only apply"


def _model(name: str) -> catalogue.BioModel:
    model = catalogue.BY_NAME.get(name)
    if model is None:
        raise TTError(
            f"{name} is not a tt-bio model this tt-bio-adapter knows.",
            why="tt's list of tt-bio models and this package's are out of step.",
            next_step="`tt update` brings them back together.",
            exit_code=ExitCode.CONFIG,
            reason="bio.model.unknown",
        )
    return model


# -- tt model pull ------------------------------------------------------------------------
def pull(appctx: AppContext, name: str, options: dict) -> None:
    model = _model(name)
    bundle_flags = list(options.get("bundle_flags") or [])
    if bundle_flags:
        raise TTError(
            f"{' and '.join(bundle_flags)} {_applies(bundle_flags)} to a tt-model "
            f"bundle; {name} is a tt-bio model.",
            why="tt-bio fetches and verifies each artifact itself: there is no "
            "bundle to reinstall, and no bundle to install without them.",
            next_step=f"`tt model pull {name}` (re-downloads only what is missing).",
            exit_code=ExitCode.USAGE,
        )
    if options.get("weights_only"):
        raise TTError(
            f"--weights-only does not apply to {name}.",
            why="It means a plain HuggingFace snapshot, and two of these "
            "models keep their checkpoints outside the HuggingFace cache: a "
            "snapshot would put them where tt-bio does not look.",
            next_step=f"`tt model pull {name}` fetches them the way tt-bio reads them.",
            exit_code=ExitCode.USAGE,
        )
    # tt-bio's own downloader, not a Hugging Face snapshot — see
    # `cli.download_weights` for why that distinction matters.
    if options.get("offline") or appctx.offline:
        raise TTError(
            f"Fetching {name}'s weights needs the network.",
            why="tt-bio downloads and verifies each artifact itself; there is "
            "no local-only mode to fall back on.",
            next_step="Drop --offline. `tt bio weights` says what is already "
            "on disk, if tt-bio is installed here.",
            exit_code=ExitCode.OFFLINE,
        )
    bio_cmd.download_weights(appctx, name)
    # Every other path through `tt model pull` emits; without this one `--json`
    # returns an empty stdout, and tt-bio's own table is all a caller gets.
    appctx.output.emit(
        {
            "name": name,
            "hf_repo": model.hf_repo,
            "path": str(catalogue.cache_root()),
            "pulled_by": "tt-bio",
        },
        renderer=lambda d: f"{d['name']} ready — fetched by `tt bio weights`.",
    )


# -- tt model stop ------------------------------------------------------------------------
def stop(appctx: AppContext, name: str, options: dict) -> None:
    """Stop the controller `tt serve <model>` started, and only that one: another
    tt-bio model served beside it has its own."""
    if options.get("profile") is not None:
        raise TTError(
            f"--profile does not apply to {name}, a tt-bio model.",
            why="Profiles belong to tt-model bundles. A served tt-bio "
            "model is one tt-bio controller, so there is only one "
            "thing to stop.",
            next_step=f"Drop --profile: `tt model stop {name}`.",
            exit_code=ExitCode.USAGE,
        )
    controller = serving.running(appctx.paths, name)
    if controller is None:
        others = [c.model for c in serving.all_running(appctx.paths)]
        appctx.output.emit(
            {"model": name, "stopped": [], "still_served": others},
            renderer=lambda d: f"Nothing running for {d['model']}."
            + (
                f" Still served by tt-bio: {', '.join(d['still_served'])}."
                if d["still_served"]
                else ""
            ),
        )
        return
    dropped = serving.jobs_running(controller.url)
    serving.stop(appctx.paths, controller)
    appctx.output.emit(
        {
            "model": name,
            "stopped": [{"id": str(controller.pid), "name": "tt-bio controller"}],
            "port": controller.port,
            "chips": controller.chips,
            "jobs_dropped": dropped,
        },
        renderer=lambda d: f"Stopped {d['model']}: tt-bio's controller on port {d['port']}"
        + (
            f"; chip{'s' if len(d['chips']) != 1 else ''} "
            f"{', '.join(str(c) for c in d['chips'])} "
            f"{'are' if len(d['chips']) != 1 else 'is'} free."
            if d["chips"]
            else "."
        )
        + (
            f" {d['jobs_dropped']} job(s) were on a chip and did not finish."
            if d["jobs_dropped"]
            else ""
        ),
    )


# -- tt model logs ------------------------------------------------------------------------
def logs(appctx: AppContext, name: str, options: dict) -> None:
    """tt-bio's controller writes to a file tt opened for it: print that."""
    follow, tail = bool(options.get("follow")), options.get("tail")
    for flag, value in (("--since", options.get("since")), ("--profile", options.get("profile"))):
        if value is not None:
            raise TTError(
                f"{flag} does not apply to a tt-bio model.",
                why="Its server is tt-bio's controller, a host process whose output "
                "is one plain file: no container to ask for a time range, and no "
                "profiles.",
                next_step=f"Drop {flag}; --tail and --follow work.",
                exit_code=ExitCode.USAGE,
            )
    controller = serving.running(appctx.paths, name)
    path = Path(controller.log) if controller else serving.last_log(appctx.paths, name)
    if path is None or not path.is_file():
        raise TTError(
            f"No log for {name}.",
            why="It is not being served, and no earlier serve of it has left a log "
            "behind.",
            next_step=f"`tt serve {name}` starts it.",
            exit_code=ExitCode.ERROR,
        )
    if controller is None:
        # Said on stderr, so the log itself is still all that is on stdout.
        appctx.output.status(
            f"{name} is not being served; this is what its last run wrote. "
            f"`tt serve {name}` starts it."
        )
    with open(path, errors="replace") as log:
        lines = log.read().splitlines()
        for line in lines[-tail:] if tail else lines:
            typer.echo(_as_served(line, name))
        while follow:
            line = log.readline()
            if line:
                typer.echo(_as_served(line.rstrip("\n"), name))
            elif controller is None or serving.running(appctx.paths, name) is None:
                return
            else:
                time.sleep(0.5)


# The controller opens its log with how to use it from a shell that has `tt-bio`
# and a terminal it runs in. Under `tt serve` there is neither.
_STOP_LINE = "Ctrl-C to stop."


def _as_served(line: str, name: str) -> str:
    """A line of the controller's log as it reads for a model `tt serve` started:
    tt-bio's command lines as the `tt bio` ones, and how to stop it as tt's."""
    if line.strip() == _STOP_LINE:
        return line.replace(_STOP_LINE, f"`tt model stop {name}` stops it.")
    return as_tt(line, bio_cmd._NAMED)


# -- tt model rm --------------------------------------------------------------------------
def rm(appctx: AppContext, name: str, options: dict) -> None:
    """Nothing of a tt-bio model is tt's to remove. There is no container, image or
    volume, and its weights are in tt-bio's cache, shared between its models (the
    chemical-component dictionary, a language model two of them read with), so
    deleting one model's Hugging Face repo here would break another."""
    if options.get("include_weights"):
        raise TTError(
            f"`tt model rm --include-weights` does not remove {name}'s weights.",
            why="It is a tt-bio model. tt-bio keeps its weights in its own cache, and "
            "several models share files there, so tt-bio is what knows which are "
            "safe to delete.",
            next_step="`tt bio weights` lists what is on disk, and `tt bio weights "
            f"--prune {name}` removes this model's (it asks first).",
            exit_code=ExitCode.UNSUPPORTED,
            reason="model.rm.bio_weights",
        )
    appctx.output.emit(
        {"model": name, "artifacts": [], "weights_managed_by": "tt-bio"},
        renderer=lambda d: f"Nothing to remove for {d['model']}: a tt-bio model has no "
        "container, image or volume. Its weights are tt-bio's to manage — "
        f"`tt bio weights` lists them, `tt bio weights --prune {d['model']}` removes "
        "this model's.",
    )


# -- commands that are not for a tt-bio model ---------------------------------------------
def bundle_only(appctx: AppContext, name: str, options: dict) -> None:
    """A `tt model` command that only exists for tt-model bundles."""
    verb = options.get("verb") or "this command"
    raise TTError(
        f"`tt model {verb}` applies to tt-model bundles; {name} is a tt-bio model.",
        why="A tt-bio model has no bundle manifest: it is run by the tt-bio "
        "tool, and served by tt-bio's controller.",
        next_step=f"`tt model info {name}` shows where it runs and the "
        f"command that runs it; `tt serve {name} --device <board>` sizes "
        "the server, which is what a profile would have chosen.",
        exit_code=ExitCode.USAGE,
    )


def not_openai(appctx: AppContext, name: str, options: dict) -> None:
    """A client wants an OpenAI endpoint and the only servers are controllers."""
    controllers = serving.all_running(appctx.paths)
    if not controllers:
        return
    raise serving.not_openai_error(
        controllers, str(options.get("what") or ""), wanted=str(options.get("wanted") or "")
    )


# -- tt serve -----------------------------------------------------------------------------
# What `tt serve <bio model>` will not take from the caller, because tt sets it.
_OWN_FLAGS = ("--port", "--no-local-workers")

# tt-bio's two ways to say which chips a controller serves on.
_CHIP_FLAGS = ("--device_ids", "--num_devices")


def _chip_count(name: str, device: str, sized: int | None) -> int:
    """How many chips `--device <config>` asks for, read the way the other serving
    paths read it: a one-chip configuration is one chip, tt's choice of which;
    anything else is the board it names. `sized` is tt's reading of the name (it
    owns the table of boards); None is a name with no chip count in it (t3k),
    which is the whole machine.

    A tt-bio model has no per-board specification to look up, so the configuration
    is only a size here. It is still checked against the boards the model runs on
    and against this machine, so a typo or another machine's board is refused.
    """
    from . import chips

    if device not in catalogue.DEVICES:
        raise TTError(
            f"{name} does not run on {device}.",
            why=f"tt-bio runs it on {', '.join(catalogue.DEVICES)}.",
            next_step=f"Drop --device to serve on one free chip, or pick the chips "
            f"with `tt serve {name} -- --device_ids 0,1`.",
            exit_code=ExitCode.USAGE,
            reason="serve.bio.device_unknown",
        )
    present = len(chips.all_ids())
    count = present if sized is None else sized
    if present and count > present:
        raise TTError(
            f"--device {device} is {count} chips, and this machine has {present}.",
            next_step=f"Drop --device to serve on one free chip, or pick the chips "
            f"with `tt serve {name} -- --device_ids 0,1`.",
            exit_code=ExitCode.USAGE,
            reason="serve.bio.device_too_big",
        )
    return count


def _enough_free(appctx: AppContext, name: str, device: str, wanted: int) -> None:
    """Refuse a configuration there are not enough free chips for. Left to the
    grant, a count above what is free becomes what is free, which is right for a
    run and wrong for a server someone asked to be a particular size."""
    free = bio_cmd._check_chips(appctx).free
    if free is None or len(free) >= wanted:
        return
    raise TTError(
        f"--device {device} needs {wanted} chip{'s' if wanted != 1 else ''}, and "
        f"{len(free) or 'none'} {'is' if len(free) == 1 else 'are'} free.",
        why="The others are held by a served model or a tt-bio run.",
        next_step="`tt model ps` shows what is running, and `tt bio status` which "
        "chips are free."
        + (
            f" Or serve on what is free: `tt serve {name} -- --device_ids "
            f"{','.join(map(str, free))}`."
            if free
            else ""
        ),
        exit_code=ExitCode.TOOL_FAILED,
        reason="serve.bio.device_not_free",
        details={"wanted": wanted, "free": free},
    )


def _granted(env: dict[str, str]) -> list[int]:
    """The chips in a grant (`TT_BIO_LEASE_CARDS=0,1`), or none when tt made none."""
    return [int(c) for c in env.get(bio_cmd.GRANT_ENV, "").split(",") if c.strip().isdigit()]


def _refuse_unserved(name: str, options: dict) -> catalogue.BioModel:
    """What tt-cli's `_resolve_backend` said for a tt-bio model, before any of the
    serving flags are read: no flag changes the answer."""
    runs = catalogue.BY_NAME.get(name)
    if runs is None or not catalogue.served(runs):
        how = f"\n  {runs.command}" if runs else f"\n  tt bio predict <input> --model {name}"
        raise TTError(
            f"{name} is not a served model.",
            why="`tt serve` starts tt-bio's controller for a tt-bio model, and it "
            "does not run this one. "
            + (catalogue.why_not_served(runs) if runs else "It runs as a command instead."),
            next_step=f"Run it with:{how}\n"
            f"`tt model info {name}` says what it does, and `tt bio example` "
            "writes an input to try it on.",
            exit_code=ExitCode.UNSUPPORTED,
            reason="serve.bio_model",
        )
    if options.get("backend") not in (None, "auto"):
        raise TTError(
            f"{name} is not served through {options['backend']}.",
            why="It is a tt-bio model: tt-bio's own controller serves it, on this "
            "host and not in a container.",
            next_step=f"Drop {options.get('backend_flag')}: `tt serve {name}`.",
            exit_code=ExitCode.UNSUPPORTED,
            reason="serve.bio_model.backend",
        )
    return runs


def _refuse_bundle_flags(name: str, serve_flags: list[str]) -> None:
    given = [f for f in serve_flags if f.startswith("--")]
    verb = "only applies" if len(given) == 1 else "only apply"
    why = (
        "They configure how a bundle is served. A tt-bio model is served by "
        "tt-bio's controller, which has no profiles, no Hub revision to refresh "
        "and no weights for tt to pre-fetch."
    )
    if given == ["--detach"]:
        why = (
            "It makes a bundle's serve return instead of following the boot. For "
            "a tt-bio model that is already what happens: `tt serve` returns as "
            "soon as the controller's workers are ready."
        )
    raise TTError(
        f"{' and '.join(given)} {verb} to a tt-model bundle; {name} is a tt-bio model.",
        why=why,
        next_step=f"Drop {'it' if len(given) == 1 else 'them'}: `tt serve "
        f"{name}`. `--device` sizes the server, and `tt serve {name} "
        "--dry-run` shows what would start.",
        exit_code=ExitCode.USAGE,
        reason="serve.bio.bundle_flag",
    )


def serve(appctx: AppContext, name: str, options: dict) -> None:
    """Start a tt-bio controller for a tt-bio model, or say it is already served.

    One controller per model served, on its own chips and port, so a second
    tt-bio model beside the first is a second row in `tt model ps` that stops by
    itself, as it is for any other model.

    The chips, the compiler and the refusals are `tt bio controller`'s own
    (`cli.py`): this is that command, detached, waited for and recorded, so that
    `tt model ps` and `tt model stop` know about it.
    """
    model = _refuse_unserved(name, options)
    if options.get("serve_flags"):
        _refuse_bundle_flags(name, list(options["serve_flags"]))
    workflow = options.get("workflow") or "server"
    device = options.get("device")
    port = options.get("port")
    offline = bool(options.get("offline")) or appctx.offline
    extra_args = list(options.get("extra_args") or [])
    dry_run = bool(options.get("dry_run"))

    if workflow != "server":
        raise TTError(
            f"--workflow {workflow} is not available for a tt-bio model.",
            why="benchmarks and evals are tt-inference-server workflows: they drive "
            "an OpenAI-compatible server, and a tt-bio model is served by tt-bio's "
            "controller, which is not one.",
            next_step=f"Drop --workflow to serve it: `tt serve {name}`. To time "
            f"or score the model itself, run its command: `{model.command}`.",
            exit_code=ExitCode.UNSUPPORTED,
        )
    wanted = None
    if device is not None:
        device = device.lower()
        wanted = _chip_count(name, device, options.get("device_chips"))
        named = next((f for f in _CHIP_FLAGS if bio_cmd._flag_value(extra_args, f)), None)
        if named:
            raise TTError(
                f"--device and {named} both say which chips to serve on.",
                why=f"--device {device} is a number of chips, which tt then picks from "
                f"the free ones; {named} is tt-bio's own way to say the same thing.",
                next_step="Pass one of them.",
                exit_code=ExitCode.USAGE,
            )
    if options.get("force"):
        # Not refused: it is harmless, and scripts pass it for every model.
        appctx.output.warn(
            "--force has nothing to override for a tt-bio model: tt records no "
            "board as failing for one."
        )
    for flag in _OWN_FLAGS:
        if any(arg == flag or arg.startswith(flag + "=") for arg in extra_args):
            raise TTError(
                f"{flag} is not passed through to tt-bio's controller.",
                why="tt sets the port from its own --port, and starts the workers "
                "itself so it can tell when the server is ready.",
                next_step=f"Use `tt serve {name} --port <n>`."
                if flag == "--port"
                else "Drop it.",
                exit_code=ExitCode.USAGE,
            )
    current = serving.running(appctx.paths, name)
    asked_port = port
    # tt-bio's default for the first, the next free one for a model served beside it.
    port = port or serving.free_port(appctx.paths)
    if wanted is None and not any(bio_cmd._flag_value(extra_args, f) for f in _CHIP_FLAGS):
        # One chip unless asked for more, which is where a catalogue model lands
        # on a multi-chip box too. `tt-bio controller` by itself takes every chip
        # on the machine; a server that does that by default leaves nothing for
        # the next `tt serve` on a shared box.
        wanted, defaulted = 1, True
    else:
        defaulted = False
    # What the caller typed for the controller, before tt adds a chip count to it.
    passed = list(extra_args)
    if wanted is not None:
        # A count in tt-bio's own spelling. `_grant` turns it into the first that
        # many free chips, by id, exactly as it does for `tt bio controller`.
        extra_args = [*extra_args, "--num_devices", str(wanted)]
    if dry_run:
        # A dry run is the one place tt asks tt-bio about the options, since it
        # starts nothing that could refuse them. It installs nothing either, so
        # a box without tt-bio yet gets a plan that says they were not checked.
        options_checked = None
        if passed:
            try:
                installed = appctx.registry.resolve(bio_cmd.TOOL)
            except TTError:
                installed = None
            options_checked = installed is not None
            if installed is not None:
                said = serving.dry_run_refusal(installed, passed)
                if said is not None:
                    raise serving.options_refused(
                        said, started=False, details={"options": passed}
                    )
        if current is not None:
            port = current.port
        url = f"http://{serving.HOST}:{port}"
        appctx.output.emit(
            {
                "model": name,
                "backend": serving.BACKEND,
                "url": url,
                "port": port,
                "running": current is not None,
                "device": device,
                "chip_count": wanted,
                "argv": ["tt-bio", "controller", "--port", str(port), *extra_args],
                "options_checked": options_checked,
                "submit": catalogue.submit_command(model, url),
            },
            renderer=_plan_renderer,
        )
        return
    if current is not None:
        # Served already: a second `tt serve` of it is a question about the
        # first, not a second server.
        if not defaulted or asked_port not in (None, current.port):
            # Asked for particular chips or a port, and not given them: say so,
            # rather than report a server as if it were the one described.
            appctx.output.warn(
                f"{name} is already served, and keeps the chips and port it "
                f"has. To change them: `tt model stop {name}`, then `tt serve` "
                "again."
            )
        _emit_served(appctx, model, current, already=True)
        return
    if serving.port_in_use(port):
        raise TTError(
            f"Port {port} is already in use.",
            why="Something else is listening there, so tt-bio's controller cannot.",
            next_step=f"Pick another: `tt serve {name} --port <n>`, or drop "
            "--port and tt takes the next free one. `tt model ps` shows what is "
            "serving where.",
            exit_code=ExitCode.ERROR,
            reason="serve.bio.port_in_use",
        )
    tool = appctx.host.tool()
    if tool.get("error") or tool.get("behind"):
        # tt-bio is about to be installed, by tt, which draws that itself. Done
        # before the phases below open, so the two displays do not share a row.
        appctx.registry.ensure(bio_cmd.TOOL, offline=offline)
    ui = appctx.output.ui
    ui.register_phases(PHASES)
    with ui.phase("Checks"):
        with ui.step("Resolving tt-bio"):
            binary = appctx.registry.ensure(bio_cmd.TOOL, offline=offline)
        with ui.step("Chips") as step:
            if device is not None:
                _enough_free(appctx, name, device, wanted)
            args, env = bio_cmd._grant(appctx, list(extra_args), command="controller")
            chips = _granted(env)
            step.detail(", ".join(str(c) for c in chips) if chips else "tt-bio decides")
    with ui.phase("Prepare"):
        bio_cmd._ready_compiler(appctx, binary)
    with ui.phase(START_PHASE):
        with ui.step("Starting tt-bio's controller") as step:
            controller = serving.start(
                binary,
                paths=appctx.paths,
                model=name,
                port=port,
                args=args,
                env=env,
                chips=chips,
                on_wait=lambda online, expected: step.detail(
                    f"{online} of {expected} workers ready"
                ),
            )
    _emit_served(appctx, model, controller, already=False)


def _emit_served(appctx: AppContext, model, controller, *, already: bool) -> None:
    payload = {
        "model": model.name,
        "backend": catalogue.BACKEND,
        "url": controller.url,
        "port": controller.port,
        "pid": controller.pid,
        "chips": controller.chips,
        "log": controller.log,
        "already_running": already,
        "submit": catalogue.submit_command(model, controller.url),
    }
    appctx.output.emit(payload, renderer=_served_renderer)


def _served_renderer(d: dict) -> str:
    on = f" on chip{'s' if len(d['chips']) != 1 else ''} " + ", ".join(
        str(c) for c in d["chips"]
    ) if d["chips"] else ""
    already = "already " if d["already_running"] else ""
    return (
        f"{d['model']} is {already}served by tt-bio's controller at {d['url']}{on}.\n"
        f"Send it work with:\n  {d['submit']}\n"
        "Each chip keeps the model it last ran loaded, so the next run of it skips "
        "the load.\n"
        f"`tt model ps` shows it, `tt model logs {d['model']}` its output, and "
        f"`tt model stop {d['model']}` stops it and frees the chips."
    )


def _plan_renderer(plan: dict) -> Group:
    """The tt-bio rows of `tt serve --dry-run`, in the table every dry run prints
    (tt-cli's `commands/serve.py`, `_plan_renderer`)."""
    table = Table(title=f"tt serve {plan['model']} — dry run", show_header=False)
    table.add_column("field", style="bold")
    # fold, not the default ellipsis: an image ref or a cache path is only useful
    # in full.
    table.add_column("value", overflow="fold")
    table.add_row("backend", "tt-bio controller (a host process, no container)")
    table.add_row(
        "endpoint",
        f"{plan['url']}" + ("  [dim](already running)[/dim]" if plan["running"] else ""),
    )
    table.add_row(
        "chips",
        f"{plan['chip_count']} free chip{'s' if plan['chip_count'] != 1 else ''}, "
        f"tt's choice  [dim](--device {plan['device']})[/dim]"
        if plan.get("device")
        else "one free chip, tt's choice  [dim](--device p300x2 for more, or "
        "`-- --device_ids 0,1` to name them)[/dim]"
        if plan.get("chip_count")
        else "[dim]named by the controller options below[/dim]",
    )
    if plan.get("options_checked") is not None:
        table.add_row(
            "controller options",
            "accepted by the installed tt-bio"
            if plan["options_checked"]
            else "not checked: tt-bio is not installed yet, and a dry run "
            "installs nothing. The first `tt serve` installs it, and reports "
            "an option the controller refuses.",
        )
    table.add_row("send it work", plan["submit"])
    # The command goes below the table, not in a cell: Rich truncates a long cell
    # with an ellipsis, and a command you cannot copy is worse than none.
    command = Text(" ".join(shlex.quote(a) for a in plan["argv"]), style="dim")
    return Group(table, Text("\ncommand:", style="bold"), command)


VERBS = {
    "pull": pull,
    "stop": stop,
    "logs": logs,
    "rm": rm,
    "serve": serve,
    "bundle-only": bundle_only,
    "not-openai": not_openai,
}


# -- tt update ----------------------------------------------------------------------------
def after_update(appctx: AppContext) -> None:
    """What tt-bio needs beyond its environment before it can run, after `tt update`
    installed it or found it at the pin.

    Its kernels build with the SFPI release its ttnn wheel names, and a pin that
    moved to another ttnn may name another one. Fetching it here is what lets the
    first fold after an update run without the network. It runs for a tt-bio that
    was already at the pin as well: the update is about to converge the system
    SFPI package, which such a tt-bio may have been compiling with until now, and
    this is the last moment tt is known to have a network.

    A failure is a warning, never a failed update: `tt bio` tries again before
    the next run and says what is wrong if it still cannot.
    """
    from rich.markup import escape

    from . import chips, compiler

    if not chips.all_ids():
        return  # no card on this machine, so nothing will be compiled
    try:
        binary = appctx.registry.resolve(bio_cmd.TOOL)
        if not compiler.managed(appctx.paths, binary):
            return  # someone's own tt-bio: theirs to set up, or to ask tt to
        compiler.ensure(
            appctx.paths, binary, ui=appctx.output.ui, offline=appctx.offline, ahead=True
        )
    except TTError as err:
        # The step's own words: it knows whether trying again can help.
        appctx.output.warn(
            escape(
                "tt-bio is installed, but tt's own copy of its compiler is not set "
                f"up. {compiler.in_a_line(err)} `tt bio` tries again before the next run."
            )
        )
    except (OSError, ValueError, RuntimeError) as exc:
        appctx.output.warn(
            escape(
                "tt-bio is installed, but tt could not look at its compiler "
                f"({exc}). `tt bio status` shows what a run would use."
            )
        )
