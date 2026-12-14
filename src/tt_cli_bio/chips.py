# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""The chips on this machine and who holds them, as the host tt reported it.

In tt-cli this was `backends/serving/chips.py`, which asks the container runtime.
That question stays tt's (`host.py`); these are the two answers the rest of this
package reads by name.
"""

from __future__ import annotations

from . import host


def all_ids() -> list[int]:
    return list(host.current().chips().present)


def leased(ids: list[int]) -> set[int]:
    """The chips in `ids` a live tt-bio run holds a lease on."""
    held = host.current().chips().leased
    return {chip for chip in ids if chip in held}
