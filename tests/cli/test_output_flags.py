# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""The output flags are a per-leaf contract: `tt --json bio status` and
`tt bio status --json` must both work, so every command that prints output of this
package's re-declares them. tt-cli walks its own tree the same way; its `tt bio`
leaves are exempt there because they pass what was typed on to this one.
"""

from typer.main import get_command

from tt_bio_adapter.cli import bio_app

# Forwarded to tt-bio with every argument untouched: declaring `--json` here would
# consume it instead of passing it on.
FORWARDED = {
    "predict", "design", "embed", "affinity", "dock", "saprot", "controller",
    "weights", "preflight", "score", "msa", "run",
}  # fmt: skip


def leaves():
    group = get_command(bio_app)
    return {
        name: command
        for name, command in group.commands.items()
        if not getattr(command, "commands", None)
    }


def options(command) -> set:
    names = set()
    for param in command.params:
        names.update(getattr(param, "opts", []) or [])
    return names


def test_every_command_with_output_of_its_own_takes_the_output_flags():
    missing = {}
    for name, command in leaves().items():
        if name in FORWARDED:
            continue
        gaps = [
            flag
            for flag in ("--json", "--quiet", "-q", "--verbose", "-v", "--no-color")
            if flag not in options(command)
        ]
        if gaps:
            missing[name] = gaps
    assert not missing, f"commands missing output flags: {missing}"


def test_the_forwarded_list_names_only_commands_that_exist():
    assert FORWARDED <= set(leaves()), FORWARDED - set(leaves())


def test_the_commands_are_the_ones_tt_lists():
    """`tt bio --help` is printed by tt-cli from its own copy of this list, so that
    it answers before this package is installed."""
    from tenstorrent.commands.bio import COMMANDS

    listed = {name for names in COMMANDS.values() for name in names}
    assert listed == set(leaves())
    group = get_command(bio_app)
    for names in COMMANDS.values():
        for name, summary in names.items():
            said = " ".join((group.commands[name].help or "").split())
            assert said.startswith(" ".join(summary.split())[:60]), name
