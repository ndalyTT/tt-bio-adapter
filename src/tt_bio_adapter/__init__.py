# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2025-2026 Tenstorrent USA, Inc.

"""The implementation of `tt bio`: tt-bio run through tt, on chips nothing else holds.

Installed by tt-cli into an environment of its own and started by its thin
`tt bio` command. `cli.py` is the command group, `host.py` the interface to tt.
"""

__version__ = "0.1.0"
