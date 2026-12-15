# tt-bio-adapter

The implementation of `tt bio`, and of `tt model` and `tt serve` for the tt-bio
models. It was written inside [tt-cli](https://github.com/tenstorrent/tt-cli)
and moved here so that tt-cli carries only a thin command.

A user never types `tt-bio-adapter`. They type `tt bio predict target.yaml`; tt
installs this package the first time and runs it as that command.

tt-cli pins this package by commit sha in its `supplement.toml` and installs it
from this repository. It uses tt-cli as a library for output, errors, progress
and the run log, so tt installs itself beside it.

> **One line is still local.** The tests run `tt bio` through tt-cli's thin
> command, which is on a tt-cli branch that is not on GitHub yet, so the `dev`
> dependency group in `pyproject.toml` names that checkout by path. It becomes a
> git URL when the branch is pushed, and goes away when tt-cli releases it.

## Known issues

- **A fold of 32 residues or fewer can stall a Blackhole chip.** Seen with
  ESMFold2-Fast on a p300: the run hangs (tt-bio 0.49.0) or ends with a device
  timeout (0.58.2). The cause is below this package, in tt-metal's command
  dispatch; see [moritztng/tt-bio#43](https://github.com/moritztng/tt-bio/issues/43).
  Nothing here works around it.

## What is here

| | |
|---|---|
| `cli.py` | Every `tt bio` command: the chip grant, the notebook, status, help pages |
| `session.py`, `failures.py` | Running tt-bio as a child and explaining its failures |
| `compiler.py` | tt's own copy of the SFPI compiler tt-bio's kernels build with |
| `catalogue.py` | The tt-bio models as rows of `tt model list` |
| `serving.py`, `models.py` | `tt serve <model>` and `tt model stop/logs/rm/pull` for them |
| `example.py`, `notebook.py`, `help.py` | Example inputs, the starter notebook, help text |
| `host.py`, `chips.py`, `context.py` | What this package asks tt, and how |
| `hostcmd.py` | What tt asks this package |

It is checked against one tt-bio release (`host.CHECKED_TT_BIO`). tt-cli pins
tt-bio and this package next to each other in `supplement.toml`. Bump them
together.

## Install

tt does it, on the first `tt bio` command. By hand:

```
uv tool install /path/to/tt-bio-adapter        # the `tt-bio-adapter` command, in its own environment
uv pip install /path/to/tt-bio-adapter         # into an environment you already have
```

The environment is small (about 35 packages, no ttnn and no torch). tt-bio is
a separate tool that tt installs when a command first needs it.

This package uses tt-cli (`tenstorrent` on PyPI) as a library, for the output,
error and progress code, so that what it prints is tt's. When tt installs it,
tt puts its own code beside it (`uv tool install --with`), so the two cannot
drift apart.

## The interface between tt and this package

tt runs `tt-bio-adapter` as a child process, waits, and exits with its status.

### tt starts this package

```
tt-bio-adapter [--json] [--quiet] [--verbose] [--no-color] [--offline] [--no-pager] <command> [args as typed]
```

The leading flags are tt's own global flags, passed on. Two environment
variables go with it:

`TT_BIO_ADAPTER_HOST`: one JSON document, what tt knew when it started the command.

```json
{
  "version": 1,
  "tt": ["/path/to/python", "-m", "tenstorrent"],
  "offline": false,
  "chips": {
    "present": [0, 1, 2, 3],
    "free": [0, 1, 2, 3],
    "leased": [],
    "problem": null,
    "runtime": "docker",
    "said": null
  },
  "tool": {
    "name": "tt-bio",
    "path": "/home/me/.local/share/tenstorrent/bin/tt-bio",
    "source": "installed",
    "pinned": "0.49.0",
    "behind": null,
    "error": null
  }
}
```

- `chips.free` is `null` when tt could not ask the container runtime.
  `problem` then says why (`no_runtime`, `no_chips`, or the runtime's own
  failure, with `said` holding what it printed).
- `tool.error` is set instead of `path` when tt-bio is not installed. It has
  the shape of tt's JSON errors (`what`, `why`, `next_step`, `exit_code`,
  `reason`).

`TT_BIO_ADAPTER_RESULT`: a file path. When a command fails with an error of this
package's, it writes `{"reason": "<slug>", "exit_code": <n>}` there. tt uses
the slug in its usage statistics and nothing else. The error itself has
already been printed here.

The exit status is one of tt's documented exit codes (`tenstorrent.errors.ExitCode`).

### This package asks tt

For what has to be asked or done after the command started, it runs the `tt`
in the host document:

| | |
|---|---|
| `tt host chips` | The `chips` object above, as of now |
| `tt host tool tt-bio` | The `tool` object above, as of now |
| `tt host tool tt-bio --ensure` | Install tt-bio at the pin if it is missing or behind, then answer |
| `tt host tool tt-bio --install` | Install it at the pin again, then answer |
| `tt host notebook --jupyter EXE --dir DIR [--notebook N] [--port P] [--no-browser] [--note TEXT]` | Start JupyterLab the way `tt launch jupyter` does |

The first four always print one JSON document and exit 0. A failure is the
document's `error`. Install progress goes to stderr.

### tt asks this package

Hidden commands, for tt:

| | |
|---|---|
| `tt-bio-adapter host models [--no-disk]` | The tt-bio models as catalogue rows, with which weights are on disk |
| `tt-bio-adapter host served [--no-probe]` | The running controllers, as `tt model ps` rows |
| `tt-bio-adapter host model <verb> <name> --options JSON` | Do `tt serve` or `tt model <verb>` for a tt-bio model |
| `tt-bio-adapter host after-update` | Put the compiler in place after `tt update` touched tt-bio |

The verbs are `serve`, `pull`, `stop`, `logs`, `rm`, `bundle-only` and
`not-openai`. `--options` carries what the user gave tt for that command.

`host models --no-disk` is also the source of `modelhub/bio_models.json` in
tt-cli, the copy tt lists from on a machine where this package is not
installed. A test here fails when the two differ.

## Without tt

`tt-bio-adapter status` works on its own, and so do `example` and the help pages.
With no host document:

- tt-bio is taken from `TT_TOOL_BIN_TT_BIO` or `PATH`, and is never installed.
- Nothing checks who holds the chips. Status says so.
- `start` is not available: the notebook is opened by tt.
- Messages still say `tt bio`, since that is the command people have.

## Tests

```
uv sync
uv run pytest -q
```

The CLI tests run `tt bio`, `tt model` and `tt serve` through tt's real app,
as they did when this code was in tt-cli. `tests/conftest.py` replaces the
child process with a call in the same process, so the command line and the
host document are still the ones tt builds. That needs the tt-cli branch that
has the thin command, which the `dev` dependency group in `pyproject.toml`
names by path. uv builds it once, so after a change in that worktree run
`uv sync --reinstall-package tenstorrent`.

Nothing in the suite needs a card, tt-bio or the network: `tests/fakes/bin/tt-bio`
stands in for tt-bio and replays captured output for the failure tests.
