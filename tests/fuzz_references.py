# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harness: reading a token as an item of each validate mode.

The first input byte picks the mode and the server address; the rest,
read as UTF-8 with any other byte a lone surrogate, is the token. Every
parse() is documented to "Return the item a token names, or raise
InvalidItem saying why not", so any other exception fails the run.
The references module states that issues and pull requests "accept
the same five spellings, repo#N, owner/repo#N, repo/KIND/N,
owner/repo/KIND/N and the web address ... and publish each as
owner/repo#N"; repositories.py gives "GitHub's rule for a repository
name: ASCII letters, digits, '.', '-' and '_', at most 100
characters", refusing '.' and '..'; accounts.py gives "letters,
digits, hyphens and underscores, at most 39 characters, not starting
with a hyphen".

The expected verdict is derived again from the token with string
operations alone, never the regular expressions under test, and
compared whole: refused, or accepted as exactly this item. An
accepted item must also read back as itself from the text it
publishes, and a web address must sit under the configured server.

Run from the repository root: python tests/fuzz_references.py
"""

from __future__ import annotations

import string
import sys

from fuzz_support import decode, require, with_seeds
from list_splitter.categories.accounts import Organisation, User
from list_splitter.categories.base import Category, Context, InvalidItem, Item
from list_splitter.categories.references import (
    Issue,
    PullRequest,
    Reference,
    split_reference,
)
from list_splitter.categories.repositories import Repository

OWNER = "Example-Org"
SERVER_URLS = ("https://github.com", "https://ghe.example.com/")
CATEGORIES: tuple[Category, ...] = (
    Issue(),
    PullRequest(),
    Repository(),
    Organisation(),
    User(),
)
# The URL path segment each numbered mode accepts, as its docstring names it.
KIND_OF: dict[type[Category], str] = {Issue: "issues", PullRequest: "pull"}
ALPHANUMERIC = frozenset(string.ascii_letters + string.digits)
LOGIN_CHARACTERS = ALPHANUMERIC | {"-", "_"}
REPOSITORY_CHARACTERS = ALPHANUMERIC | {".", "-", "_"}
DIGITS = frozenset(string.digits)
LARGEST_NUMBER = 2_147_483_647


def is_login(name: str) -> bool:
    """An account name by structure, as accounts.py describes it."""
    return (
        0 < len(name) <= 39
        and name[0] in ALPHANUMERIC
        and all(char in LOGIN_CHARACTERS for char in name)
    )


def is_repository_name(name: str) -> bool:
    """A repository name GitHub would accept, as repositories.py describes it."""
    return (
        0 < len(name) <= 100
        and name not in (".", "..")
        and all(char in REPOSITORY_CHARACTERS for char in name)
    )


def number_of(text: str) -> int | None:
    """The issue or pull request number written, if GitHub could hold it."""
    if not 0 < len(text) <= 10 or not all(char in DIGITS for char in text):
        return None
    number = int(text)
    return number if 0 < number <= LARGEST_NUMBER else None


def under_server(token: str, server_url: str) -> bool:
    """Whether the token starts with the server's address, ASCII case aside."""
    prefix = f"{server_url.rstrip('/')}/"
    return len(token) >= len(prefix) and all(
        char.isascii() and char.lower() == wanted.lower()
        for char, wanted in zip(token, prefix, strict=False)
    )


def segments_of(text: str, most: int) -> list[str] | None:
    """Text split at '/', allowing one trailing slash, with no empty part."""
    parts = text.split("/")
    if len(parts) > 1 and parts[-1] == "":
        parts.pop()
    if len(parts) > most or "" in parts:
        return None
    return parts


def expected_parts(token: str, server_url: str) -> Reference | None:
    """The parts of a numbered reference, or None where the token is not one."""
    if under_server(token, server_url):
        path = token[len(server_url.rstrip("/")) + 1 :]
        for index, char in enumerate(path):
            if char in "?#":
                path = path[:index]
                break
        parts = segments_of(path, 4)
        if parts is None or len(parts) != 4:
            return None
        return Reference(parts[0], parts[1], parts[2], parts[3])
    if "#" in token:
        place, _, number = token.partition("#")
        names = place.split("/")
        if not number or "#" in number or "/" in number or "" in names:
            return None
        if len(names) == 1:
            return Reference(None, names[0], None, number)
        if len(names) == 2:
            return Reference(names[0], names[1], None, number)
        return None
    parts = segments_of(token, 4)
    if parts is None or len(parts) < 3:
        return None
    if len(parts) == 3:
        return Reference(None, parts[0], parts[1], parts[2])
    return Reference(parts[0], parts[1], parts[2], parts[3])


