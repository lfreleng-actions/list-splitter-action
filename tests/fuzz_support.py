# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""What the fuzz harnesses share: the verdict, the input text, the seeds.

Each harness is a script, tests/fuzz_*.py, whose check() is a plain
function the unit suite replays its seeds through; only its main()
needs Atheris. Run with no arguments, a harness fuzzes from its seeds;
given files, it runs each once.
"""

from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))


class ContractBreach(AssertionError):
    """The code under test broke its documented contract on an input."""


class _AtherisInstrumenter(Protocol):
    def instrument_all(self) -> None: ...


def instrument_atheris(module: object) -> None:
    """Run Atheris's instrumentation API, which its bundled stubs omit."""
    cast(_AtherisInstrumenter, module).instrument_all()


def require(condition: bool, message: str) -> None:
    """Raise ContractBreach unless the condition holds; asserts vanish under -O."""
    if not condition:
        raise ContractBreach(message)


def decode(data: bytes) -> str:
    """Text from fuzzed bytes; a byte that is not UTF-8 becomes a lone surrogate."""
    return data.decode("utf-8", "surrogateescape")


def with_seeds(argv: Sequence[str], seeds: Sequence[bytes]) -> list[str]:
    """The arguments, with a directory of the seeds appended.

    Nothing is appended when an argument names an existing file, as
    libFuzzer then runs each file once instead of fuzzing.
    """
    arguments = list(argv)
    if any(os.path.isfile(argument) for argument in arguments[1:]):
        return arguments
    directory = tempfile.mkdtemp(prefix="fuzz-seeds-")
    atexit.register(shutil.rmtree, directory, True)
    for index, seed in enumerate(seeds):
        Path(directory, f"seed-{index:03d}").write_bytes(seed)
    return [*arguments, directory]
