# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: rendering lookups as a query, and reading GitHub's reply.

The input opens with a batch of lookups, each a verifiable mode and
the item fields it reads; whatever follows is GitHub's reply, decoded
from JSON as HttpTransport decodes it. The contracts checked, in the
code's own words:

- graphql: "Values from the list travel as variables, never in the
  query text, so no item can change what a query asks." The query for
  a batch must match the query for placeholder items of the same
  modes, and the variables must carry every argument value, in order.
  The payload must also survive the UTF-8 encoding HttpTransport sends.
- graphql.interpret: "Read each lookup's object from a query's reply,
  or why it has none. A NOT_FOUND error repeats what a null in the
  data already says. Any other error naming a lookup fails that
  lookup; an error naming none means GitHub refused the query as a
  whole." It raises GitHubError, and nothing else, for any reply.

Items are built field by field rather than parsed, so values hold
anything a string or an integer can, not only what parse() accepts.

Run from the repository root: python tests/fuzz_graphql.py
"""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any, cast

from fuzz_support import decode, instrument_atheris, require, with_seeds
from list_splitter import graphql
from list_splitter.categories.accounts import Organisation, User
from list_splitter.categories.base import Item, Verifiable
from list_splitter.categories.references import Issue, PullRequest
from list_splitter.categories.repositories import Repository
from list_splitter.graphql import Absent, Found, GitHubError, Lookup, Result

CATEGORIES: tuple[Verifiable, ...] = (
    Repository(),
    Issue(),
    PullRequest(),
    Organisation(),
    User(),
)
PLACEHOLDER = Item("o/r#1", owner="o", repo="r", number=1, login="o")
MOST_LOOKUPS = graphql.MAX_BATCH


class Reader:
    """Reads the batch from the front of the input, padding with zeros."""

    def __init__(self, data: bytes) -> None:
        """Start at the first byte."""
        self.data = data
        self.offset = 0

    def take(self, count: int) -> bytes:
        """The next count bytes, or what is left of them."""
        chunk = self.data[self.offset : self.offset + count]
        self.offset += len(chunk)
        return chunk

    def number(self, size: int, signed: bool = False) -> int:
        """A big-endian integer of size bytes."""
        return int.from_bytes(self.take(size).ljust(size, b"\0"), "big", signed=signed)

    def text(self) -> str:
        """A string with a two-byte length, so no field stops at 255 bytes."""
        return decode(self.take(self.number(2)))

    def rest(self) -> bytes:
        """Everything not yet read."""
        return self.take(len(self.data))


def read_batch(reader: Reader) -> tuple[list[Verifiable], list[Lookup]]:
    """The modes and lookups a batch holds: between one and MAX_BATCH."""
    modes: list[Verifiable] = []
    lookups: list[Lookup] = []
    for _ in range(1 + reader.number(1) % MOST_LOOKUPS):
        category = CATEGORIES[reader.number(1) % len(CATEGORIES)]
        owner, repo = reader.text(), reader.text()
        number = reader.number(8, signed=True)
        item = Item("", owner=owner, repo=repo, number=number, login=reader.text())
        modes.append(category)
        lookups.append(category.lookup(item))
    return modes, lookups


def write_batch(entries: Sequence[tuple[int, str, str, int, str]]) -> bytes:
    """The bytes read_batch reads as these lookups, for the seeds."""

    def text(value: str) -> bytes:
        encoded = value.encode("utf-8", "surrogateescape")
        return len(encoded).to_bytes(2, "big") + encoded

    data = bytes([len(entries) - 1])
    for mode, owner, repo, number, login in entries:
        data += bytes([mode]) + text(owner) + text(repo)
        data += number.to_bytes(8, "big", signed=True) + text(login)
    return data


def arguments_of(lookups: Sequence[Lookup]) -> list[tuple[type, str | int]]:
    """Every argument value, typed so True and 1 differ, in path order."""
    return [
        (type(argument.value), argument.value)
        for lookup in lookups
        for step in lookup.path
        for argument in step.arguments
    ]


def check_render(
    lookups: Sequence[Lookup], payload: Mapping[str, Any], template: Mapping[str, Any]
) -> None:
    """The query is the placeholder's, and every value is a declared variable."""
    query = payload["query"]
    variables = payload["variables"]
    require(query == template["query"], "a value changed the query text")
    require(
        [(type(value), value) for value in variables.values()] == arguments_of(lookups),
        "the variables do not carry every argument value, in order",
    )
    require(
        list(variables) == list(template["variables"]),
        "a value changed the variable names",
    )
    for name in variables:
        require(query.count(f"${name}:") == 1, f"${name} is not declared once")
    body = json.dumps(payload).encode("utf-8")
    require(json.loads(body) == payload, "the payload does not survive sending")


REFUSED = None