def expected_item(category: Category, token: str, context: Context) -> Item | None:
    """The item the token names in the mode, or None where it must be refused."""
    kind = KIND_OF.get(type(category))
    if kind is not None:
        parts = expected_parts(token, context.server_url)
        if parts is None or parts.kind not in (None, kind):
            return None
        if parts.owner is not None and (
            not is_login(parts.owner) or parts.owner.lower() != context.owner.lower()
        ):
            return None
        number = number_of(parts.number)
        if not is_repository_name(parts.repo) or number is None:
            return None
        text = f"{context.owner}/{parts.repo}#{number}"
        return Item(text, owner=context.owner, repo=parts.repo, number=number)
    if isinstance(category, Repository):
        if "/" in token or not is_repository_name(token):
            return None
        return Item(token, owner=context.owner, repo=token)
    return Item(token, login=token) if is_login(token) else None


def check_split_reference(
    token: str, server_url: str, reference: Reference | None
) -> None:
    """split_reference() took the token apart as the five spellings describe."""
    require(
        reference == expected_parts(token, server_url),
        f"split_reference() read {token!r} as {reference!r}",
    )


def check_parse(
    category: Category, token: str, context: Context, item: Item | None
) -> None:
    """parse() accepted exactly the tokens it should, as exactly the right item."""
    expected = expected_item(category, token, context)
    require(item == expected, f"parse() read {token!r} as {item!r}, not {expected!r}")
    if item is None:
        return
    if "://" in token:
        require(
            under_server(token, context.server_url),
            f"parse() accepted a web address off {context.server_url}",
        )
    if type(category) in KIND_OF:
        require(item.owner == context.owner, "a reference left its owner")
        require(is_repository_name(item.repo), "a reference named a bad repository")
        require(0 < item.number <= LARGEST_NUMBER, "a reference number is out of range")


def parse_or_refuse(category: Category, token: str, context: Context) -> Item | None:
    """The item parse() returns, or None where it raises InvalidItem."""
    try:
        return category.parse(token, context)
    except InvalidItem:
        return None


def check(data: bytes) -> None:
    """Read one token in one mode, checking the verdict and the item."""
    selector = data[0] if data else 0
    token = decode(data[1:])
    category = CATEGORIES[selector % len(CATEGORIES)]
    server_url = SERVER_URLS[selector // len(CATEGORIES) % len(SERVER_URLS)]
    context = Context(OWNER, server_url)
    if type(category) in KIND_OF:
        check_split_reference(token, server_url, split_reference(token, server_url))
    item = parse_or_refuse(category, token, context)
    check_parse(category, token, context, item)
    if item is not None:
        require(
            parse_or_refuse(category, item.text, context) == item,
            f"{item.text!r}, as published, does not read back as the same item",
        )


SEEDS: tuple[bytes, ...] = (
    b"\x00repo#1",
    b"\x00example-org/repo#0042",
    b"\x00Example-Org/repo/issues/7/",
    b"\x00https://github.com/EXAMPLE-ORG/repo/issues/9?x=1#issuecomment-2",
    b"\x00HTTPS://GITHUB.COM/example-org/repo/issues/2147483647",
    b"\x00https://github.com/example-org/repo/issues/2147483648",
    b"\x00https://github.com/example-org/repo/pull/3",
    b"\x00https://evil.example/example-org/repo/issues/3",
    b"\x00other/repo#3",
    b"\x00./..#1 ../issues/1 repo#1#2 a/b/c#1 repo//1",
    b"\x01repo/pull/5",
    b"\x01repo/issues/5",
    b"\x01https://github.com/example-org/repo/pull/5/files",
    b"\x05https://ghe.example.com/example-org/repo/issues/1",
    b"\x05https://github.com/example-org/repo/issues/1",
    b"\x00\xc5\xbfrepo#1",
    b"\x00https://github.\xc5\xbfom/example-org/repo/issues/1",
    b"\x00" + b"r" * 100 + b"#1",
    b"\x00Example-Org/" + b"r" * 101 + b"/issues/1",
    b"\x02" + b"r" * 100,
    b"\x02" + b"r" * 101,
    b"\x02..",
    b"\x02owner/repo",
    b"\x03" + b"a" * 39,
    b"\x03" + b"a" * 40,
    b"\x03-leading",
    b"\x04johan--",
    b"\x04enterprise_ab",
    b"\x04caf\xc3\xa9\xff",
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
