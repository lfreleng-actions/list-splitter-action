# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: splitting the list, removing repeats, collecting items.

The first input byte picks the validate mode and the ignore-case
setting; the rest, read as UTF-8 with any other byte a lone surrogate,
is the list. The contracts checked, in the code's own words:

- tokens.split: "Split on commas and any whitespace, dropping empty
  tokens."
- tokens.dedupe: "Keep the first entry with each key, in the order
  given."
- action.collect: "Split and deduplicate the list, parse each token,
  then drop repeats. Tokens naming one item, such as repo#1 and its
  URL, are repeats too, so items compare once more by the form they
  publish." It catches InvalidItem alone, so any other exception a
  token raises escapes and fails the run.

The expected tokens come from a character-by-character scan, and the
expected survivors of dedupe from the first index of each key, so
neither leans on the regular expression or the loop under test. Each
category's parse is checked on its own by fuzz_references.py.

Run from the repository root: python tests/fuzz_tokens.py
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import TypeVar

from fuzz_support import decode, require, with_seeds
from list_splitter import tokens
from list_splitter.action import Failure, collect
from list_splitter.categories.base import InvalidItem, Item
from list_splitter.inputs import Settings, read_settings

Entry = TypeVar("Entry")
MODES = ("none", "repository", "issue", "pull-request", "organisation", "user")
IGNORE_CASE = ("auto", "true", "false")
OWNER = "Example-Org"
SERVER_URL = "https://github.com"


def settings_for(selector: int) -> Settings:
    """The settings a fixed environment gives, with no verification."""
    environ = {
        "SPLIT_VALIDATE": MODES[selector % len(MODES)],
        "SPLIT_IGNORE_CASE": IGNORE_CASE[selector // len(MODES) % len(IGNORE_CASE)],
        "GITHUB_REPOSITORY_OWNER": OWNER,
        "GITHUB_SERVER_URL": SERVER_URL,
    }
    return read_settings(environ)


def expected_split(text: str) -> list[str]:
    """The tokens, found one character at a time: a comma or whitespace ends one."""
    found: list[str] = []
    current: list[str] = []
    for char in text:
        if char == "," or char.isspace():
            if current:
                found.append("".join(current))
                current = []
        else:
            current.append(char)
    if current:
        found.append("".join(current))
    return found


def identity(key: str, ignore_case: bool) -> str:
    """The form two keys share when they name one entry."""
    return key.casefold() if ignore_case else key


def expected_dedupe(
    entries: Sequence[Entry], keys: Sequence[str], ignore_case: bool
) -> list[Entry]:
    """The entries at the first index of each key, in their original order."""
    first: dict[str, int] = {}
    for index, key in enumerate(keys):
        first.setdefault(identity(key, ignore_case), index)
    return [entries[index] for index in sorted(first.values())]


def check_split(text: str, found: Sequence[str]) -> None:
    """split() returned every token of the text, in order, and nothing else."""
    require(list(found) == expected_split(text), "split() lost or invented a token")
    for token in found:
        require(bool(token), "split() returned an empty token")
        require(
            not any(char == "," or char.isspace() for char in token),
            f"split() left a separator inside {token!r}",
        )


def check_dedupe(
    entries: Sequence[Entry],
    keys: Sequence[str],
    ignore_case: bool,
    kept: Sequence[Entry],
) -> None:
    """dedupe() kept the first entry with each key, in order, and no other."""
    require(
        list(kept) == expected_dedupe(entries, keys, ignore_case),
        "dedupe() did not keep exactly the first entry with each key",
    )


def check_collect(
    text: str, settings: Settings, items: Sequence[Item], failures: Sequence[Failure]
) -> None:
    """Items and failures account for every distinct token, once each."""
    found = expected_split(text)
    distinct = expected_dedupe(found, found, settings.ignore_case)
    parsed: list[Item] = []
    refused: list[Failure] = []
    for token in distinct:
        try:
            parsed.append(settings.category.parse(token, settings.context))
        except InvalidItem as exc:
            refused.append(Failure(token, str(exc)))
    published = [item.text for item in parsed]
    require(
        list(failures) == refused, "collect() did not report each refused token once"
    )
    require(
        list(items) == expected_dedupe(parsed, published, settings.ignore_case),
        "collect() did not keep exactly the first item naming each place",
    )
    identities = [identity(item.text, settings.ignore_case) for item in items]
    require(
        len(set(identities)) == len(identities), "collect() published an item twice"
    )


def check(data: bytes) -> None:
    """Split, deduplicate and collect one list, checking each result."""
    selector = data[0] if data else 0
    text = decode(data[1:])
    found = tokens.split(text)
    check_split(text, found)
    require(
        tokens.split(",".join(found)) == found,
        "split() of the tokens joined by commas gave other tokens",
    )
    for ignore_case in (False, True):
        kept = tokens.dedupe(found, str, ignore_case)
        check_dedupe(found, found, ignore_case, kept)
        require(
            tokens.dedupe(kept, str, ignore_case) == kept,
            "dedupe() of its own result changed it",
        )
    settings = settings_for(selector)
    items, failures = collect(text, settings)
    check_collect(text, settings, items, failures)


SEEDS: tuple[bytes, ...] = (
    b"\x00a, b,,c\td\ne  f",
    b"\x00Repo REPO repo",
    b"\x0crepo REPO\x0bRepo",
    b"\x01.github,..,.,repo-name,owner/repo,bad name",
    b"\x02repo#1 Example-Org/repo#1 https://github.com/example-org/REPO/issues/1",
    b"\x02repo#0, repo#2147483648, other/repo#3, repo/pull/4",
    b"\x03repo/pull/7 https://github.com/Example-Org/repo/pull/7/ repo#7",
    b"\x04Example-Org example-org -leading a_b",
    b"\x05user1\xe2\x80\xa8user2\xc2\x85user3\xc2\xa0user1\x1cuser4",
    b"\x00\xff\xfe stray\x80bytes \xc3\xa9t\xc3\xa9 \xe1\xba\x9e \xc3\x9f",
    b"\x06stra\xc3\x9fe STRASSE strasse \xe1\xba\x9e ss",
    b"\x00" + b"x" * 300 + b"," + b"y " * 200,
)


def main() -> None:
    """Fuzz check() from the seeds, or run it once on each file named."""
    import atheris  # type: ignore[import-not-found]

    # basedpyright's bundled stubs omit instrument_all, which Atheris has.
    atheris.instrument_all()  # pyright: ignore[reportAttributeAccessIssue]
    atheris.Setup(with_seeds(sys.argv, SEEDS), check)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
