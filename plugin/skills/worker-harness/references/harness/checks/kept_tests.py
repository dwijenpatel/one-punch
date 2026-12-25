"""The kept-tests check: a change must not lose a test that was there before it.

Verify proves the tests in the tree pass, never that they are still all there:
a worker that deletes, skips or empties the failing one gets a green run. This
check compares the test files a change touched, before and after it.

An earlier test is kept when the change still has a running test with the same
name (in the same file or, for a moved test, another changed one) or with
near-identical text (a renamed one). Editing a test is allowed; whether an edit
weakens it is the reviewers' question, not this check's.

Tests are found by their declaration line in Python (`def test…`), JavaScript
and TypeScript (`it('…')`, `test('…')`) and Go (`func Test…`, `func Fuzz…`), the
languages `DEFAULT_TEST_GLOBS` names. A test file in another language holds no
test this check can see. Subtests and parameter lists are not compared.

Failure token: `TESTS-REMOVED`.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from checks.hygiene import CheckResult

LICENCE_RULE = "tests-removed"
# Replayed on 164 merges of a real effort: renames scored 0.81 and up, rewritten tests 0.78 and down.
RENAME_SIMILARITY = 0.8

_DECLARED = re.compile(
    r"""[ \t]*(?:
        (?:async[ \t]+)?def[ \t]+(?P<python>test\w*)
      | func[ \t]+(?P<go>(?:Test|Fuzz)\w+)
      | [xf]?(?:it|test)(?:\.\w+(?:\([^()]*\))?)*\([ \t]*(?P<quote>['"`])(?P<js>.+?)(?P=quote)
    )""",
    re.VERBOSE,
)
_SKIPPED = re.compile(
    r"""\bmark\.(?:skip|xfail) | \bunittest\.skip | \bpytest\.(?:skip|xfail)\( | \.skipTest\(
      | \b(?:it|test)(?:\.\w+)*\.(?:skip|todo|failing)\b | \bx(?:it|test)\(
      | \b[tbf]\.Skip""",
    re.VERBOSE,
)
_FILE_SKIPPED = re.compile(r"^(?:pytestmark\b.*\bmark\.(?:skip|xfail)|describe\.skip\(|xdescribe\()", re.MULTILINE)
_ASSERTS = re.compile(r"\bassert|\braises\(|\bfail\(|\bexpect\(|\.should\b|\brequire\.|\b[tbf]\.(?:Error|Fatal|Fail)")
_COMMENT = ("#", "//")


@dataclass(frozen=True)
class _Test:
    path: str
    name: str
    text: str
    runs: bool

    @property
    def asserts(self) -> bool:
        return _ASSERTS.search(self.text) is not None


def kept_tests_check(changes: Sequence[tuple[Mapping[str, str], Mapping[str, str]]], licence: str | None) -> CheckResult:
    """`changes` holds one (before, after) pair of {path: text} per baseline
    the change is judged against, each over the test files that differ; a file
    missing from one side does not exist there. `licence` is the active decision
    that allows this ticket to remove tests: with one, every loss, at B3 the
    author's tests included, is an exception instead of a failure."""
    lost = dict.fromkeys(loss for before, after in changes for loss in _losses(_tests(before), _tests(after)))
    if licence is not None:
        return CheckResult("kept-tests", exceptions=tuple(f"allow({LICENCE_RULE}): {licence} {loss}" for loss in lost))
    return CheckResult("kept-tests", failures=tuple(f"TESTS-REMOVED {loss}" for loss in lost))


def _losses(before: Sequence[_Test], after: Sequence[_Test]) -> list[str]:
    losses = []
    for old, new in _paired(before, after):
        if new is None:
            losses.append(f"{old.path}: {old.name} is gone")
        elif old.runs and not new.runs:
            losses.append(f"{old.path}: {old.name} is now skipped")
        elif old.asserts and not new.asserts:
            losses.append(f"{old.path}: {old.name} has no assertion left")
    return losses


def _paired(before: Sequence[_Test], after: Sequence[_Test]) -> list[tuple[_Test, _Test | None]]:
    """Each earlier test with the later one it became, or None. Tests still in
    place are matched first, then moved ones, then renamed ones (the first that
    is similar enough), so a renamed test never takes the match of one that
    stayed; each later test is matched once."""
    free = list(after)
    became: dict[int, _Test] = {}
    for same in (_same_place, _same_name, _renamed):
        for index, old in enumerate(before):
            if index in became:
                continue
            new = next((candidate for candidate in free if same(old, candidate)), None)
            if new is not None:
                free.remove(new)
                became[index] = new
    return [(old, became.get(index)) for index, old in enumerate(before)]


def _same_place(old: _Test, new: _Test) -> bool:
    return (old.path, old.name) == (new.path, new.name)


def _same_name(old: _Test, new: _Test) -> bool:
    return old.name == new.name


def _renamed(old: _Test, new: _Test) -> bool:
    """Near-identical text. The two quick ratios are upper bounds of the slow
    one, so they only save time."""
    texts = SequenceMatcher(None, old.text, new.text, autojunk=False)
    return all(ratio() >= RENAME_SIMILARITY for ratio in (texts.real_quick_ratio, texts.quick_ratio, texts.ratio))


def _tests(files: Mapping[str, str]) -> list[_Test]:
    return [test for path, text in files.items() for test in _tests_in(path, text)]


def _tests_in(path: str, text: str) -> list[_Test]:
    """The tests `text` declares, each from its topmost decorator to the next
    test's; a helper between two tests therefore counts as part of the first."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith(_COMMENT)]
    declared = [(at, match) for at, line in enumerate(lines) if (match := _DECLARED.match(line))]
    starts = [_first_line(lines, at) for at, _ in declared]
    file_runs = _FILE_SKIPPED.search("\n".join(lines[: starts[0]] if starts else [])) is None
    tests = []
    for (_, match), start, end in zip(declared, starts, [*starts[1:], len(lines)]):
        name = match.group("python") or match.group("go") or match.group("js")
        body = "\n".join(lines[start:end])
        tests.append(_Test(path, name, body, runs=file_runs and _SKIPPED.search(body) is None))
    return tests


def _first_line(lines: Sequence[str], declared_at: int) -> int:
    """The topmost decorator in the unbroken run of lines above a declaration, else the declaration."""
    first = declared_at
    for at in range(declared_at - 1, -1, -1):
        if not lines[at].strip() or _DECLARED.match(lines[at]):
            break
        if lines[at].lstrip().startswith("@"):
            first = at
    return first
