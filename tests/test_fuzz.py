# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Replay every fuzz seed, and show each oracle rejects a wrong answer.

Atheris is not needed: the harnesses' checks are plain functions.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fuzz_graphql  # noqa: E402
import fuzz_references  # noqa: E402
import fuzz_tokens  # noqa: E402
from fuzz_support import ContractBreach, with_seeds  # noqa: E402
from list_splitter import graphql  # noqa: E402
from list_splitter.action import Failure, collect  # noqa: E402
from list_splitter.categories.base import Context, Item  # noqa: E402
from list_splitter.categories.references import Issue, Reference  # noqa: E402
from list_splitter.categories.repositories import Repository  # noqa: E402
from list_splitter.graphql import Absent, Found  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
HARNESSES: tuple[ModuleType, ...] = (fuzz_tokens, fuzz_references, fuzz_graphql)
# Built in two parts, so this file does not match the discovery rule.
DISCOVERY_TEXT = "import " + "atheris"


class SeedReplayTest(unittest.TestCase):
    """Every seed of every harness holds."""

    def test_every_seed_holds(self) -> None:
        """Each seed runs through its harness's check without a breach."""
        for harness in HARNESSES:
            for index, seed in enumerate(harness.SEEDS):
                with self.subTest(harness=harness.__name__, seed=index):
                    harness.check(seed)

    def test_seeds_are_appended_unless_a_file_is_named(self) -> None:
        """Fuzzing starts from the seeds; a named file runs alone."""
        arguments = with_seeds(["harness", "-runs=0"], (b"a", b"b"))
        directory = Path(arguments[-1])
        self.assertEqual(arguments[:-1], ["harness", "-runs=0"])
        self.assertEqual(
            sorted(path.read_bytes() for path in directory.iterdir()), [b"a", b"b"]
        )
        shutil.rmtree(directory)
        with tempfile.TemporaryDirectory() as scratch:
            named = Path(scratch, "input")
            named.write_bytes(b"x")
            argv = ["harness", str(named)]
            self.assertEqual(with_seeds(argv, (b"a",)), argv)


class TokensOracleTest(unittest.TestCase):
    """fuzz_tokens rejects a wrong split, dedupe or collect."""

    def test_check_split_rejects_wrong_tokens(self) -> None:
        """A lost, merged, empty or reordered token is a breach."""
        fuzz_tokens.check_split("a, b\u2028c", ["a", "b", "c"])
        for wrong in (["a", "b"], ["a, b", "c"], ["a", "", "b", "c"], ["b", "a", "c"]):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ContractBreach):
                    fuzz_tokens.check_split("a, b\u2028c", wrong)

    def test_check_dedupe_rejects_wrong_survivors(self) -> None:
        """A later entry, a repeat or a lost entry is a breach."""
        entries = ["A", "b", "a", "B", "c"]
        fuzz_tokens.check_dedupe(entries, entries, True, ["A", "b", "c"])
        fuzz_tokens.check_dedupe(entries, entries, False, entries)
        for wrong in (["a", "b", "c"], ["A", "b", "a", "c"], ["A", "c"], ["b", "A"]):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ContractBreach):
                    fuzz_tokens.check_dedupe(entries, entries, True, wrong)

    def test_check_collect_rejects_wrong_items_and_failures(self) -> None:
        """A lost failure, a repeated item or a reordered list is a breach."""
        settings = fuzz_tokens.settings_for(2)
        text = "repo#1 bad#x Example-Org/repo#1 other#2"
        items, failures = collect(text, settings)
        fuzz_tokens.check_collect(text, settings, items, failures)
        self.assertEqual(len(items), 2)
        repeated = [*items, items[0]]
        for wrong_items, wrong_failures in (
            (items, []),
            (repeated, failures),
            (items[::-1], failures),
            (items, [*failures, Failure("bad#x", "again")]),
        ):
            with self.subTest(items=wrong_items, failures=wrong_failures):
                with self.assertRaises(ContractBreach):
                    fuzz_tokens.check_collect(
                        text, settings, wrong_items, wrong_failures
                    )


