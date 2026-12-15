# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""`tt update` and tt-bio's compiler: tt asks this package to put it in place.

These were tt-cli's (`test_installer_backend.py`). They still start where the
user does, at tt's update of tt-bio, and end at the compiler link this package
makes: `InstallerBackend._after_install` runs `tt-bio-adapter host after-update`.
"""

import pytest
from tenstorrent.backends.installer import InstallerBackend, PlanItem, UpdatePlan
from tenstorrent.config.paths import get_paths
from tenstorrent.config.store import ConfigStore
from tenstorrent.output import OutputManager
from tenstorrent.tools.registry import ToolRegistry

from tt_bio_adapter import compiler


@pytest.fixture
def backend(isolated_dirs):
    paths = get_paths()
    registry = ToolRegistry(paths, ConfigStore(paths))
    return InstallerBackend(registry, registry._runner, paths, OutputManager())


def _plan(*items: PlanItem) -> UpdatePlan:
    return UpdatePlan(items=list(items), manifest_origin="test", firmware=None)


def said(capsys) -> str:
    captured = capsys.readouterr()
    return " ".join((captured.out + captured.err).split())


def test_reinstalling_tt_bio_sets_its_compiler_up_too(backend, bio_env, bio_chips, monkeypatch):
    """A pin that moved to a ttnn built with another SFPI release: fetched during
    the update, so the first fold after it does not need the network."""
    env = bio_env()
    monkeypatch.setenv("TT_BIO_SFPI_ARCHIVE", str(env.archive))
    bio_chips(4)
    backend._after_install("tt-bio", offline=False)
    assert env.link.is_symlink()
    assert (env.link / "compiler" / "bin" / "riscv-tt-elf-g++").is_file()


def test_a_compiler_that_cannot_be_set_up_is_a_warning_not_a_failed_update(
    backend, bio_env, bio_chips, capsys
):
    env = bio_env()
    bio_chips(4)

    backend._after_install("tt-bio", offline=True)  # nothing seeded, nothing fetched

    assert not env.link.is_symlink()
    warned = said(capsys)
    assert warned.count("tt's own copy of its compiler is not set up") == 1
    # The failed step's own reason and way out, not a fixed "run install-deps".
    assert "--offline forbids downloading it." in warned
    assert "TT_BIO_SFPI_ARCHIVE=<file> tt bio install-deps" in warned
    assert "for this run" not in warned, "an update is not a run"


def test_a_compiler_tt_cannot_even_look_at_is_a_warning_too(
    backend, bio_env, bio_chips, monkeypatch, capsys
):
    bio_env()
    bio_chips(4)

    def unreadable(*args, **kw):
        raise PermissionError(13, "Permission denied", "/somewhere")

    monkeypatch.setattr(compiler, "ensure", unreadable)
    backend._after_install("tt-bio", offline=False)
    assert said(capsys).count("Permission denied") == 1


@pytest.mark.parametrize("action", ["install", "upgrade", "up-to-date"])
def test_an_update_sets_the_compiler_up_for_tt_bio_whatever_it_did_to_tt_bio(
    backend, bio_env, bio_chips, monkeypatch, action
):
    """Up to date included: the update goes on to converge the system SFPI package,
    which a tt-bio set up with its own installer has been compiling with, and this
    is the last moment tt is known to have a network."""
    env = bio_env()
    monkeypatch.setenv("TT_BIO_SFPI_ARCHIVE", str(env.archive))
    bio_chips(4)
    monkeypatch.setattr(backend.registry, "install", lambda spec, offline=False: None)

    result = backend.apply_tools(_plan(PlanItem("tt-bio", "uv-tool", "0.48.0", "0.49.0", action)))

    assert not result.failed
    assert env.link.is_symlink(), "the compiler step was not reached from the update"
    assert (env.link / "compiler" / "bin" / "riscv-tt-elf-g++").is_file()


def test_an_update_leaves_the_compiler_of_someones_own_tt_bio_alone(
    backend, bio_env, bio_chips, monkeypatch
):
    env = bio_env(managed=False)
    monkeypatch.setenv("TT_BIO_SFPI_ARCHIVE", str(env.archive))
    bio_chips(4)
    backend._after_install("tt-bio", offline=False)
    assert not env.link.is_symlink()


def test_only_tt_bio_on_a_box_with_cards_gets_a_compiler(backend, bio_env, bio_chips, monkeypatch):
    env = bio_env()
    monkeypatch.setenv("TT_BIO_SFPI_ARCHIVE", str(env.archive))
    backend._after_install("tt-bio", offline=False)  # no cards
    assert not env.link.is_symlink()
    bio_chips(4)
    backend._after_install("tt-smi", offline=False)
    assert not env.link.is_symlink()


def test_the_copy_of_the_models_tt_ships_is_this_packages_listing():
    """tt lists the models from `modelhub/bio_models.json` on a machine where this
    package is not installed. A model added here has to be added there."""
    import json

    from tenstorrent.modelhub import toolmodels

    from tt_bio_adapter import catalogue

    assert json.loads(toolmodels.SNAPSHOT.read_text()) == catalogue.listing()