def expected_results(
    lookups: Sequence[Lookup], reply: Mapping[str, Any]
) -> list[Result] | None:
    """What interpret() should return for the reply, or None for GitHubError."""
    aliases = [f"l{index}" for index in range(len(lookups))]
    errors: object = reply.get("errors")
    if not errors:
        errors = []
    if not isinstance(errors, list):
        return REFUSED
    error_entries = cast(list[object], errors)
    refusals: dict[str, str] = {}
    for error in error_entries:
        entry: dict[str, Any] = (
            cast(dict[str, Any], error) if isinstance(error, dict) else {}
        )
        path: object = entry.get("path")
        path_values = cast(list[object], path) if isinstance(path, list) else []
        first: object = path_values[0] if path_values else None
        if not isinstance(first, str) or first not in aliases:
            return REFUSED
        if entry.get("type") != "NOT_FOUND" and first not in refusals:
            message: object = entry.get("message", error)
            refusals[first] = f"GitHub refused the lookup: {message}"
    data: object = reply.get("data")
    if not isinstance(data, dict):
        return REFUSED
    data = cast(dict[str, Any], data)
    results: list[Result] = []
    for name, lookup in zip(aliases, lookups, strict=True):
        if name in refusals:
            results.append(Absent(refusals[name]))
            continue
        node: object = data.get(name)
        missing = None
        for depth, step in enumerate(lookup.path):
            if depth > 0:
                if not isinstance(node, dict):
                    missing = step.missing
                    break
                node = cast(dict[str, Any], node).get(step.field)
            if not isinstance(node, dict):
                missing = step.missing
                break
        results.append(
            Found(cast(dict[str, Any], node)) if missing is None else Absent(missing)
        )
    return results


def check_interpret(
    lookups: Sequence[Lookup],
    reply: Mapping[str, Any],
    results: Sequence[Result] | None,
) -> None:
    """interpret() refused the reply, or read each lookup as the reply says."""
    expected = expected_results(lookups, reply)
    if expected is None:
        require(results is None, "interpret() accepted a reply it must refuse")
        return
    require(results is not None, "interpret() refused a reply it can read")
    assert results is not None
    require(len(results) == len(expected), "interpret() lost or added a result")
    for got, wanted in zip(results, expected, strict=True):
        require(type(got) is type(wanted), f"interpret() gave {got!r}, not {wanted!r}")
        if isinstance(wanted, Found):
            assert isinstance(got, Found)
            require(got.node is wanted.node, "interpret() found another object")
        else:
            require(got == wanted, f"interpret() gave {got!r}, not {wanted!r}")


def interpret_or_refuse(
    lookups: Sequence[Lookup], reply: Mapping[str, Any]
) -> list[Result] | None:
    """What interpret() returns, or None where it raises GitHubError."""
    try:
        return graphql.interpret(lookups, reply)
    except GitHubError:
        return None


def check(data: bytes) -> None:
    """Render one batch and read one reply to it, checking both."""
    reader = Reader(data)
    modes, lookups = read_batch(reader)
    template = graphql.render([mode.lookup(PLACEHOLDER) for mode in modes])
    check_render(lookups, graphql.render(lookups), template)
    # HttpTransport passes only a reply that decodes to a JSON object.
    try:
        reply: object = json.loads(reader.rest())
    except (ValueError, RecursionError):
        return
    if isinstance(reply, dict):
        typed_reply = cast(dict[str, Any], reply)
        check_interpret(lookups, typed_reply, interpret_or_refuse(lookups, typed_reply))


ONE_OF_EACH = write_batch(
    [
        (0, "example-org", "repo", 0, ""),
        (1, "example-org", "repo", 1, ""),
        (2, "example-org", "repo", 2, ""),
        (3, "", "", 0, "example-org"),
        (4, "", "", 0, "someone"),
    ]
)
HOSTILE = write_batch(
    [
        (0, 'x") { id } evil: viewer { login } #', "$v0_0_name", -1, ""),
        (1, "o\udcff\n", "r" * 300, 2**63 - 1, ""),
        (3, "", "", -(2**63), "l0: viewer { login }"),
    ]
)
SEEDS: tuple[bytes, ...] = (
    ONE_OF_EACH
    + b'{"data": {"l0": {"nameWithOwner": "example-org/repo"},'
    + b' "l1": {"issueOrPullRequest": null}, "l2": null,'
    + b' "l3": {"__typename": "Organization"}, "l4": []},'
    + b' "errors": [{"type": "NOT_FOUND", "path": ["l2"], "message": "gone"},'
    + b' {"type": "FORBIDDEN", "path": ["l4", "x"], "message": "SAML"},'
    + b' {"type": "FORBIDDEN", "path": ["l4"]}]}',
    ONE_OF_EACH + b'{"errors": [{"path": [["x"]]}], "data": {}}',
    ONE_OF_EACH + b'{"errors": [{"path": [{"l0": 1}]}], "data": {}}',
    ONE_OF_EACH + b'{"errors": [{"path": [0]}, "text"], "data": {}}',
    ONE_OF_EACH + b'{"errors": {"path": ["l0"]}, "data": {}}',
    ONE_OF_EACH + b'{"errors": 0, "data": {"l1": {"issueOrPullRequest": {}}}}',
    ONE_OF_EACH + b'{"data": []}',
    ONE_OF_EACH + b'{"errors": [{"path": ["l9"], "message": "\\udcff"}]}',
    HOSTILE + b'{"data": {"l0": {}, "l1": {"issueOrPullRequest": 1}}}',
    HOSTILE + b"[1, 2]",
    HOSTILE + b"not json \xff",
    write_batch([(n % 5, "o", "r", n, "o") for n in range(50)])
    + b'{"data": {"l49": {"issueOrPullRequest": {"number": 49}}}}',
)


def main() -> None:
    """Fuzz check() from the seeds, or run it once on each file named."""
    # Atheris is installed only when running the fuzz harness.
    import atheris  # type: ignore[import-not-found]

    instrument_atheris(atheris)
    atheris.Setup(with_seeds(sys.argv, SEEDS), check)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