class ReferencesOracleTest(unittest.TestCase):
    """fuzz_references rejects a wrong reading of a token."""

    context = Context("Example-Org", "https://github.com")

    def test_check_split_reference_rejects_wrong_parts(self) -> None:
        """Parts in the wrong place, or a refusal of a reference, is a breach."""
        token = "o/r/issues/1"
        fuzz_references.check_split_reference(
            token, "https://github.com", Reference("o", "r", "issues", "1")
        )
        for wrong in (Reference(None, "o", "r", "issues"), None):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ContractBreach):
                    fuzz_references.check_split_reference(
                        token, "https://github.com", wrong
                    )

    def test_check_parse_rejects_wrong_items(self) -> None:
        """Another owner, number or repository, or a wrong verdict, is a breach."""
        token = "https://github.com/example-org/repo/issues/007"
        right = Item("Example-Org/repo#7", owner="Example-Org", repo="repo", number=7)
        fuzz_references.check_parse(Issue(), token, self.context, right)
        for wrong in (
            None,
            Item("example-org/repo#7", owner="example-org", repo="repo", number=7),
            Item("Example-Org/repo#007", owner="Example-Org", repo="repo", number=7),
            Item("Example-Org/repo#7", owner="Example-Org", repo="repo", number=0),
        ):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ContractBreach):
                    fuzz_references.check_parse(Issue(), token, self.context, wrong)

    def test_check_parse_rejects_accepting_a_refusal(self) -> None:
        """An address off the server, or a bad name, must be refused."""
        for category, token in (
            (Issue(), "https://evil.example/Example-Org/repo/issues/1"),
            (Issue(), "Example-Org/../issues/1"),
            (Repository(), ".."),
        ):
            accepted = Item(token, owner="Example-Org", repo="..", number=1)
            with self.subTest(token=token):
                with self.assertRaises(ContractBreach):
                    fuzz_references.check_parse(category, token, self.context, accepted)


class GraphQLOracleTest(unittest.TestCase):
    """fuzz_graphql rejects a wrong query or a wrong reading of a reply."""

    def setUp(self) -> None:
        """Two lookups, one with a value written to escape its string."""
        batch = fuzz_graphql.write_batch(
            [(0, 'x") { id }', "r", 0, ""), (1, "o", "r", 5, "")]
        )
        self.modes, self.lookups = fuzz_graphql.read_batch(fuzz_graphql.Reader(batch))
        self.template = graphql.render(
            [mode.lookup(fuzz_graphql.PLACEHOLDER) for mode in self.modes]
        )

    def test_check_render_rejects_a_value_in_the_query(self) -> None:
        """Text that varies with a value, or lost variables, is a breach."""
        payload = graphql.render(self.lookups)
        fuzz_graphql.check_render(self.lookups, payload, self.template)
        variables = payload["variables"]
        values = list(variables.values())
        for wrong in (
            {**payload, "query": payload["query"].replace("$v0_0_owner", '"x"', 1)},
            {**payload, "variables": dict(zip(variables, values[::-1], strict=True))},
            {**payload, "variables": {**variables, "v1_1_number": True}},
            {**payload, "variables": dict(list(variables.items())[:-1])},
        ):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ContractBreach):
                    fuzz_graphql.check_render(self.lookups, wrong, self.template)

    def test_check_interpret_rejects_wrong_results(self) -> None:
        """Another object, a lost result or a wrong reason is a breach."""
        node = {"nameWithOwner": "o/r"}
        reply = {"data": {"l0": node, "l1": {"issueOrPullRequest": None}}}
        right = graphql.interpret(self.lookups, reply)
        fuzz_graphql.check_interpret(self.lookups, reply, right)
        for wrong in (
            None,
            right[:1],
            [Found(dict(node)), right[1]],
            [right[0], Absent("elsewhere")],
            [right[0], Found({})],
        ):
            with self.subTest(wrong=wrong):
                with self.assertRaises(ContractBreach):
                    fuzz_graphql.check_interpret(self.lookups, reply, wrong)

    def test_check_interpret_rejects_reading_a_refused_reply(self) -> None:
        """A reply GitHub refused as a whole must raise, not read as absent."""
        reply: dict[str, object] = {
            "data": {},
            "errors": [{"path": [["l0"]], "message": "odd"}],
        }
        fuzz_graphql.check_interpret(self.lookups, reply, None)
        with self.assertRaises(ContractBreach):
            fuzz_graphql.check_interpret(
                self.lookups, reply, [Absent("odd"), Absent("odd")]
            )


class DiscoveryTest(unittest.TestCase):
    """Scorecard and the central fuzz job find exactly the harnesses."""

    def test_only_harnesses_carry_the_discovery_text(self) -> None:
        """Among tracked Python files, the harnesses alone match the rule."""
        git = shutil.which("git")
        if git is None or not (ROOT / ".git").exists():
            self.skipTest("needs a git checkout to list tracked files")
        listed = subprocess.run(
            [git, "ls-files", "-z", "--", "*.py"],
            cwd=ROOT,
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8")
        found = {
            name
            for name in listed.split("\0")
            if name
            and any(
                DISCOVERY_TEXT in line
                for line in (ROOT / name).read_text("utf-8").splitlines()
            )
        }
        expected = {
            f"tests/{Path(harness.__file__ or '').name}" for harness in HARNESSES
        }
        self.assertEqual(found, expected)


if __name__ == "__main__":
    unittest.main()
