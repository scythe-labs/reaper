"""Repo-wide rules enforced as code instead of left as prose in the instruction files.

AGENTS.md and ``.claude/rules/*.md`` describe the rules but do not enforce them: an agent
that never reads them, or a human who skips them, can break a rule and nothing stops it.
Every rule tested here is one a machine can check; a rule that needs judgment stays prose
only.

These are filesystem checks over this checkout, and none of them reach the network. Two
exceptions: ``reaper.engine.gates`` is imported so one guard can run the real gate to build
its expected output, and ``git`` lists the files that ``_repo_text_files`` walks.
"""

from __future__ import annotations

import ast
import dataclasses
import functools
import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml

from reaper.api import settings as settings_api

# The one guard here that reads the app instead of the tree: it derives its example of a
# checked protection by running the gate that builds it, never by copying the output by hand.
# The hygiene CI lane installs the whole package, so this costs nothing extra.
from reaper.engine.gates import (
    Facts,
    GateConfig,
    MinDormancyGate,
    ServerPopularityGate,
)
from reaper.engine.observation import Absent, Known
from reaper.refusal import MESSAGES
from reaper.services import app_settings, plex_link
from reaper.services.scheduler import SCHEDULABLE_JOB_IDS
from reaper.services.season_scan import SeasonJudgment
from reaper.services.snapshot import Display, RawItem
from tests._reasons import text as reason_text

REPO = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
SRC = REPO / "src" / "reaper"
TESTS = REPO / "tests"
FRONTEND_SRC = REPO / "frontend" / "src"
DOCS = REPO / "docs"
HISTORY = DOCS / "history"

# docs/ splits by how long a statement stays true (see docs/README.md). Live docs are held to
# the same standards as code; docs/history/ is frozen and deliberately describes the past, so
# its stale dates, TBD placeholders and superseded rule wordings are correct as written.
STATUS_DOC = DOCS / "STATUS.md"
STATUS_MAX_LINES = 120
# A line budget alone does not cap the file's size. Without a width limit, a markdown table row
# cannot wrap, so one cell here once reached 21,210 characters. The width cap uses the repo's
# one line-length setting (ruff's line-length, prettier's printWidth), and together the two
# caps bound the file's total size.
STATUS_MAX_COLUMNS = 100
DECISIONS_DOC = DOCS / "DECISIONS.md"
# Count of "Decisions locked" rows carrying the dagger, reconciled by hand against DECISIONS.md's
# sections. A count catches a row silently dropping out of the table; a set-equality check on
# its own could not tell a row that matches from one that went missing.
DECISION_SECTIONS = 21


def _live_docs() -> list[Path]:
    """Every doc that describes the current state of the repo, excluding the frozen archive.

    ``docs/history/`` is excluded from every gate below. Its files quote the tree as it stood
    at a past point, so a citation or a figure that no longer matches today's tree is the
    record working as intended, not rot. Checking them against today's tree would destroy the
    history they exist to keep.
    """
    return sorted(p for p in DOCS.rglob("*.md") if HISTORY not in p.parents)


#: The two root files load in every session. AGENTS.md holds the index and the rules that bind
#: every file, and CLAUDE.md imports it.
ROOT_INSTRUCTIONS = ("AGENTS.md", "CLAUDE.md")
INSTRUCTION_FILES = [
    *(REPO / name for name in ROOT_INSTRUCTIONS),
    *sorted((REPO / ".claude" / "rules").glob("*.md")),
]
#: Where the shipping mechanics live: the promotion recipe and the CI lanes paragraph.
SHIP_SKILL = REPO / ".claude" / "skills" / "ship" / "SKILL.md"


# Tab, newline and carriage return are the only control characters source here is allowed to hold.
# Everything else in the C0 range, plus DEL, is invisible in an editor and in a diff.
_ALLOWED_CONTROL_BYTES = frozenset(b"\t\n\r")


# Cached because the two walks in this file are its whole runtime cost: many call sites re-glob
# the tree, and most of them re-read every byte of it. Caching is safe because these are
# filesystem checks over a checkout nothing here mutates, so the tree cannot change under the
# cache mid-session. Every caller builds a new list from the cached result, and none sorts or
# appends in place, so the cached value needs no defensive copy.
#
# One exception, and it is the reason it is written down. Both walks read the module-level
# ``REPO`` variable. ``test_the_repo_walk_never_reads_a_gitignored_file`` points it at a
# temporary tree instead, so the cache can go stale there. That test calls ``cache_clear`` on
# both sides of the swap. Skipping that call would serve its temporary two-file walk to every
# gate that runs after it.
@lru_cache
def _source_files_to_scan() -> list[Path]:
    """Every hand-written source and instruction file, for the byte-level scan below."""
    trees = [
        *SRC.rglob("*.py"),
        *TESTS.rglob("*.py"),
        *FRONTEND_SRC.rglob("*.ts"),
        *FRONTEND_SRC.rglob("*.tsx"),
        *FRONTEND_SRC.rglob("*.css"),
        *_live_docs(),
        *INSTRUCTION_FILES,
    ]
    return sorted({p for p in trees if p.is_file()})


def test_no_source_file_holds_an_invisible_control_character() -> None:
    """A stray control byte makes every text-scanning gate in this file silently skip that file.

    A NUL byte inside a string literal is syntactically valid and can behave correctly at
    runtime, so tools like ``tsc``, ``eslint``, and ``prettier`` will not catch it. But
    ``grep`` treats a file holding a NUL as binary and reports no matches at all instead of an
    error, and ``file`` reports it as generic ``data``. So a plain ``grep`` for a name the file
    actually imports can come back empty.

    Every guard in this suite is a source-text scan, so a file a grep silently skips is
    invisible to all of them while they stay green. This check reads raw bytes instead of
    grepping, which is the only way to catch a control byte the other guards cannot see.
    """
    offenders: list[str] = []
    for path in _source_files_to_scan():
        blob = path.read_bytes()
        first = next(
            (
                i
                for i, b in enumerate(blob)
                if (b < 0x20 or b == 0x7F) and b not in _ALLOWED_CONTROL_BYTES
            ),
            None,
        )
        if first is not None:
            line = blob.count(b"\n", 0, first) + 1
            offenders.append(
                f"{path.relative_to(REPO).as_posix()}:{line} holds 0x{blob[first]:02x}"
            )
    assert not offenders, (
        "invisible control characters in source, which make grep treat the file as binary and "
        "report no matches -- so every text-scanning guard in this file goes quiet on it:\n"
        + "\n".join(offenders)
    )


# Every spelling of a middot that renders as the character but is invisible to a literal
# ``grep '·'`` search. The escape forms require an exact digit count (a lowercase-u escape
# takes four digits, an uppercase-U escape takes eight), so an escape that only starts with
# those same digits but names an unrelated code point does not match.
_MIDDOT_IN_DISGUISE = re.compile(
    r"&middot;|&#0*183;|&#x0*b7;|\\u00b7|\\U000000b7|\\u\{0*b7\}|\\xb7|\\N\{MIDDLE DOT\}",
    re.IGNORECASE,
)
# The CSS escape has no ``u``: ``content: "\B7"``, with up to four leading zeros allowed. This
# check only runs on stylesheets, because the same character sequence also matches a word
# boundary followed by a 7 in a Python regex, and a gate with false positives gets deleted.
_MIDDOT_CSS_ESCAPE = re.compile(r"\\0*b7(?![0-9a-f])", re.IGNORECASE)


def _middot_in_disguise(path: Path, line: str) -> bool:
    """Whether ``line`` writes a middot as something other than the character itself."""
    if _MIDDOT_IN_DISGUISE.search(line):
        return True
    return path.suffix == ".css" and _MIDDOT_CSS_ESCAPE.search(line) is not None


def test_a_middot_is_written_as_itself_everywhere() -> None:
    """A character spelled as an HTML entity or an escape is invisible to a literal-text search.

    The middot is not allowed as a separator between two facts in operator-facing text, because
    a screen reader either voices it awkwardly or drops it and runs the two facts together
    ("40 titles, 1.2 TB freed" uses a comma instead). A decorative middot is still fine, as long
    as it carries ``aria-hidden``.

    This test does not decide what a middot means; it only checks that every middot in the tree
    is written as the literal character, never as an HTML entity or an escape sequence. That
    way a plain ``grep '·'`` finds every site there is, instead of missing the ones spelled
    another way.
    """
    # ``index.html`` joins the usual walk because the named entity is HTML's own spelling, so
    # the one hand-written HTML file here is the likeliest place for it and sits outside every
    # other scan in this module. This file itself drops out: its tables below hold every
    # spelling.
    index_html = REPO / "frontend" / "index.html"
    scanned = [p for p in (*_source_files_to_scan(), index_html) if p != SELF]
    # A zero-offender assertion passes just as happily over an empty walk, which is how a
    # mis-rooted glob hides. The frontend is where a `.tsx` file would show up if the walk
    # were reaching it.
    assert any(p.suffix == ".tsx" for p in scanned), "the walk reached no components at all"

    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{lineno} -> {line.strip()}"
        for path in scanned
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _middot_in_disguise(path, line)
    ]
    assert not offenders, (
        "a middot written as an entity or an escape, which no grep for the character can find --\n"
        "write it as · so the next sweep of rule 21's separator ban can see it (#299):\n"
        + "\n".join(offenders)
    )


def test_the_middot_spelling_matcher_reads_every_spelling_it_claims() -> None:
    """Proves the regex above matches every spelling of a middot it claims to catch, and no others.

    The accepted list covers every form that renders as a middot. The rejected list covers the
    near misses that must stay unmatched, especially the literal character itself, which is the
    spelling this check wants the tree to use and must never flag.
    """
    css = Path("x.css")
    ts = Path("x.tsx")
    accepted = [
        (ts, "TV show &middot; {seasonLabel}"),
        (ts, "TV show &MIDDOT; {seasonLabel}"),
        (ts, "items &#183; more"),
        (ts, "items &#0183; more"),
        (ts, "items &#xB7; more"),
        (ts, "items &#x00b7; more"),
        (ts, "` \\u00b7 your threshold is ${n}`"),
        (ts, "` \\u00B7 `"),
        (ts, r'"\u{b7}"'),
        (ts, r'"\xb7"'),
        (Path("x.py"), r'"\N{MIDDLE DOT}"'),
        (Path("x.py"), r'"\U000000b7"'),
        (css, r'content: "\B7";'),
        (css, r'content: "\0000b7";'),
    ]
    rejected = [
        # The spelling the ban wants. Firing on this would ban the character outright.
        (ts, 'Keeps it, always<span aria-hidden="true"> · </span>'),
        # A four-digit escape that merely opens with b7, and a hex color that has no backslash.
        (ts, '"\\uB7C1"'),
        (ts, "color: #00b7ff;"),
        # A decimal entity whose digits continue past 183.
        (ts, "&#1830;"),
        # The CSS form is scoped to stylesheets: this is a word boundary in a Python regex.
        (Path("x.py"), r're.compile(r"\b7\b")'),
    ]
    missed = [line for path, line in accepted if not _middot_in_disguise(path, line)]
    assert not missed, "the matcher cannot read spellings the ban claims to cover:\n" + "\n".join(
        missed
    )
    false_positives = [line for path, line in rejected if _middot_in_disguise(path, line)]
    assert not false_positives, (
        "the matcher collects lines that do not hide a middot:\n" + "\n".join(false_positives)
    )


# A rule definition opens a line as ``**12.`` or ``**3 / 22.``
_RULE_DEF = re.compile(r"^\*\*(\d+(?:\s*/\s*\d+)*)\.\s")
# A citation in code: "rule 28", "rules 4/71", "rule #2".
_RULE_CITE = re.compile(r"\brules?\s*#?\s*(\d+(?:\s*/\s*\d+)*)", re.IGNORECASE)


def _strip_prose(line: str) -> str:
    """Drop backticked spans, so a comment explaining a ban is not read as breaking it.

    The banned-call checks below look for real calls. ``lists.py`` documents at length why
    ``library.section(title)`` is forbidden, and that prose must not trip the guard.
    """
    return re.sub(r"``[^`]*``|`[^`]*`", "", line)


def _code_files() -> list[Path]:
    out: list[Path] = []
    for root, globs in (
        (SRC, ("*.py",)),
        (TESTS, ("*.py",)),
        (FRONTEND_SRC, ("*.ts", "*.tsx", "*.css")),
    ):
        for pattern in globs:
            out.extend(p for p in root.rglob(pattern) if p.is_file())
    return out


def _code_and_live_docs() -> list[Path]:
    return [*_code_files(), *_live_docs()]


#: The directories holding copy in a language other than English: a UI catalog Weblate writes
#: under ``frontend/src/locales/<tag>/``, and a manual under ``frontend/src/docs/content/<tag>/``.
#: The English originals sit at ``locales/en/`` and directly in ``content/``. The
#: American-English gate reads only source copy and skips these; every other gate that walks
#: the tree is language-neutral and still reads them.
_TRANSLATED_ROOTS = (FRONTEND_SRC / "locales", FRONTEND_SRC / "docs" / "content")


def _is_translated_copy(path: Path) -> bool:
    for root in _TRANSLATED_ROOTS:
        if path.is_relative_to(root):
            parts = path.relative_to(root).parts
            return len(parts) > 1 and parts[0] != "en"
    return False


def _defined_rules() -> dict[int, list[Path]]:
    defined: dict[int, list[Path]] = {}
    for path in INSTRUCTION_FILES:
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _RULE_DEF.match(line)
            if match:
                for number in re.findall(r"\d+", match.group(1)):
                    defined.setdefault(int(number), []).append(path)
    return defined


def test_instruction_files_exist() -> None:
    """The routing table in AGENTS.md points at files that exist.

    A rule file named in the index but missing from disk breaks navigation the same way a
    dangling route would.
    """
    missing = [p for p in INSTRUCTION_FILES if not p.is_file()]
    assert not missing, f"instruction files named but absent: {missing}"
    assert len(INSTRUCTION_FILES) >= 4, "expected the root files plus the scoped rule files"


def test_rule_numbers_are_contiguous_and_unique() -> None:
    """Every rule number is defined exactly once, with no gaps.

    The numbers are permanent because code cites them. A duplicate means two rules answer
    to one citation; a gap means a citation can point at nothing.
    """
    defined = _defined_rules()
    duplicated = {n: [str(p.name) for p in v] for n, v in defined.items() if len(v) > 1}
    assert not duplicated, f"rule numbers defined more than once: {duplicated}"

    highest = max(defined)
    gaps = [n for n in range(1, highest + 1) if n not in defined]
    assert not gaps, f"rule numbers with no definition: {gaps}"


def _rules_by_file() -> dict[str, set[int]]:
    """Which rule numbers each ``.claude/rules/`` file actually defines."""
    out: dict[str, set[int]] = {}
    for path in INSTRUCTION_FILES:
        if path.name in ROOT_INSTRUCTIONS:
            continue
        numbers: set[int] = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            match = _RULE_DEF.match(line)
            if match:
                numbers.update(int(n) for n in re.findall(r"\d+", match.group(1)))
        out[path.name] = numbers
    return out


def _expand(cell: str) -> set[int]:
    """``1-6, 8, 22-23`` -> the set it names. Accepts hyphen or en dash."""
    out: set[int] = set()
    for part in cell.split(","):
        bounds = re.findall(r"\d+", part)
        if len(bounds) == 2:
            out.update(range(int(bounds[0]), int(bounds[1]) + 1))
        elif len(bounds) == 1:
            out.add(int(bounds[0]))
    return out


def test_every_index_of_the_rules_matches_the_rules() -> None:
    """Every restatement of "which rules live where" is checked against the files.

    The rule count and each file's rule ranges are stated in three places: AGENTS.md's routing
    table, each rule file's own "Holds" line, and the review skill. Writing one from the others
    does not keep the rest correct, so this test compares all three against the rule files
    themselves.

    The failure message names every file to edit, so fixing it does not require a separate
    search.
    """
    actual = _rules_by_file()
    index = (REPO / "AGENTS.md").read_text(encoding="utf-8")
    problems: list[str] = []

    # 1. AGENTS.md's routing table, one row per rule file.
    row = re.compile(r"^\|\s*`\.claude/rules/([\w.-]+\.md)`\s*\|(.*)\|([^|]*)\|\s*$")
    listed: set[str] = set()
    for line in index.splitlines():
        match = row.match(line)
        if not match:
            continue
        name, claimed = match.group(1), _expand(match.group(3))
        listed.add(name)
        if name not in actual:
            problems.append(f"AGENTS.md's table names {name}, which does not exist")
        elif claimed != actual[name]:
            problems.append(
                f"AGENTS.md's table row for {name} lists {sorted(claimed - actual[name])} "
                f"it does not define and omits {sorted(actual[name] - claimed)}"
            )
    for name in sorted(set(actual) - listed):
        problems.append(f".claude/rules/{name} exists but AGENTS.md's table has no row for it")

    # 2. Each rule file's own "Holds ..." line.
    for path in INSTRUCTION_FILES:
        if path.name in ROOT_INSTRUCTIONS:
            continue
        holds = re.search(r"Holds ([0-9,\u2013\-\s]+)\.", path.read_text(encoding="utf-8"))
        if holds is None:
            problems.append(f"{path.name} has no 'Holds ...' line naming the rules it carries")
        elif _expand(holds.group(1)) != actual[path.name]:
            problems.append(
                f"{path.name}'s 'Holds' line disagrees with the rules it defines: "
                f"claims {sorted(_expand(holds.group(1)) - actual[path.name])} extra, "
                f"omits {sorted(actual[path.name] - _expand(holds.group(1)))}"
            )

    # 3. Any prose that states the total, anywhere an agent reads instructions.
    total = len(_defined_rules())
    counted = re.compile(r"(\d+)\s+(?:numbered\s+)?(?:blockers|rules)\b")
    for path in [*INSTRUCTION_FILES, *sorted((REPO / ".claude" / "skills").rglob("*.md"))]:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in counted.finditer(line):
                if int(match.group(1)) != total:
                    rel = path.relative_to(REPO)
                    problems.append(
                        f"{rel}:{lineno} says {match.group(1)} rules; there are {total}"
                    )

    assert not problems, (
        "the rule corpus and its indexes disagree:\n  "
        + "\n  ".join(problems)
        + f"\n\nThere are {total} rules. Fix every file named above, not just the first."
    )


def test_every_rule_citation_in_code_resolves() -> None:
    """A comment may only cite a rule that exists.

    A citation to a rule number past the end of the list is unverifiable: nobody can check a
    constraint that is not written down anywhere.
    """
    defined = _defined_rules()
    dangling: list[str] = []
    for path in _code_and_live_docs():
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in _RULE_CITE.finditer(line):
                for number in re.findall(r"\d+", match.group(1)):
                    if int(number) not in defined:
                        rel = path.relative_to(REPO)
                        dangling.append(f"{rel}:{lineno} cites rule {number}")
    assert not dangling, "citations with no rule behind them:\n" + "\n".join(dangling)


def test_plex_sections_are_never_resolved_by_title() -> None:
    """``library.section(title)`` is banned in ``src/`` outright.

    Two libraries can share a title, and the first match silently wins, so a removal built on
    a title lookup can address the wrong library. ``sectionByID`` is the only resolver allowed.
    """
    offenders = [
        f"{p.relative_to(REPO)}:{n}"
        for p in SRC.rglob("*.py")
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if "library.section(" in _strip_prose(line)
    ]
    assert not offenders, "resolve Plex sections by key, never by title:\n" + "\n".join(offenders)


#: Every spelling an *arr, Seerr or list payload uses for an external id. Reading one of these
#: off a payload is an identity read, and it must go through ``identity.ExternalIds.of``.
_ID_PAYLOAD_KEYS = frozenset({"imdbId", "ImdbId", "tmdbId", "TmdbId", "tvdbId", "TvdbId"})

#: How many of those literals ``src/`` holds, reconciled by hand against the files. Counting
#: the population the ban itself scans matters because a flag-shaped assertion alone cannot
#: tell a compliant site from one the parse silently missed.
ID_PAYLOAD_KEY_READS = 23

#: Reads exempted from the identity-read requirement, classified here in writing.
_NOT_AN_IDENTITY_READ = {
    # Radarr's import-exclusion list, matched against itself. Both sides read this raw key off
    # the same instance, and ``tmdb_id == 0`` is the sentinel for "no id" that already stops
    # the send from deleting anything. Routing it through ExternalIds.of would only change the
    # spelling, since no cross-system id lookup happens here.
    ("services/executor.py", "tmdbId"),
    # A query parameter's name, never a read.
    ("clients/arr.py", "tmdbId"),
}

#: How many reads ``_NOT_AN_IDENTITY_READ`` actually exempts. The set is keyed on (file, key)
#: alone, so a count is what stops a third read in an already-listed file from silently
#: inheriting the exemption.
EXEMPTED_ID_KEY_READS = 3


def _is_external_ids_of(func: ast.expr) -> bool:
    """Is this call ``ExternalIds.of(...)``, however the module spells the import?"""
    if not (isinstance(func, ast.Attribute) and func.attr == "of"):
        return False
    owner = func.value
    if isinstance(owner, ast.Attribute):  # identity.ExternalIds.of / reaper...ExternalIds.of
        return owner.attr == "ExternalIds"
    return isinstance(owner, ast.Name) and owner.id == "ExternalIds"


def _id_key_reads(source: str) -> list[tuple[int, str, bool]]:
    """``(line, key, went_through_the_door)`` for every id-key literal in one module.

    Parsed with the ``ast`` module instead of matched on text, because the calls span several
    lines and sit inside comprehensions and argument lists that a regex anchored on a delimiter
    cannot reliably follow. Anything lexically inside an ``ExternalIds.of(...)`` call counts as
    through the door, so a multi-line call and a nested ``.get`` both pass.
    """
    tree = ast.parse(source)
    guarded: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _is_external_ids_of(node.func):
            guarded.update(id(inner) for inner in ast.walk(node))
    return [
        (node.lineno, node.value, id(node) in guarded)
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in _ID_PAYLOAD_KEYS
    ]


def test_every_external_id_read_goes_through_the_sentinel_filter() -> None:
    """An external id read must go through ``ExternalIds.of``, which filters sentinel values.

    Some sources emit ``tt0000000`` or ``tt0`` for "unknown". Because that value is truthy, a
    raw ``imdbId`` carried onto a stored or in-memory record shadows the cleaned id Plex
    actually matched wherever code falls back with ``item.imdb_id or item.plex_imdb_id``.
    Filtering the value at the read is what stops a new unfiltered site from ever landing.
    """
    scanned = 0
    exempted = 0
    offenders: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()
        for lineno, key, guarded in _id_key_reads(path.read_text(encoding="utf-8")):
            scanned += 1
            if guarded:
                continue
            if (rel, key) in _NOT_AN_IDENTITY_READ:
                exempted += 1
                continue
            offenders.append(f"src/reaper/{rel}:{lineno} reads {key!r} raw")
    assert not offenders, "read external ids through identity.ExternalIds.of:\n" + "\n".join(
        offenders
    )
    assert scanned == ID_PAYLOAD_KEY_READS, (
        f"src/ holds {scanned} external-id key literals, not {ID_PAYLOAD_KEY_READS}. Reconcile "
        "the count by hand and update ID_PAYLOAD_KEY_READS: a ban with no count cannot tell a "
        "compliant reader from one that dropped out of the walk."
    )
    # The exemption is keyed on (file, key), so it waves through every `tmdbId` read in
    # `executor.py`, however many exist, not just the two current ones. Counting them here is
    # what stops a third, unexamined read from landing in the module that sends the delete.
    assert exempted == EXEMPTED_ID_KEY_READS, (
        f"{exempted} external-id reads are exempt, not {EXEMPTED_ID_KEY_READS}. A new one in a "
        "file already named in _NOT_AN_IDENTITY_READ is waved through by the key alone, so it "
        "is classified here in writing or it goes through identity.ExternalIds.of."
    )


def test_the_external_id_matcher_reads_every_spelling_it_claims() -> None:
    """Proves the parser above matches every call shape it claims to catch, and no others.

    It accepts a call however the module imports ``ExternalIds`` and however the arguments are
    wrapped. It rejects a bare payload read, and it rejects the bare constructor call, which
    applies no filter at all, the near miss a matcher keyed only on the name would wave through.
    """
    accepted = [
        'x = identity.ExternalIds.of(imdb=m.get("imdbId"), tmdb=m.get("tmdbId"))',
        'x = ExternalIds.of(tvdb=s.get("tvdbId"))',
        'x = identity.ExternalIds.of(\n    imdb=s.get("imdbId"),\n    tvdb=s.get("tvdbId"),\n)',
        'ids = [identity.ExternalIds.of(imdb=w.get("imdbId")).imdb for w in work]',
    ]
    rejected = [
        'x = m.get("imdbId") or None',
        'x = int(s["tvdbId"]) if s.get("tvdbId") else None',
        'x = identity.ExternalIds(imdb=m.get("imdbId"))',
        'log.debug("scan", imdb_id=m.get("imdbId"))',
    ]
    for source in accepted:
        reads = _id_key_reads(source)
        assert reads, f"the matcher saw no id key at all in: {source}"
        assert all(guarded for _, _, guarded in reads), f"wrongly flagged: {source}"
    for source in rejected:
        reads = _id_key_reads(source)
        assert reads, f"the matcher saw no id key at all in: {source}"
        assert not any(guarded for _, _, guarded in reads), f"wrongly cleared: {source}"


#: Every .py file under ``tests/``, reconciled by hand. A ban over this walk passes on an
#: empty one, so the count is what notices a walk that stopped reading the tree.
_EXPECTED_TEST_MODULES = 136


def _src_python() -> list[Path]:
    """Every .py file under ``src/reaper``, at least ``_EXPECTED_SOURCE_MODULES`` of them."""
    files = sorted(SRC.rglob("*.py"))
    assert len(files) >= _EXPECTED_SOURCE_MODULES, (
        f"want {_EXPECTED_SOURCE_MODULES}+ .py files under src/reaper/, got {len(files)}. "
        "If you deleted some, lower _EXPECTED_SOURCE_MODULES. If you did not, the walk "
        "lost part of the tree and every ban built on it passes on what it cannot see."
    )
    return files


def _test_python() -> list[Path]:
    """Every .py file under ``tests/``, at least ``_EXPECTED_TEST_MODULES`` of them."""
    files = sorted(TESTS.rglob("*.py"))
    assert len(files) >= _EXPECTED_TEST_MODULES, (
        f"expected at least {_EXPECTED_TEST_MODULES} .py files under tests/, walked {len(files)}. "
        "If you deleted some, lower _EXPECTED_TEST_MODULES. If you did not, the walk "
        "lost part of the tree and every ban built on it passes on what it cannot see."
    )
    return files


def test_no_bare_exception_assertions_in_tests() -> None:
    """A test asserts the domain error and its message, never ``pytest.raises(Exception)``.

    A bare ``Exception`` assertion passes even when the code raises something unrelated, such
    as the ``AttributeError`` from a refactor that broke the path under test.
    """
    offenders = [
        f"{p.relative_to(REPO)}:{n}"
        for p in _test_python()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"pytest\.raises\(\s*Exception\s*[,)]", _strip_prose(line))
    ]
    assert not offenders, "assert the domain error, not bare Exception:\n" + "\n".join(offenders)


# The ids a fixture may carry. IMDb numbers titles from ``tt0000001`` up, so a low number
# reads as a placeholder and any other seven-digit number points at a real film or show.
_PLACEHOLDER_IMDB_ID = re.compile(r"tt(?:000\d{4}|1234567|9999999)")


def test_fixtures_carry_no_real_imdb_id() -> None:
    """A test names an invented title and an invented id, never a real film or show.

    Nothing identifying lives in the tree. A real id in a fixture points at a real title,
    and the comment beside it usually names that title (#950).
    """
    offenders = [
        f"{p.relative_to(REPO)}:{n}: {m.group()}"
        for p in [*_test_python(), *_src_python()]
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        for m in re.finditer(r"tt\d{7}", line)
        if not _PLACEHOLDER_IMDB_ID.fullmatch(m.group())
    ]
    assert not offenders, "swap in a placeholder id (tt000NNNN):\n" + "\n".join(offenders)


#: A client constructor, a module-level request, or the stdlib's one-shot opener. An aliased
#: or from-import of an HTTP library counts too, because the other patterns match the
#: library's own name.
_HTTP_SITE = re.compile(
    r"^\s*import\s+(?:httpx2?|requests)\s+as\b"
    r"|^\s*from\s+(?:httpx2?|requests)(?:\.\w+)*\s+import\b"
    r"|\b(?:httpx2?|requests)\.(?:Async)?(?:Client|Session)\s*\("
    r"|(?<![\w.])(?:httpx2?|requests)\.(?:get|post|put|patch|delete|head|options|request|stream)"
    r"\s*\("
    r"|\burlopen\s*\("
)

#: The two sanctioned HTTP sites outside ``clients/``, and how many each holds. Discord's
#: webhook URL embeds a per-operator secret path the guard's allow-list cannot express. The
#: launcher probes this process's own health route over loopback with no credentials.
_SANCTIONED_HTTP = {"src/reaper/notify/discord.py": 1, "src/reaper/launcher.py": 1}


def test_http_is_only_sent_from_clients() -> None:
    """Every HTTP client is built, and every one-shot request is sent, inside ``clients/``.

    The shared clients install the transport guard. A client built anywhere else, or a bare
    ``httpx2.post(...)`` or ``urlopen(...)``, carries no guard, so a mutating call from it
    could leave without an armed host or a journalled intent.
    """
    offenders: list[str] = []
    sanctioned: Counter[str] = Counter()
    for p in _src_python():
        if p.relative_to(SRC).parts[0] == "clients":
            continue
        rel = p.relative_to(REPO).as_posix()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if _HTTP_SITE.search(_strip_prose(line)):
                if rel in _SANCTIONED_HTTP:
                    sanctioned[rel] += 1
                else:
                    offenders.append(f"{rel}:{n}")
    assert not offenders, "send HTTP only through a client in src/reaper/clients/:\n" + "\n".join(
        offenders
    )
    assert dict(sanctioned) == _SANCTIONED_HTTP, (
        f"the sanctioned HTTP sites moved: found {dict(sanctioned)}, expected "
        f"{_SANCTIONED_HTTP}. A new site in a sanctioned file is not covered by its exception. "
        "Move it into clients/. A site that vanished means the matcher stopped seeing it."
    )


def test_the_admin_password_lockout_is_reached_through_one_function() -> None:
    """Only ``api/deps.py`` may reach the admin-password lockout or the verify call.

    Four routes ask for the admin password before doing something consequential. Each one
    needs the same four steps: check the lockout, verify the password, record the failure, and
    clear both keys on success. A route that copies these steps by hand can easily drop
    ``record_success``, since no route-level test reaches it directly, and the gap costs the
    operator a real lockout later.

    So the ban targets the function names instead of relying on anyone reading this comment: a
    route that cannot call the throttle or the verify function cannot get the steps wrong. Both
    names are banned, not just one. Banning ``password_throttle`` alone would still allow a
    route to call ``admin_password.verify`` directly, skipping every one of the four steps, and
    every one of these routers already imports that module, so it is the easier mistake to make.

    The matcher is a substring test over ``_strip_prose``, so it catches the dotted form
    (``ratelimit.password_throttle.record_failure(...)``), the fully qualified form, and an
    ``import ... as`` rebinding at the import line. It cannot catch a name assembled at
    runtime, such as ``getattr(ratelimit, "password_" + "throttle")``.
    """
    allowed = {
        "password_throttle": {SRC / "auth" / "ratelimit.py", SRC / "api" / "deps.py"},
        "admin_password.verify": {SRC / "api" / "deps.py"},
    }
    offenders = [
        f"{p.relative_to(REPO)}:{n}  {banned}"
        for banned, exempt in allowed.items()
        for p in SRC.rglob("*.py")
        if p not in exempt
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if banned in _strip_prose(line)
    ]
    assert not offenders, (
        "reach the admin-password gate through reaper.api.deps.require_admin_password, "
        "which is the whole ritual -- lockout check, verify, record the failure, clear both "
        "keys on success -- rather than spelling any part of it again (rule 11/98):\n"
        + "\n".join(sorted(offenders))
    )


def test_the_comparison_form_of_a_name_is_one_derivation() -> None:
    """``reaper.text.fold`` is the one trim-then-casefold every name comparison uses.

    This bans only the composite call, ``.strip().casefold()`` written out again. A bare
    ``.casefold()`` on a value the caller already stripped is not an offender:
    ``fields._split_csv``, ``fields._shared``, and ``list_config._clean_config`` all read
    input their caller stripped, so folding it again would look identical to calling ``fold``.

    What this cannot catch: a new site written as a bare ``.casefold()`` on unstripped input,
    or as ``.strip().lower()``. Several sites use ``.strip().lower()`` deliberately, for values
    that must stay case-sensitive apart from case itself, such as env tokens, hostnames, media
    types, and hex colors, plus file paths (see ``identity.to_basename`` and ``to_segments``
    for why lowercase is correct there).

    ``alembic/`` is out of scope, since those migration files are frozen once written.
    """
    offenders = [
        f"{p.relative_to(REPO)}:{n}"
        for p in SRC.rglob("*.py")
        if p != SRC / "text.py"
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if ".strip().casefold()" in _strip_prose(line)
    ]
    assert not offenders, (
        "call reaper.text.fold instead of spelling .strip().casefold() again -- one "
        "derivation, because a name folded on one side of a comparison and not the other "
        "stops matching and says nothing (rule 88):\n" + "\n".join(offenders)
    )


# The set form, ``PRAGMA journal_mode=WAL``, never the read at db/session.py:49. The read is
# how the boot log says which mode the database settled on; the set is what writes.
_JOURNAL_MODE_SET = re.compile(r"PRAGMA\s+journal_mode\s*=", re.IGNORECASE)
#: One site, ``db.session._configure_sqlite``. Pinned as a count as well as a file set, because
#: a file set alone cannot tell a second site inside the same module from none.
_JOURNAL_MODE_SET_SITES = 1


def test_the_journal_mode_pragma_is_set_in_exactly_one_module() -> None:
    """``PRAGMA journal_mode=WAL`` writes to the file it is pointed at.

    Setting it flips and persists two header bytes, so the app may only issue this pragma
    against a database Reaper owns. Three sqlite connections in ``src/`` deliberately issue no
    journal pragma, because each reads or writes a file nobody has verified yet:
    ``db.schema_gate.stored_revision`` reads the database unpacked from an operator-supplied
    ``.reaper`` file, before the schema is checked and before the operator confirms the
    restore, and ``restore``'s ``_force_destructive_off`` and ``_purge_auth_state`` run on that
    same staged file a moment later. Adding the set to any of them would turn a read of an
    unverified file into a write against it.

    The matcher takes any casing and any spacing around the ``=``, and it strips backticked
    spans first, so a comment that quotes the pragma is not an offender (``db/session.py``
    itself has two occurrences and only one is code). It cannot see a pragma assembled at
    runtime, such as ``"PRAGMA " + name``, and nothing in the tree does that today. ``tests/``
    is excluded on purpose: ``test_startup_log.py`` sets ``journal_mode=DELETE`` to drive the
    boot log's WAL check.
    """
    sites = [
        f"{p.relative_to(REPO)}:{n}"
        for root in (SRC, REPO / "alembic")
        for p in sorted(root.rglob("*.py"))
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if _JOURNAL_MODE_SET.search(_strip_prose(line))
    ]
    files = {site.rsplit(":", 1)[0] for site in sites}
    assert files == {"src/reaper/db/session.py"} and len(sites) == _JOURNAL_MODE_SET_SITES, (
        "PRAGMA journal_mode=WAL writes the database it is pointed at, so only "
        "db.session._configure_sqlite may issue it. Sites found:\n  "
        + "\n  ".join(sites)
        + "\n\nA connection that reads or writes an operator-supplied backup "
        "(db/schema_gate.py, services/restore.py) must not adopt the app's pragma set: that "
        "would write to an artifact the rule 74 gate has not verified yet."
    )


def _busy_timeout_files() -> list[Path]:
    """The two roots both busy-timeout walks read, the same pair the journal-mode gate reads.

    ``alembic/`` is in scope because the migration engine opens its own connections, and
    ``env.py``'s connect hook is the natural place to handle a migration that hits a locked
    database. Scoping this to ``src/`` alone would let a declaration there pass both gates
    unnoticed.
    """
    return [p for root in (SRC, REPO / "alembic") for p in sorted(root.rglob("*.py"))]


def _busy_timeout_prose(path: Path) -> str:
    """One line of prose per file: comment markers dropped, then whitespace collapsed.

    Comment markers are dropped before whitespace is collapsed, so a passage that wraps across
    two ``#`` lines still reads as one sentence. Collapsing without dropping the markers first
    would split a phrase like "the 5s busy timeout" across a comment break into "busy # timeout",
    which a reformat could do to any passage at any time.
    """
    return re.sub(r"\s+", " ", re.sub(r"(?m)^\s*#+:? ?", " ", path.read_text(encoding="utf-8")))


#: A quoted busy timeout is a seconds figure and an anchor, either the pragma's name or a
#: ``db.session`` citation, appearing in either order in the same sentence, within 120
#: characters of each other. Both anchor forms are needed: some passages cite ``db.session``
#: but never name the pragma (``scan_runner.scan_running``, ``scheduler.sweep_old_snapshots``),
#: and one names the pragma but never cites ``db.session`` (``imdb_dataset.load``, which is
#: about ``cache.db``, whose engine uses the same ``_configure_sqlite``).
#:
#: Accepted spellings include a backtick-quoted ``busy_timeout``, a spaced form ("5s busy
#: timeout"), the file citation ``db/session.py``, a passage split across two ``#`` comment
#: lines, case-insensitive ``BUSY_TIMEOUT``, and the adjectival form ("5-second"), which matches
#: how most other durations in ``src/`` are written even though no busy-timeout passage uses it
#: yet.
#:
#: Rejected spellings include the figure written in words ("five seconds"), a spaced unit
#: ("5 s"), milliseconds ("5000ms"), "session.py" without "db", a figure more than 120
#: characters from its anchor, and a figure on the far side of a sentence boundary from its
#: anchor. The sentence-boundary rule also skips a period that does not end a sentence, such as
#: inside "i.e." or "e.g.", so an abbreviation between the figure and its anchor does not break
#: the match.
#:
#: The sentence boundary matters because the figure pattern alone would also match unrelated
#: numbers within the 120-character window, such as HTTP status-code plurals (``404s``,
#: ``409s``, ``429s``, ``500s``, ``502s``) or other seconds figures that are not busy-timeout
#: quotes at all.
#:
#: This check bounds proximity, not meaning, so a figure that shares a sentence with an anchor
#: it is not actually about is still collected. In a module with only one anchor, if that
#: unrelated figure appears before the real passage, the real match loses and the module reads
#: as passing even though its real quote is gone. ``scan_runner.scan_running`` has this shape
#: today: one anchor, with its real figure appearing before it in the text.
_BUSY_TIMEOUT_ANCHOR = r"(?:db[./]session|busy[_ ]timeout)"
_BUSY_TIMEOUT_GAP = r"(?:(?!\.\s).){0,120}?"
_BUSY_TIMEOUT_FIGURE = r"\b(\d+)(?:s|-seconds?)\b"
_BUSY_TIMEOUT_QUOTED = re.compile(
    rf"{_BUSY_TIMEOUT_ANCHOR}{_BUSY_TIMEOUT_GAP}{_BUSY_TIMEOUT_FIGURE}"
    rf"|{_BUSY_TIMEOUT_FIGURE}{_BUSY_TIMEOUT_GAP}{_BUSY_TIMEOUT_ANCHOR}",
    re.IGNORECASE,
)
_BUSY_TIMEOUT_PRAGMA = re.compile(r"PRAGMA\s+busy_timeout\s*=\s*(\d+)")

#: Declaring file -> how many ``PRAGMA busy_timeout`` calls it makes. Pinned so a fourth
#: declaration cannot arrive without someone deciding which passages describe it.
_BUSY_TIMEOUT_DECLARATIONS = {
    "src/reaper/db/session.py": 1,
    "src/reaper/services/backup.py": 1,
    "src/reaper/services/retention.py": 1,
}

#: File -> which declaration each of its passages quotes -> how many quote it. The second
#: column matters because three separate declarations exist here, and they are not the same
#: fact: ``db.session._configure_sqlite`` sets 5000 for every app connection,
#: ``retention._compact_sync`` sets 30000 on the connection it opens for ``VACUUM``, and
#: ``backup._build_into`` sets 5000 on its own connection for ``VACUUM INTO``. Backup's figure
#: matches the app's by coincidence, so treating them as one column would tie two unrelated
#: values together as if they had to move in step. Every figure below is read out of the
#: declaration it names, never written here directly.
#:
#: Reconciled by hand against both roots. Counting matters because a set of file names alone
#: cannot show a second passage hiding inside a file that is already listed.
_BUSY_TIMEOUT_PROSE: dict[str, dict[str, int]] = {
    "src/reaper/services/backup.py": {"src/reaper/services/backup.py": 2},
    "src/reaper/services/executor.py": {"src/reaper/db/session.py": 1},
    "src/reaper/services/history_sync.py": {"src/reaper/db/session.py": 1},
    "src/reaper/services/imdb_dataset.py": {"src/reaper/db/session.py": 1},
    "src/reaper/services/retention.py": {
        "src/reaper/db/session.py": 2,
        "src/reaper/services/retention.py": 1,
    },
    "src/reaper/services/scan_runner.py": {"src/reaper/db/session.py": 1},
    "src/reaper/services/scheduler.py": {"src/reaper/db/session.py": 1},
    "src/reaper/services/snapshot.py": {"src/reaper/db/session.py": 1},
}


def test_every_prose_copy_of_the_busy_timeout_states_the_declared_value() -> None:
    """Every prose copy of the busy timeout must match the value it declares.

    ``PRAGMA busy_timeout=5000`` in ``db.session._configure_sqlite`` is how long every app
    connection waits for a write lock, and several passages quote it as the reason something
    else works the way it does. The copy on the deletion path matters most:
    ``executor._commit_journal`` gives the journal two attempts with no sleep between them
    because the timeout already waits inside each attempt. Moving the pragma without updating
    that comment would leave the reasoning silently wrong on the write that records what was
    deleted.

    Two more declarations exist besides the one in ``db.session``, and they are not the same
    value. ``retention._compact_sync`` sets 30000 on the connection it opens for ``VACUUM``,
    and ``backup._build_into`` sets 5000 on its own connection for ``VACUUM INTO``. Backup's
    value matches the app's by coincidence, so its passages are checked against backup's own
    declaration, not against ``db.session``'s. Checking them against ``db.session`` instead
    would tie two unrelated values together as if they had to move in step.

    Every expected figure is read out of the declaration its passage is about, so no number is
    hardcoded here, and a failure names each file that needs a fix.

    What this cannot catch: a copy that quotes no figure at all, and a copy that spells the
    value in words instead of digits, such as "five seconds". ``imdb_dataset.load`` restates
    its own figure ("wait out the timeout", right after its own "5s ``busy_timeout``") rather
    than adding a second one, which is why it is not double-counted. The comparison within one
    file is a multiset, so two passages that swapped figures with each other would still pass;
    only ``retention.py`` quotes more than one declaration today. ``docs/LEARNINGS.md`` quotes
    both timeouts and is deliberately excluded, since it records a value measured at a past
    point in time, and rewriting it to match a later default would falsify that record.
    """
    declared: dict[str, list[str]] = {}
    for path in _busy_timeout_files():
        seconds = [
            str(int(m.group(1)) // 1000)
            for m in _BUSY_TIMEOUT_PRAGMA.finditer(path.read_text(encoding="utf-8"))
        ]
        if seconds:
            declared[str(path.relative_to(REPO))] = seconds
    assert {rel: len(s) for rel, s in declared.items()} == _BUSY_TIMEOUT_DECLARATIONS, (
        "the busy timeout is declared in:\n  "
        + "\n  ".join(f"{rel}, {len(s)}x" for rel, s in sorted(declared.items()))
        + "\n\nEach declaration is its own value with its own prose, so add it to "
        "_BUSY_TIMEOUT_DECLARATIONS and say in _BUSY_TIMEOUT_PROSE which passages quote it."
    )

    unknown = {src for cols in _BUSY_TIMEOUT_PROSE.values() for src in cols} - declared.keys()
    assert not unknown, f"_BUSY_TIMEOUT_PROSE quotes declarations that do not exist: {unknown}"
    expected = {
        rel: sorted(declared[src][0] for src, count in cols.items() for _ in range(count))
        for rel, cols in _BUSY_TIMEOUT_PROSE.items()
    }

    quoted: dict[str, list[str]] = {}
    for path in _busy_timeout_files():
        figures = [
            before or after
            for before, after in _BUSY_TIMEOUT_QUOTED.findall(_busy_timeout_prose(path))
        ]
        if figures:
            quoted[str(path.relative_to(REPO))] = figures

    offenders = [
        f"{rel} quotes {', '.join(f + 's' for f in sorted(figures))}, expected "
        + ", ".join(
            f"{declared[src][0]}s x{count} from {src}"
            for src, count in sorted(_BUSY_TIMEOUT_PROSE[rel].items())
        )
        for rel, figures in sorted(quoted.items())
        if rel in _BUSY_TIMEOUT_PROSE and sorted(figures) != expected[rel]
    ]
    offenders += [
        f"{rel} no longer quotes it" for rel in sorted(_BUSY_TIMEOUT_PROSE.keys() - quoted.keys())
    ]
    offenders += [
        f"{rel} is a new copy" for rel in sorted(quoted.keys() - _BUSY_TIMEOUT_PROSE.keys())
    ]
    assert not offenders, (
        f"{len(declared)} modules declare a busy timeout ("
        + ", ".join(f"{rel} at {s[0]}s" for rel, s in sorted(declared.items()))
        + ") and these files restate one of them in prose:\n  "
        + "\n  ".join(offenders)
        + "\n\nCorrect every one in the same change, or give the new file its own row in "
        "_BUSY_TIMEOUT_PROSE naming which declaration it quotes. "
        "src/reaper/services/executor.py's copy is the reason the journal write takes two "
        "attempts with no sleep between them."
    )


# Reaper-owned identifiers and prose are American English. The allowlist covers names owned
# by someone else and spelled British at the source, which keep their real spelling.
_BRITISH = re.compile(
    r"\b(colour|behaviour|judgement|grey|licence|centre|normalise|serialise|recognise"
    r"|cancelled|labelled|artefact|defence|honour|analyse|catalogue)\w*",
    re.IGNORECASE,
)
_SANCTIONED = re.compile(r"CancelledError|\.cancelled\(\)|aria-label(?:ledby)?")


def test_american_english_everywhere() -> None:
    """Identifiers, comments, and operator copy are American English.

    The exceptions are names owned by someone else: ``asyncio.CancelledError`` and the ARIA
    ``aria-labelledby`` attribute keep their real spelling.
    """
    offenders: list[str] = []
    # The English catalog joins the walk, since it holds the operator copy the components
    # read at render time. Its translator notes join it too: they are prose written for a
    # translator rather than operator copy, but the same American-English rule binds them. A
    # translated catalog or manual is the one thing this gate leaves alone, because a French
    # manual is written in French.
    for path in [
        *_code_and_live_docs(),
        FRONTEND_SRC / "locales" / "en" / "ui.json",
        FRONTEND_SRC / "locales" / "en" / "ui.notes.json",
    ]:
        # This file spells every banned word once, in the pattern above.
        if path.resolve() == SELF or _is_translated_copy(path):
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            stripped = _SANCTIONED.sub("", line)
            for match in _BRITISH.finditer(stripped):
                offenders.append(f"{path.relative_to(REPO)}:{lineno} -> {match.group(0)}")
    assert not offenders, "use the American spelling:\n" + "\n".join(offenders)


def test_the_translated_copy_exemption_reads_both_layouts() -> None:
    """Rule 147: the exemption above is run against the paths it accepts and the ones it rejects.

    A catalog is a directory per tag under ``locales/``. A manual is a directory per tag under
    ``docs/content/``, beside the English files that sit in ``content/`` itself.
    """
    locales = FRONTEND_SRC / "locales"
    content = FRONTEND_SRC / "docs" / "content"
    assert _is_translated_copy(locales / "pt-BR" / "ui.json")
    assert _is_translated_copy(content / "de" / "index.ts")
    assert not _is_translated_copy(locales / "en" / "ui.json")
    assert not _is_translated_copy(content / "en" / "index.ts")
    assert not _is_translated_copy(content / "overview.ts")
    assert not _is_translated_copy(FRONTEND_SRC / "components" / "de.tsx")


def test_dynamic_favicon_link_is_declared_last() -> None:
    """Rule 69: the icon the app rewrites at runtime is the last icon link in index.html.

    When two icons are equally appropriate the HTML spec lets the browser take the last one,
    so a static fallback declared after ``#favicon`` pins the stale default forever.
    """
    html = (REPO / "frontend" / "index.html").read_text(encoding="utf-8")
    icon_links = [
        m.group(0) for m in re.finditer(r"<link[^>]*rel=\"[^\"]*icon[^\"]*\"[^>]*>", html)
    ]
    assert icon_links, "expected at least one icon link in index.html"
    assert 'id="favicon"' in icon_links[-1], (
        "the runtime-rewritten #favicon link must be declared last; found:\n"
        + "\n".join(icon_links)
    )


def test_dev_proxy_target_follows_the_api_port() -> None:
    """``REAPER_PORT`` moves the dev API, so it has to move the proxy sitting in front of it too.

    ``scripts/dev-local.sh`` uses ``REAPER_PORT`` to run a second instance, such as a parallel
    agent session or a PR test drive, and passes it to uvicorn. If
    ``frontend/vite.config.ts`` hardcoded its ``/api`` target instead, the API would come up
    correctly on the new port while every call through Vite failed, since the proxy would
    still point at the old one.

    Both halves are checked here because either one alone is silently useless: a config
    reading a variable nothing exports, and a script exporting a variable nothing reads, each
    look correct on its own line. This is one fact stated in two files, so neither may move
    without the other.
    """
    config = (REPO / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    assert "process.env.REAPER_PORT" in config, (
        "frontend/vite.config.ts must take its /api proxy target from REAPER_PORT, "
        "which scripts/dev-local.sh passes to uvicorn and to this process"
    )
    assert re.search(r"target:\s*`http://127\.0\.0\.1:\$\{", config), (
        "the /api proxy target must interpolate the port rather than hardcode one; "
        "a literal here defeats REAPER_PORT in scripts/dev-local.sh"
    )

    script = (REPO / "scripts" / "dev-local.sh").read_text(encoding="utf-8")
    lines = script.splitlines()
    launches = [i for i, line in enumerate(lines) if "npm --prefix frontend run dev" in line]
    assert launches, "expected scripts/dev-local.sh to launch the Vite dev server"
    for i in launches:
        window = "\n".join(lines[max(0, i - 3) : i + 1])
        assert "REAPER_PORT=" in window, (
            f"scripts/dev-local.sh:{i + 1} starts Vite without passing REAPER_PORT, so "
            "frontend/vite.config.ts cannot point the /api proxy at the API this script "
            "just started on that port"
        )


# Spellings that turn Vite's port strictness back off: the config field ``strictPort: false``,
# and the two CLI forms a launcher can pass, ``--strictPort false`` and ``--no-strictPort``. It
# reads the value, so quoting and spacing do not matter, and it cannot match ``--strictPort``
# alone, which is the form that turns it ON.
_STRICT_PORT_OFF = re.compile(r"(?:--no-strictPort\b|strictPort[\"'\s:=]+false\b)")


def test_the_vite_dev_server_refuses_a_taken_port() -> None:
    """A dev server that cannot have the port it was told to use must say so, not pick another.

    Vite's ``strictPort`` defaults to false, so next to a running instance it silently moves to
    the next free port and only logs the change itself. A launcher that also omits
    ``REAPER_PORT`` then proxies ``/api`` to the first instance's API. The result is a UI
    serving this tree's code over a different backend, with every request still answering
    successfully, so a person verifying a change end to end could be looking at a build that
    does not contain it. This is quieter and more dangerous than the proxy pointing at nothing,
    which at least fails visibly.

    This check reads one file instead of walking every launch site, unlike a per-launcher flag
    such as ``--no-proxy-headers``, because ``strictPort`` lives in
    ``frontend/vite.config.ts``, which every launcher goes through: ``.claude/launch.json``,
    the verify skill's manual boot, ``README.md``, and ``scripts/dev-local.sh``. So the config
    file is the whole population to check, though a launcher could still override the setting
    back off, which is the second half this test also checks for across the whole repo.
    """
    config = (REPO / "frontend" / "vite.config.ts").read_text(encoding="utf-8")
    assert re.search(r"strictPort:\s*true", config), (
        "frontend/vite.config.ts must set `strictPort: true` on `server`, or a second dev "
        "server silently binds another port and proxies /api to the first instance's API"
    )

    overrides = [
        f"{path.relative_to(REPO)}:{lineno} -> {line.strip()}"
        for path, text in _repo_text_files()
        for lineno, line in enumerate(text.splitlines(), 1)
        if _STRICT_PORT_OFF.search(line)
    ]
    assert not overrides, (
        "a launcher turns Vite's port strictness back off, which re-opens #239 there even "
        "though frontend/vite.config.ts sets it:\n" + "\n".join(overrides)
    )


_PRESETS_TS = FRONTEND_SRC / "components" / "policyPresets.ts"
#: The ``Pick<ProfileSettings, ...>`` union naming the fields a preset writes. Read as the
#: whole declaration up to its ``>;`` and picked apart inside, rather than anchored on a
#: delimiter one spelling happens to put there: the union is comment-interleaved, so a
#: per-line matcher would be reading prose. ``|`` is the only separator TypeScript allows here.
_PRESET_CAPS_TYPE = re.compile(r"PresetCaps\s*=\s*Pick<\s*ProfileSettings\s*,(.*?)>;", re.DOTALL)
_TS_LITERAL = re.compile(r'"(\w+)"')
#: ``caps: { ... }`` holds no nested braces, so the character class is the whole parser, and a
#: nested one would fail loudly here rather than silently truncate the block.
_PRESET_CAPS = re.compile(r"caps:\s*\{([^{}]*)\}")
_CAPS_FIELD = re.compile(r"^\s*(\w+):\s*([\w_]+),")
#: Cautious, Balanced, Aggressive. Pinned because a flag-shaped assertion cannot tell a preset
#: that validates from one this parser stopped collecting, since both would read green.
_EXPECTED_PRESETS = 3


def test_a_caps_preset_writes_every_field_its_validator_reads() -> None:
    """A starting point may not build a combination the operator is refused for choosing.

    Each preset sets ``caps_enabled: true``, which activates
    ``policy._run_cap_within_rolling_cap`` (it returns early while caps are off). The preset
    then merges its fields into the operator's stored settings rather than replacing them, so
    any cap it does not name keeps the operator's existing value. A preset with an incomplete,
    hand-maintained field list can therefore combine its own values with an old operator value
    into a setting the validator rejects.

    The missing field is the defect, not the values it carries: deleting a field from a preset
    leaves ``ProfileSettings`` supplying its own default, so testing each preset in isolation
    passes even on the exact mutation this test exists to catch. So the expected field list is
    derived from the validator's own source instead of hand copied, and the resulting values
    are then run through the real validator, to also catch a preset carrying a combination
    that is illegal on its own.
    """
    import inspect

    from reaper.engine.policy import ProfileSettings

    validator = inspect.getsource(ProfileSettings._run_cap_within_rolling_cap)  # type: ignore[arg-type]
    reads = {
        name
        for name in re.findall(r"self\.(\w+)", validator)
        if name in ProfileSettings.model_fields
    }
    assert reads, "parsed no fields out of _run_cap_within_rolling_cap -- the matcher is stale"

    text = _PRESETS_TS.read_text(encoding="utf-8")
    declaration = _PRESET_CAPS_TYPE.search(text)
    assert declaration, f"no `PresetCaps = Pick<ProfileSettings, ...>` in {_PRESETS_TS.name}"
    written = set(_TS_LITERAL.findall(declaration.group(1)))

    missing = sorted(reads - written)
    assert not missing, (
        "ProfileSettings._run_cap_within_rolling_cap reads fields no preset writes, so "
        f"applying a preset can trip it on a stored value the operator was allowed to save: "
        f"{', '.join(missing)}.\nAdd each to PresetCaps in "
        f"{_PRESETS_TS.relative_to(REPO)} and give every preset a value."
    )

    blocks = _PRESET_CAPS.findall(text)
    assert len(blocks) == _EXPECTED_PRESETS, (
        f"expected {_EXPECTED_PRESETS} preset caps blocks in "
        f"{_PRESETS_TS.relative_to(REPO)}, found {len(blocks)}. If a preset was added, bump "
        "the number; if not, one stopped matching and is no longer being validated."
    )
    for block in blocks:
        caps: dict[str, object] = {}
        for line in block.splitlines():
            field = _CAPS_FIELD.match(line)
            if not field:
                continue  # a blank line or a `//` comment
            name, raw = field.group(1), field.group(2)
            caps[name] = raw == "true" if raw in ("true", "false") else int(raw.replace("_", ""))
        assert caps, f"parsed no fields out of a caps block in {_PRESETS_TS.relative_to(REPO)}"
        # A ValidationError here is the defect, stated by the server in its own words.
        ProfileSettings(**caps)


# ``pkill``/``killall`` select processes by pattern, which is machine-wide: nothing in the
# pattern distinguishes this dev instance from a parallel one. ``pgrep`` only counts when the
# same line goes on to kill it (``pgrep -f x | xargs kill``); read alone, it is a status check
# and needs no scope.
#
# Accepted spellings: ``pkill -f x``, ``pkill -9 -f x``, ``killall x``, a leading path
# (``/usr/bin/pkill``), a ``sudo`` prefix, and ``pgrep -f x | xargs kill``. It reads the
# command word, so flags, quoting and argument order do not matter. A kill assembled through a
# variable (``K=pkill; $K x``) or routed through ``ps | awk | xargs kill`` would need this
# matcher widened, since nothing in this tree is spelled that way today.
# The lookbehind excludes word characters and ``-`` but keeps ``/`` out of that class, so
# ``/usr/bin/pkill`` still counts as a kill while ``uv-pkill`` does not. Adding ``/`` to that
# class would silently exempt every absolute invocation.
_PATTERN_KILL = re.compile(r"(?<![\w-])(?:pkill|killall)(?![\w-])")
_PGREP = re.compile(r"(?<![\w-])pgrep(?![\w-])")
_KILL_WORD = re.compile(r"(?<![\w-])kill(?![\w-])")
# A shell comment, so prose about a kill is not read as one. ``#`` must open a word, which is
# the shell's own rule. A ``#`` inside a quoted string that happens to follow a space is read
# as a comment here. That can only hide a real kill, never invent one, and the pinned count
# below is what notices a member going missing.
_SHELL_COMMENT = re.compile(r"(?:^|\s)#.*$")
# ``$API_PORT``, ``${WEB_PORT}``, ``$REAPER_PORT``.
_PORT_VAR = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*PORT\b")


def _selects_processes_by_pattern(line: str) -> bool:
    """Whether this shell line kills processes chosen by pattern rather than by port or pid."""
    code = _SHELL_COMMENT.sub("", line)
    if _PATTERN_KILL.search(code):
        return True
    return bool(_PGREP.search(code) and _KILL_WORD.search(code))


#: ``docker-entrypoint.sh``, ``scripts/dev-local.sh``, ``scripts/log-instructions-loaded.sh``,
#: ``scripts/try-image.sh``, ``scripts/worktree-setup.sh``.
_EXPECTED_SHELL_SCRIPTS = 5
#: In ``dev-local.sh``'s ``stop_all``: the API TERM sweep, the KILL for a survivor of it, and
#: the per-port sweep of any rehearsal proxy's ``uv run`` wrapper. Pinned separately from the
#: script count because the walk and the ban cover different populations: a script that drops
#: out of the walk is absent from both, so a single figure would agree with itself while
#: disagreeing with the tree.
_EXPECTED_PATTERN_KILLS = 3


def test_a_dev_script_kills_only_its_own_ports() -> None:
    """A pattern is not a scope: a kill that selects by name must also name a port.

    A ``pkill -f`` pattern that names only the app, with no port, matches every Reaper API on
    the machine, since ``REAPER_PORT``/``REAPER_WEB_PORT`` are the supported way to run a
    second instance side by side. This can kill an instance a dev script was meant to leave
    alone, and the failure is quiet: only the API dies, a different instance's Vite server
    keeps serving its own port, so the browser still loads the app while every request fails
    against a backend that is gone, which reads as an app bug rather than a dev-script one.

    A port is the only thing in a dev script that tells this instance from a parallel one, so a
    pattern kill has to carry one. Killing by pid or by port is already scoped and is not
    collected here.
    """
    scripts = sorted(p for p, _ in _repo_text_files() if p.suffix == ".sh")
    assert len(scripts) == _EXPECTED_SHELL_SCRIPTS, (
        f"expected {_EXPECTED_SHELL_SCRIPTS} shell scripts, found {len(scripts)}:\n"
        + "\n".join(f"  {p.relative_to(REPO)}" for p in scripts)
        + "\n\nIf you ADDED one, bump the number. If you did not, one dropped out of the walk,\n"
        "and the ban below reads green on a script it can no longer see."
    )

    kills = [
        (path, lineno, line.strip())
        for path in scripts
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _selects_processes_by_pattern(line)
    ]
    assert len(kills) == _EXPECTED_PATTERN_KILLS, (
        f"expected {_EXPECTED_PATTERN_KILLS} pattern-matching process kill(s), "
        f"found {len(kills)}:\n"
        + "\n".join(f"  {p.relative_to(REPO)}:{n} -> {t}" for p, n, t in kills)
        + "\n\nEvery one of them must name a port. Bump the number when you add one."
    )

    unscoped = [
        f"{path.relative_to(REPO)}:{lineno} -> {text}"
        for path, lineno, text in kills
        if not _PORT_VAR.search(text)
    ]
    assert not unscoped, (
        "a kill that selects processes by pattern must name the port it means, or it reaches\n"
        "every instance on the machine and takes a parallel session's API down with it:\n"
        + "\n".join(unscoped)
    )


def test_the_pattern_kill_matcher_reads_every_spelling_it_claims() -> None:
    """Proves the regex above matches every spelling of a pattern kill it claims to catch.

    A matcher anchored on the literal ``pkill -f`` would read only that one exact spelling.
    The rejects are the near misses that must stay out: a kill already scoped by pid, and
    prose describing a kill rather than running one.
    """
    accepted = [
        'pkill -f "uvicorn reaper.main:create_app"',
        "pkill -9 -f uvicorn",
        "  killall uvicorn",
        "/usr/bin/pkill -f x",
        "sudo pkill -f x",
        "pgrep -f uvicorn | xargs kill",
    ]
    rejected = [
        "kill $pids 2>/dev/null || true",
        "  # an unscoped pkill would reach every instance on the machine",
        "pgrep -f uvicorn && log 'still running'",
        'log "stopping :$p ($pids)"',
    ]
    missed = [line for line in accepted if not _selects_processes_by_pattern(line)]
    assert not missed, "the matcher cannot read spellings the ban claims to cover:\n" + "\n".join(
        missed
    )
    false_positives = [line for line in rejected if _selects_processes_by_pattern(line)]
    assert not false_positives, (
        "the matcher collects lines that do not select processes by pattern:\n"
        + "\n".join(false_positives)
    )


# A file inside a log directory: ``$LOG_DIR/``, ``${LOG_DIR}/``, ``$API_LOGDIR/``. The trailing
# separator is what makes this a file rather than the directory: ``mkdir -p "$LOG_DIR"`` and
# ``ls "$LOG_DIR"`` act on the directory itself, which is per-tree on purpose and must not be
# collected. The leading character class accepts zero characters before ``LOG``, which matters
# because a stricter class requiring at least one prefix character would miss the bare
# ``$LOG_DIR`` this tree actually uses, matching nothing and passing without checking anything.
_LOG_DIR_FILE = re.compile(r"\$\{?[A-Za-z0-9_]*LOG_?DIR\}?/")

#: ``API_LOG`` and ``WEB_LOG`` in ``scripts/dev-local.sh``. Pinned because the ban below cannot
#: tell a path that carries its port from one the walk no longer reaches, since both read
#: green. The population is the log-path lines, not the scripts: dev-local.sh dropping out
#: of the walk takes this count to 0, so one figure covers both losses.
_EXPECTED_INSTANCE_LOG_PATHS = 2


def test_a_dev_script_writes_only_its_own_logs() -> None:
    """A per-instance file names the instance: a log path must carry the port that owns it.

    If a log path is keyed to the checkout instead of the port, two instances started from one
    checkout write to the same log file. ``nohup ... > "$API_LOG"`` truncates the file on open,
    so starting a second instance empties the log the first instance is still writing to, and
    the first instance's process keeps appending at a now-stale file offset. Reading logs
    afterward then shows whichever instance opened the file last, with nothing in the output
    saying so, which makes a debugging session trust output from the wrong instance.

    Same class of bug as the unscoped kill above, a dev script acting outside its own scope,
    and the same fix: the port is the only thing that tells this instance from a parallel one.
    """
    scripts = sorted(p for p, _ in _repo_text_files() if p.suffix == ".sh")
    paths = [
        (path, lineno, line.strip())
        for path in scripts
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _LOG_DIR_FILE.search(_SHELL_COMMENT.sub("", line))
    ]
    assert len(paths) == _EXPECTED_INSTANCE_LOG_PATHS, (
        f"expected {_EXPECTED_INSTANCE_LOG_PATHS} log path(s) inside a log dir, "
        f"found {len(paths)}:\n"
        + "\n".join(f"  {p.relative_to(REPO)}:{n} -> {t}" for p, n, t in paths)
        + "\n\nEvery one must name a port. Bump the number when you add one; if you did not add\n"
        "one, a script dropped out of the walk and the ban below no longer reads it."
    )

    unkeyed = [
        f"{path.relative_to(REPO)}:{lineno} -> {text}"
        for path, lineno, text in paths
        if not _PORT_VAR.search(text)
    ]
    assert not unkeyed, (
        "a file under the dev log dir must carry the port of the instance that writes it, or a\n"
        "second instance truncates the first one's log and every later read is of the wrong\n"
        "instance with nothing saying so:\n" + "\n".join(unkeyed)
    )


def test_the_log_path_matcher_reads_every_spelling_it_claims() -> None:
    """Proves the regex above matches every spelling of a log-dir file path it claims to catch.

    The rejects are the near misses that must stay out. Two are the log directory itself,
    which is per-tree by design and would be a false positive if flagged; a gate that fires on
    ``mkdir`` gets deleted. The third is prose about a log path, not a real one.
    """
    accepted = [
        'API_LOG="$LOG_DIR/api-$API_PORT.log"',
        'WEB_LOG="${LOG_DIR}/web-${WEB_PORT}.log"',
        '  nohup cmd > "$LOG_DIR/api.log" 2>&1 &',
        "tail -f $LOG_DIR/*.log",
        'X="$API_LOGDIR/api.log"',
    ]
    rejected = [
        'mkdir -p "$LOG_DIR"',
        '      have="$(ls "$LOG_DIR" 2>/dev/null)"',
        "  # .dev-logs holds one file per port, so $LOG_DIR/api.log would collide",
        'log "data dir: $DATA_DIR"',
    ]
    missed = [line for line in accepted if not _LOG_DIR_FILE.search(_SHELL_COMMENT.sub("", line))]
    assert not missed, "the matcher cannot read spellings the ban claims to cover:\n" + "\n".join(
        missed
    )
    false_positives = [
        line for line in rejected if _LOG_DIR_FILE.search(_SHELL_COMMENT.sub("", line))
    ]
    assert not false_positives, (
        "the matcher collects lines that do not name a file inside the log dir:\n"
        + "\n".join(false_positives)
    )


# Cached for the reason stated above ``_source_files_to_scan``, and this is the walk that costs.
@lru_cache
def _repo_text_files() -> list[tuple[Path, str]]:
    """Every readable text file git considers part of this checkout, with its contents.

    The population comes from git, not from ``rglob``, which honors no ignore file. Gitignored
    directories can sit inside the repo root, and every gate below reads whatever this walk
    hands it. ``.claude/worktrees/`` holds entire copies of other branches as agent worktrees,
    so a raw walk would judge their files as if they belonged to this branch; a worktree's
    ``.git`` is a file, so skipping that name alone would not stop the descent into it.
    ``.claude/review-findings/`` is session handoff scratch. ``.dev-logs/`` holds whatever the
    dev servers last printed, and a stack trace that echoes a uvicorn command line would be
    collected as a launch site by mistake. Reading git's own file list instead of the
    filesystem avoids all three at once, and keeps working the same way when a new one is
    added later. ``--others --exclude-standard`` keeps a file that is created but not yet
    staged, which is the state a gate is most useful in.

    ``cwd=REPO`` matters here. Any path comparison in this walk must use the repo-relative
    path, never ``path.parts`` of the absolute one, because the absolute path also matches the
    worktree the suite happens to be running in, which would skip every file in the tree.
    ``git ls-files`` prints paths relative to the process's own working directory, so running
    it anywhere other than ``REPO`` would make every ``REPO / name`` join name a file that does
    not exist, and ``is_file()`` would drop all of them, leaving the walk empty and silently
    passing.
    """
    # stderr is left inherited, so git's own "not a git repository" reaches whoever ran this.
    listing = subprocess.run(
        # S607: git is resolved off PATH, the same trust as the runner that started this.
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
        cwd=REPO,
        stdout=subprocess.PIPE,
        check=True,
        # ``-z`` lets an odd filename survive the split. Without it, a strict decode would raise
        # on that filename, breaking the walk and every gate built on it.
    ).stdout.decode(errors="surrogateescape")
    found: list[tuple[Path, str]] = []
    for name in listing.split("\0"):
        if not name:
            continue
        path = REPO / name
        # ``--cached`` also names a file deleted from the working tree but still in the index.
        if not path.is_file() or path.resolve() == SELF:
            continue
        try:
            found.append((path, path.read_text(encoding="utf-8")))
        except (UnicodeDecodeError, OSError):
            continue
    return found


def test_the_repo_walk_never_reads_a_gitignored_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Proves the walk never reads a file git ignores, using a tree whose membership is controlled.

    Counting the real checkout would pin a number that moves every time a file is added, so
    this test builds a small tree instead: five files, two of them gitignored. The ignored
    pair is shaped like the failures this check exists to prevent: a directory of session
    scratch, and a log holding a line that a gate would misread as a launch site. Neither is
    reachable from a real branch, so a walk that collects them would fail locally forever
    while staying green in CI, which never has them on disk.

    Each expected file is reached by exactly one git flag, so dropping any flag drops that
    file from the result. ``kept.md`` is staged, so only ``--cached`` reaches it. ``.gitignore``
    is untracked but not ignored, so only ``--others`` reaches it. Dropping
    ``--exclude-standard`` would add the ignored pair back. The non-UTF-8 name exercises
    ``-z`` and the walk's ``surrogateescape`` decode, since a strict decode would raise and
    drop that file out of the walk instead.

    The git environment is scrubbed three ways. ``GIT_DIR`` and ``GIT_WORK_TREE`` take
    priority over ``cwd=``, so an inherited one would make ``git init`` a no-op against a
    different repository and ``git add`` write into that repository's index, letting this test
    pass without proving anything. Clearing every ``GIT_*`` variable stops that.
    ``GIT_CONFIG_GLOBAL`` and ``GIT_CONFIG_SYSTEM`` keep a developer's own
    ``init.templateDir`` setting from seeding ``.git/info/exclude`` on the test's temporary
    repo. ``core.excludesFile`` is pinned inside the temporary repo because its default
    location is ``$XDG_CONFIG_HOME/git/ignore``, which ``--exclude-standard`` reads even with
    no config file involved, and only a repo-level setting can override it.
    """
    for name in [key for key in os.environ if key.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "absent-global"))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(tmp_path / "absent-system"))
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)  # noqa: S607
    subprocess.run(  # noqa: S603 - the one non-literal argument is os.devnull
        ["git", "config", "core.excludesFile", os.devnull],  # noqa: S607
        cwd=tmp_path,
        check=True,
    )
    (tmp_path / ".gitignore").write_text("scratch/\n*.log\n", encoding="utf-8")
    (tmp_path / "kept.md").write_text("source\n", encoding="utf-8")
    (tmp_path / "scratch").mkdir()
    (tmp_path / "scratch" / "handoff.md").write_text("session scratch\n", encoding="utf-8")
    (tmp_path / "noisy.log").write_text(
        'uvicorn reaper.main:create_app --factory --port "8420"\n', encoding="utf-8"
    )
    odd = os.fsdecode(b"caf\xe9.md")
    (tmp_path / odd).write_text("a name git prints as raw bytes\n", encoding="utf-8")
    subprocess.run(["git", "add", "kept.md"], cwd=tmp_path, check=True)  # noqa: S607

    global REPO
    real, REPO = REPO, tmp_path
    _repo_text_files.cache_clear()
    try:
        found = {path.relative_to(tmp_path).as_posix() for path, _ in _repo_text_files()}
    finally:
        REPO = real
        _repo_text_files.cache_clear()

    assert found == {".gitignore", "kept.md", odd}, found


# Every real invocation of the app carries ``--factory``, because ``create_app`` is a factory
# and uvicorn cannot boot it otherwise. That is what separates an invocation from a mention:
# dev-local.sh's ``pkill -f "uvicorn reaper.main:create_app"`` names the same string and is not
# a launch. Matching on the pair means there is no list of files here to remember to update.
#
# The separator class matters: ``\s+`` alone reads a shell command line and nothing else. An
# argv array spells the two tokens ``"uvicorn", "reaper.main:create_app"``, where what sits
# between them is a quote and a comma, as in ``.claude/launch.json``. Accepting quotes and
# commas is what lets this pattern cover a launcher config as well as the shell-command form.
# It cannot swallow the ``pkill`` line, which carries no ``--factory``.
_UVICORN_LAUNCH = re.compile(r"uvicorn[\"',\s]+reaper\.main:create_app\b")

#: The shipped ``CMD``, ``scripts/dev-local.sh``, ``CONTRIBUTING.md``, ``.claude/launch.json``
#: and ``.claude/skills/verify/SKILL.md``. Pinned as a count because "every launch carries the
#: flag" is only worth as much as the walk that finds them: the flag assertion below cannot
#: distinguish a launch that complies from one this matcher no longer sees, and both read as
#: green.
_EXPECTED_LAUNCHES = 5


def _uvicorn_launches() -> list[tuple[Path, int, str]]:
    """Every line in this checkout's own text files that boots the app under uvicorn.

    The walk is ``_repo_text_files``, which is scoped to this checkout for reasons worth
    reading before changing either caller.
    """
    return [
        (path, lineno, line.strip())
        for path, text in _repo_text_files()
        for lineno, line in enumerate(text.splitlines(), 1)
        if _UVICORN_LAUNCH.search(line) and "--factory" in line
    ]


def test_every_uvicorn_launch_disables_proxy_headers() -> None:
    """Peer trust is decided by ``reaper.auth.proxy``, so the uvicorn server itself must abstain.

    uvicorn defaults to ``proxy_headers=True`` with ``forwarded_allow_ips="127.0.0.1"``. Its
    ``ProxyHeadersMiddleware`` rewrites ``scope["client"]`` and ``scope["scheme"]`` from the
    ``X-Forwarded-For``/``-Proto`` headers before any application code runs. On an install
    where the caller really is loopback, such as host networking, a same-host proxy published
    to ``127.0.0.1:8420``, another container sharing the network namespace, or a dev server, a
    caller could send those headers to rotate a fake address past the per-IP sign-in lockout,
    and hand itself a ``Secure``/``__Host-`` cookie its own browser would otherwise drop on a
    plain-HTTP install. Both attacks work even though reverse-proxy trust is switched off by
    default.

    Dropping ``--no-proxy-headers`` from any launch reopens this there. The check runs on
    every invocation instead of one named file, because the shipped ``CMD`` and the dev script
    are the same launch written twice, and a third launch would inherit the same defect
    silently.
    """
    launches = _uvicorn_launches()
    assert len(launches) == _EXPECTED_LAUNCHES, (
        f"expected {_EXPECTED_LAUNCHES} uvicorn launches, found {len(launches)}:\n"
        + "\n".join(f"  {p.relative_to(REPO)}:{n}" for p, n, _ in launches)
        + "\n\nIf you ADDED a launch, give it --no-proxy-headers and bump the number. If you\n"
        "did not, one dropped out of coverage -- most likely reworded or wrapped onto a\n"
        "second line, since the match is per-line. A count is the only thing that can see\n"
        "that: the assertion below passes happily on a launch it can no longer find."
    )
    missing = [
        f"{path.relative_to(REPO)}:{lineno} -> {line}"
        for path, lineno, line in launches
        if "--no-proxy-headers" not in line
    ]
    assert not missing, (
        "every uvicorn launch must pass --no-proxy-headers, or the forwarded headers it\n"
        "rewrites decide peer trust one layer above reaper.auth.proxy:\n" + "\n".join(missing)
    )


#: Where each uvicorn launch gets its preflight. The Dockerfile's ``CMD`` is exec'd by the
#: entrypoint, which preflights; every other launch preflights in its own file.
_PREFLIGHT_SOURCE = {
    "Dockerfile": "docker-entrypoint.sh",
    "scripts/dev-local.sh": "scripts/dev-local.sh",
    "CONTRIBUTING.md": "CONTRIBUTING.md",
    ".claude/skills/verify/SKILL.md": ".claude/skills/verify/SKILL.md",
}

#: The one launch that still does not, pinned so the gap cannot grow back quietly. It is a
#: launcher config that spawns a single executable from ``runtimeArgs``, so adding a preflight
#: step means changing its shape rather than its arguments, which is a call for whoever owns
#: this config to make, not this test.
_PREFLIGHT_GAP = {".claude/launch.json"}


def test_every_uvicorn_launch_runs_preflight() -> None:
    """Every way of starting Reaper runs ``python -m reaper.preflight`` first.

    Preflight is what applies a staged restore. A launch that skips it does not fail visibly.
    It just never finishes the operator's restore, and the restart banner keeps asking for
    another restart that can never complete.

    The shipped launch paths already do this. This test binds the developer recipes too, and
    any launch added later, since a launch author has no reason to read preflight's own
    docstring.

    The membership assertion runs first because a "names preflight" check alone cannot tell a
    launch that complies from one this walk no longer sees; both would read green.
    """
    texts = {str(path.relative_to(REPO)): text for path, text in _repo_text_files()}
    found = {str(path.relative_to(REPO)) for path, _, _ in _uvicorn_launches()}
    assert found == set(_PREFLIGHT_SOURCE) | _PREFLIGHT_GAP, (
        "the set of files launching uvicorn moved:\n"
        f"  found:    {sorted(found)}\n"
        f"  expected: {sorted(set(_PREFLIGHT_SOURCE) | _PREFLIGHT_GAP)}\n\n"
        "If you ADDED a launch, run `python -m reaper.preflight` before it and name its\n"
        "source in _PREFLIGHT_SOURCE. A launch that skips preflight silently never applies\n"
        "a staged restore."
    )
    missing = [
        f"{launch} -> preflight expected in {source}"
        for launch, source in _PREFLIGHT_SOURCE.items()
        if "reaper.preflight" not in texts.get(source, "")
    ]
    assert not missing, (
        "every uvicorn launch runs `python -m reaper.preflight` first, before migrations,\n"
        "or a restore staged in the UI is never applied:\n" + "\n".join(missing)
    )


# Where the operator is told what REAPER_PORT does. The Dockerfile's CMD reads it; these are
# the prose copies that must agree. A denial here, saying REAPER_PORT "does not move" the
# container's port, would send an operator to publish on a port the app is not serving, and
# they would read the healthcheck's failure as a broken image instead of a misconfigured port.
_PORT_PROSE = ("docker-compose.yml", ".env.example", "scripts/try-image.sh")

# Said of REAPER_PORT, each of these is false. Matched against the flattened text, so a
# sentence wrapped across two comment lines is still read as the one sentence it is.
_PORT_DENIALS = (
    "reaper_port does not move",
    "reaper_port is ignored",
    "reaper_port has no effect",
    "right side is fixed",
    "container always serves on 8420",
)

#: A comment leader at the start of a line: ``#``, ``//``, or a YAML/shell run of them.
_COMMENT_LEADER = re.compile(r"^\s*(?:#+|//)\s?")


def _flatten_prose(text: str) -> str:
    """One lowercase line, with per-line comment leaders removed.

    Every one of these copies lives in a comment, so a sentence long enough to matter wraps,
    and each continuation line carries its own ``#``. Collapsing whitespace alone would leave
    that marker sitting mid-sentence ("reaper_port does not # move it"), which a substring
    search would read straight past, missing the exact claim this check exists to catch.
    """
    stripped = [_COMMENT_LEADER.sub("", line) for line in text.splitlines()]
    return " ".join(" ".join(stripped).split()).lower()


def test_no_file_denies_that_reaper_port_moves_the_container_port() -> None:
    """The CMD reads REAPER_PORT, so no prose copy may say it does not.

    The image's ``CMD`` passes ``--port "${REAPER_PORT:-8420}"`` to uvicorn, and its
    ``HEALTHCHECK`` reads the same variable, so setting it genuinely moves the port the
    container serves on. That fact is written out again in three places an operator actually
    reads, each written by someone looking at a different one.

    A wrong denial here reads as reassurance ("you cannot break it, the right side is
    fixed"), which makes it easy to miss on a read-through.
    """
    cmd = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert "REAPER_PORT:-8420" in cmd, (
        "the Dockerfile CMD no longer reads REAPER_PORT. If the port really is fixed now,\n"
        "this test is inverted: the prose in " + ", ".join(_PORT_PROSE) + " must be\n"
        "rewritten to say so, and this check deleted with it."
    )

    wrong: list[str] = []
    for name in _PORT_PROSE:
        path = REPO / name
        assert path.is_file(), f"{name} is gone; update _PORT_PROSE beside this test."
        flat = _flatten_prose(path.read_text(encoding="utf-8"))
        wrong += [f"  {name}: says {denial!r}" for denial in _PORT_DENIALS if denial in flat]

    assert not wrong, (
        "REAPER_PORT moves the port the container serves on -- the Dockerfile CMD passes it\n"
        "to uvicorn and the healthcheck reads it -- so this text tells the operator the\n"
        "opposite of what the image does:\n" + "\n".join(wrong)
    )


def test_the_port_denial_matcher_reads_every_spelling_it_claims() -> None:
    """Proves what the substring matcher above does and does not read as a denial.

    The accepted cases include a sentence broken across two comment lines, the form a
    per-line-anchored matcher would miss.

    The rejected cases matter more here than usual. Every one of them states the behavior
    correctly, and a matcher that trips on correct text gets deleted the first time it cries
    wolf, taking the real check down with it.
    """
    accepted = [
        "# REAPER_PORT does not move it",
        "# always serves on 8420, and REAPER_PORT does not\n      # move it (the CMD is fixed)",
        "the right side is fixed: 8420",
        "The container always serves on 8420.",
        "note: REAPER_PORT is ignored by the image",
        "REAPER_PORT has no effect on the published port",
    ]
    rejected = [
        # The corrected compose comment, and the shape of the other two prose copies.
        "The right side is the port inside the container, which is 8420 unless you set\n"
        "REAPER_PORT below.",
        "Bind address and port. Honored by the container entrypoint.",
        "The port inside the container follows REAPER_PORT when you pass one.",
        "REAPER_PORT moves the port the container serves on.",
        # Near misses: the words are present, the denial is not.
        "the container serves on 8420 by default",
        "REAPER_PORT does not need to be set for a normal install",
    ]

    def denies(text: str) -> bool:
        # Calls the same normalizer the ban runs, instead of a separate copy of it.
        flat = _flatten_prose(text)
        return any(denial in flat for denial in _PORT_DENIALS)

    missed = [text for text in accepted if not denies(text)]
    assert not missed, "the matcher must read these as denials, and does not:\n" + "\n".join(
        f"  {text!r}" for text in missed
    )

    tripped = [text for text in rejected if denies(text)]
    assert not tripped, (
        "the matcher must leave correct prose alone, and these are correct:\n"
        + "\n".join(f"  {text!r}" for text in tripped)
    )


# The Alembic baseline is frozen: testers run Reaper on real data, and every schema change
# is a new revision chained onto the head. Editing the baseline makes an existing database
# un-upgradable. If this hash must change, that is a conversation, not a commit.
_BASELINE = "alembic/versions/20260714_1840_baseline_schema.py"
_BASELINE_SHA256 = "2542354a4b62ed7bc410ecf644b133c0dc7385594c37fbad8196c5cd755201d7"


def test_alembic_baseline_is_frozen() -> None:
    """The frozen baseline revision is byte-for-byte unchanged."""
    path = REPO / _BASELINE
    assert path.is_file(), f"the frozen baseline is missing: {_BASELINE}"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert digest == _BASELINE_SHA256, (
        f"the Alembic baseline {_BASELINE} was edited (sha256 {digest}).\n"
        "It is frozen: add a new revision chained onto the current head instead."
    )


# The Unraid Community Applications repository profile, as the submission scanner reads it:
# https://ca.unraid.net/submit/help/repository-info-xml. Root <CommunityApplications>, with the
# repository description as the text of a <Profile> child.
_CA_PROFILE = "ca_profile.xml"
_CA_PROFILE_ROOT = "CommunityApplications"


def test_the_unraid_profile_is_shaped_the_way_the_submission_scanner_reads_it() -> None:
    """A ``<Profile>`` root parses as valid XML, so no ordinary XML check catches the wrong shape.

    A file with ``<Profile>`` as its root element and the description in a ``<Description>``
    child is well-formed XML that still fails: Community Applications wants that field as a
    child of ``<CommunityApplications>``, and reports a document shaped like this as missing
    ``<Profile>`` entirely. Parsing alone cannot catch this, since parsing succeeds either way.
    """
    root = ET.parse(REPO / _CA_PROFILE).getroot()  # noqa: S314 - a committed file, not input
    assert root.tag == _CA_PROFILE_ROOT, (
        f"{_CA_PROFILE} has <{root.tag}> as its root element; Community Applications reads "
        f"<{_CA_PROFILE_ROOT}> and reports anything else as a missing <Profile> field."
    )
    profile = root.find("Profile")
    assert profile is not None and (profile.text or "").strip(), (
        f"{_CA_PROFILE} needs a non-empty <Profile> child holding the repository description; "
        "the submission is blocked without one."
    )


# The Unraid container template offers its two channels as <Branch> entries, which Community
# Applications renders as a dropdown and substitutes into <Repository>. Two things about that
# arrangement break quietly, so both are pinned here.
_UNRAID_TEMPLATES = REPO / "contrib" / "unraid"
_RETENTION = REPO / ".github" / "workflows" / "registry-retention.yml"
# One entry, not one per channel: a second template file would split the channels back into
# separate store listings for the same app.
_UNRAID_TEMPLATE_COUNT = 1


def test_the_unraid_template_offers_every_channel_it_declares() -> None:
    """Every channel the picker offers is a ``<Branch>``, described in a field CA reads.

    Community Applications expands one install row per ``<Branch>``, showing its ``<Tag>``
    beside its ``<TagDescription>``, above a Default row that installs ``<Repository>`` as
    written. The only branch ``include/exec.php`` skips is one that spells ``<Tag>`` twice
    inside a single ``<Branch>``. A tag that matches ``<Repository>``'s own tag is still
    expanded like any other branch, which is the common pattern across the live app feed.

    ``<DefaultTagDescription>`` is not a real field: no file in the Community Applications
    source reads it, because the Default row's text is hardcoded in
    ``include/helpers.php``. A template using it parses, installs, and renders no description
    at all. So the release channel's own tag must carry a real ``<Branch>`` like every other
    channel, and this invented field must stay out of the template.

    The protected tag set comes from the registry retention job instead of a literal copied
    here, because everything outside that set is swept after a week: offering a tag the
    retention job does not protect would hand the operator a channel whose image eventually
    stops resolving.
    """
    templates = sorted(_UNRAID_TEMPLATES.glob("*.xml"))
    assert len(templates) == _UNRAID_TEMPLATE_COUNT, (
        f"expected {_UNRAID_TEMPLATE_COUNT} Unraid template in contrib/unraid, found "
        f"{[p.name for p in templates]}. The channels are <Branch> entries in the one "
        "template, so a second file is a second store listing for the same app."
    )
    root = ET.parse(templates[0]).getroot()  # noqa: S314 - a committed file, not input
    repository = (root.findtext("Repository") or "").strip()
    assert repository, f"{templates[0].name} needs a <Repository>"

    branches = root.findall("Branch")
    assert branches, (
        f"{templates[0].name} declares no <Branch>, so the install page offers no channel "
        "choice. Either restore them or drop this guard with the feature."
    )
    tags = [(b.findtext("Tag") or "").strip() for b in branches]
    assert all(tags), f"{templates[0].name} has a <Branch> with an empty <Tag>: {tags}"
    assert len(set(tags)) == len(tags), f"{templates[0].name} declares a tag twice: {tags}"
    for branch, tag in zip(branches, tags, strict=True):
        assert (branch.findtext("TagDescription") or "").strip(), (
            f"the {tag} branch has no <TagDescription>, so its dropdown row is blank"
        )

    # CA splits the repository on its first colon, so a registry port ("host:5000/org/app")
    # would be read as the tag and the image name mangled. ghcr.io carries no port; this pins
    # that, because the failure would otherwise surface as a broken pull.
    assert repository.count(":") == 1, (
        f"<Repository> is {repository}, which does not hold exactly one colon. Community "
        "Applications splits on the first one to separate image from tag, so a registry port "
        "here is read as the tag."
    )
    image, default_tag = repository.split(":")
    assert "/" not in default_tag, (
        f"the colon in <Repository> ({repository}) sits in the host or path, not before a tag"
    )
    assert default_tag in tags, (
        f"{default_tag!r}, the tag on <Repository> ({repository}), has no <Branch>. Community "
        "Applications expands it like any other branch, and without one the release channel's "
        "only row is CA's Default row, whose text is hardcoded in include/helpers.php and which "
        "no field in the template can describe."
    )
    assert root.find("DefaultTagDescription") is None, (
        f"{templates[0].name} declares <DefaultTagDescription>, which no file in the Community "
        "Applications source reads: the Default row's text is hardcoded in include/helpers.php. "
        f"Describe {default_tag!r} in its own <Branch>/<TagDescription> instead."
    )
    assert image, f"<Repository> ({repository}) has no image path before its tag"

    # Every channel the operator can reach: the default plus one per branch.
    offered = {default_tag, *tags}
    protected = _RETENTION.read_text(encoding="utf-8")
    match = re.search(r"protected_tags\s*=\s*\{([^}]*)\}", protected)
    assert match, (
        f"{_RETENTION.name} no longer spells its keep set as `protected_tags = {{...}}`; this "
        "guard reads that line to know which tags outlive a week."
    )
    kept = set(re.findall(r'"([^"]+)"', match.group(1)))
    assert offered <= kept, (
        f"the template offers {sorted(offered - kept)}, which {_RETENTION.name} does not "
        f"protect (it keeps {sorted(kept)}). That tag is deleted a week after it is pushed, so "
        "the channel breaks on the next pull that finds no cached layers."
    )


@pytest.mark.parametrize("path", INSTRUCTION_FILES, ids=lambda p: p.name)
def test_scoped_rule_files_declare_their_paths(path: Path) -> None:
    """Every file under ``.claude/rules/`` carries ``paths:`` frontmatter.

    A rule file with no ``paths`` loads unconditionally in every session, which is the cost
    the split exists to avoid. The two root files are the ones that load always.
    """
    if path.name in ROOT_INSTRUCTIONS:
        pytest.skip("the root files load unconditionally by design")
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path.name} needs YAML frontmatter"
    frontmatter = text.split("---", 2)[1]
    assert "paths:" in frontmatter, f"{path.name} must scope itself with a paths: list"


# --- the pins, and the one thing that moves them -------------------------------------------
#
# The shipped artifact is pinned: digest-pinned base images, sha-pinned action shas, an
# install from the committed lockfiles. `.github/dependabot.yml` is the only thing in the
# repository that moves any of them, and it fails silently in both directions. An ecosystem
# nobody added simply never raises a pull request, which looks exactly like a week with no
# updates; and a pull request it does raise can die on a required check whose reason lives in
# a different file nobody was editing. These three tests check both halves.

DEPENDABOT = REPO / ".github" / "dependabot.yml"
PR_TITLE_WORKFLOW = REPO / ".github" / "workflows" / "pr-validation.yml"

#: The manifest filenames Dependabot can watch, and the ecosystem each one demands. The
#: workflows directory is handled separately in the walk below, because `github-actions` is
#: declared at the repository root rather than at `.github/workflows`, so it is the one
#: ecosystem whose directory is not the manifest's own parent.
_ECOSYSTEM_BY_MANIFEST = {
    "uv.lock": "uv",
    "package-lock.json": "npm",
    "Dockerfile": "docker",
    "docker-compose.yml": "docker-compose",
}

#: Left unwatched on purpose, so that an unwatched manifest is either named here or a failure.
#: `docker-compose.yml` names one image, Reaper's own, on the moving `:dev` tag an operator is
#: meant to follow; pinning that to a digest would freeze their install on whatever happened to
#: be current the day the pull request landed.
_UNWATCHED_MANIFESTS = {"docker-compose.yml"}

#: Reconciled by hand against the tree: the two lockfiles, the Dockerfile, the compose file and
#: the workflows directory. Pinned because the two-way check below cannot tell a manifest that
#: complies from one the walk stopped seeing: renaming `Dockerfile` to `Containerfile` would
#: empty the discovered side and orphan nothing, so every other assertion here would pass
#: while the image base is no longer watched by anything.
_EXPECTED_MANIFEST_KINDS = {
    ("github-actions", "/"),
    ("docker", "/"),
    ("docker-compose", "/"),
    ("uv", "/"),
    ("npm", "/frontend"),
    ("npm", "/website"),
}


def _dependabot_updates() -> list[dict[str, Any]]:
    """Every ``updates:`` entry in ``.github/dependabot.yml``.

    A parsed list, not a text scan, so unlike the walks elsewhere in this file its population
    cannot quietly shrink behind a matcher that stopped reading a spelling. What *can* shrink
    is the file itself, which is what the caller below reconciles against the tree.
    """
    assert DEPENDABOT.is_file(), (
        "nothing moves the pins: .github/dependabot.yml is missing, so the digests rule 15\n"
        "requires stay on whatever layer they were pinned to."
    )
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    updates = config.get("updates") if isinstance(config, dict) else None
    assert isinstance(updates, list) and updates, (
        ".github/dependabot.yml parses but declares no updates:, which updates nothing."
    )
    return updates


def _manifest_kinds_in_tree() -> dict[str, tuple[str, str]]:
    """Each ``(ecosystem, directory)`` this checkout demands, keyed by the file demanding it.

    The walk is ``_repo_text_files``, which is scoped to this checkout and skips
    ``node_modules``; a vendored lockfile is not a manifest this repository maintains.
    """
    found: dict[str, tuple[str, str]] = {}
    for path, _ in _repo_text_files():
        relative = path.relative_to(REPO)
        if relative.parts[:2] == (".github", "workflows") and path.suffix in {".yml", ".yaml"}:
            found[relative.as_posix()] = ("github-actions", "/")
            continue
        ecosystem = _ECOSYSTEM_BY_MANIFEST.get(path.name)
        if ecosystem is None:
            continue
        parent = relative.parent.as_posix()
        found[relative.as_posix()] = (ecosystem, "/" if parent == "." else f"/{parent}")
    return found


def test_every_dependency_manifest_is_watched_by_dependabot() -> None:
    """A manifest this repository maintains is watched, or it is named as excused.

    This is the failure the config exists to prevent, recurring: a second lockfile arrives, a
    frontend workspace is added, and nothing raises a pull request for it. The absence looks
    identical to a quiet week, which is why it needs a test rather than attention.
    """
    in_tree = _manifest_kinds_in_tree()
    kinds = set(in_tree.values())
    assert kinds == _EXPECTED_MANIFEST_KINDS, (
        f"the manifest walk found {sorted(kinds)},\nexpected {sorted(_EXPECTED_MANIFEST_KINDS)}.\n"
        "If you ADDED a manifest, give it an updates: entry and add its kind to the set above.\n"
        "If you did not, one dropped out of the walk -- a rename that _ECOSYSTEM_BY_MANIFEST no\n"
        "longer spells. The two checks below cannot see that: they compare the config against\n"
        "this walk, so a manifest missing from both halves reads as agreement."
    )

    watched = {
        (str(u.get("package-ecosystem")), str(u.get("directory"))) for u in _dependabot_updates()
    }
    unwatched = sorted(
        f"  {name} needs a {ecosystem} entry at {directory}"
        for name, (ecosystem, directory) in in_tree.items()
        if (ecosystem, directory) not in watched and name not in _UNWATCHED_MANIFESTS
    )
    assert not unwatched, (
        "these manifests have nothing keeping them current:\n"
        + "\n".join(unwatched)
        + "\n\nAdd the entry, or name the file in _UNWATCHED_MANIFESTS with the reason."
    )

    orphaned = sorted(f"  {ecosystem} at {directory}" for ecosystem, directory in watched - kinds)
    assert not orphaned, (
        "these updates: entries watch a manifest that is not in the tree, so they update\n"
        "nothing and read as coverage:\n" + "\n".join(orphaned)
    )


#: How long a release is quarantined before Dependabot will propose it, per ecosystem. Pinned
#: rather than floored, because the interesting direction is *down*: a window quietly lowered to
#: nothing reads the same as a window that was never there, and both leave the config looking
#: like it has a quarantine. `docker` is deliberately the odd one, and its reason is in
#: `.github/dependabot.yml` beside the number. Changing either value here is the point at which
#: someone has to say why.
_EXPECTED_COOLDOWN_DAYS = {
    "github-actions": 14,
    "docker": 3,
    "uv": 14,
    "npm": 14,
}


def test_every_ecosystem_quarantines_a_release_before_proposing_it() -> None:
    """A compromised release looks exactly like a good one on the day it ships.

    The delay is the whole defense: it gives somebody else time to find the compromise before
    this repository merges it. An ecosystem added later with no ``cooldown`` gets none of this
    protection, and nothing else in the tree would say so. Dependabot security updates ignore
    cooldown, so an advisory-backed fix is never delayed by these numbers.
    """
    declared = {
        str(u.get("package-ecosystem")): (u.get("cooldown") or {}).get("default-days")
        for u in _dependabot_updates()
    }
    assert declared == _EXPECTED_COOLDOWN_DAYS, (
        f"cooldown windows are {declared},\nexpected {_EXPECTED_COOLDOWN_DAYS}.\n"
        "A `None` means that ecosystem declares no cooldown at all and will take a release the\n"
        "morning it ships. If you meant to change a window, change it here too and say why in\n"
        "the pull request; if an ecosystem is new, give it one."
    )


#: typescript-eslint's declared ``typescript`` peer range, as locked in
#: ``frontend/package-lock.json``. TypeScript 7 falls outside it, which is the whole reason
#: ``.github/dependabot.yml`` ignores TypeScript majors.
#:
#: Pinned as an exact string rather than parsed, deliberately. A range parser here would be a
#: second semver implementation trusted without question, and the failure it could hide
#: matters most: a widened range that this test still reads as narrow would leave the
#: deferral in place forever with nobody looking. An exact match cannot hide that. It fires on
#: any change to the range, even one that still excludes TypeScript 7, because that costs a
#: minute of reading, while missing a real widening costs being stranded on TypeScript 5
#: indefinitely.
_TS_ESLINT_PEER_ON_TYPESCRIPT = ">=4.8.4 <6.1.0"
FRONTEND_LOCK = REPO / "frontend" / "package-lock.json"
WEBSITE_LOCK = REPO / "website" / "package-lock.json"


def _npm_majors_ignored_in(directory: str) -> set[str]:
    """Names whose majors ``.github/dependabot.yml`` declines for one npm tree.

    Scoped by directory rather than by ecosystem. Two npm trees now defer TypeScript 7 for
    unrelated causes, so an unscoped read is satisfied by whichever entry still carries the
    ignore, and it would call the other one guarded while its deferral was being deleted.
    """
    return {
        entry.get("dependency-name")
        for update in _dependabot_updates()
        if update.get("package-ecosystem") == "npm" and update.get("directory") == directory
        for entry in (update.get("ignore") or [])
        if "version-update:semver-major" in (entry.get("update-types") or [])
    }


def test_the_typescript_deferral_still_has_a_reason() -> None:
    """A deferral that outlives its cause is just a dependency nobody updates any more.

    ``.github/dependabot.yml`` declines TypeScript majors because typescript-eslint pins a
    peer range that excludes TypeScript 7, so a lone ``typescript`` bump cannot install, let
    alone build. That is a fact about somebody else's package, it will stop being true without
    anyone here doing anything, and the config cannot notice. This is what notices.

    When it fails, read typescript-eslint's new range. If it admits 7, delete the ``ignore``
    for ``typescript`` and let the grouped bump through. If it does not, update the constant.
    """
    lock = json.loads(FRONTEND_LOCK.read_text(encoding="utf-8"))
    entries = [
        meta
        for name, meta in lock.get("packages", {}).items()
        if name.endswith("node_modules/typescript-eslint")
    ]
    assert len(entries) == 1, (
        f"expected exactly one locked typescript-eslint, found {len(entries)}. The lockfile's\n"
        "shape changed; fix this walk before trusting the assertion below."
    )
    peer = (entries[0].get("peerDependencies") or {}).get("typescript")
    assert peer == _TS_ESLINT_PEER_ON_TYPESCRIPT, (
        f"typescript-eslint's typescript peer range is now {peer!r},\n"
        f"was {_TS_ESLINT_PEER_ON_TYPESCRIPT!r} when TypeScript majors were deferred.\n\n"
        "If the new range admits 7.x, the block is gone: drop the `typescript` entry from\n"
        "`ignore` in .github/dependabot.yml and let the grouped toolchain bump through.\n"
        "If it still excludes 7.x, update the constant above and leave the ignore alone."
    )

    assert "typescript" in _npm_majors_ignored_in("/frontend"), (
        "typescript-eslint still pins a peer range that excludes TypeScript 7, so a lone\n"
        "`typescript` major cannot install. Dependabot will raise one every week and it will\n"
        "be red every week (#364, then #368). Keep the ignore until this test tells you the\n"
        "range moved."
    )


#: The ``@docusaurus/tsconfig`` release the manual site's TypeScript 7 deferral was measured
#: against. Its shipped ``tsconfig.json`` sets ``baseUrl``, which TypeScript 7 removed, so
#: ``npm run typecheck`` in ``website/`` fails on an inherited option before it compiles a line.
#:
#: The cause lives inside somebody else's package rather than in this repository, and node_modules
#: is not committed, so a version is the only handle the suite has on it. That makes this pin
#: fire on every Docusaurus release, which is the intended cadence: a release is exactly when to
#: re-read whether the option was dropped.
_DOCUSAURUS_TSCONFIG_WITH_BASEURL = "3.10.2"


def test_the_manual_sites_typescript_deferral_still_has_a_reason() -> None:
    """The site defers TypeScript 7 on its own cause, so it needs its own notice.

    TypeScript 7 removed ``baseUrl``. ``@docusaurus/tsconfig`` still sets one, and
    ``website/tsconfig.json`` extends it, so ``tsc --noEmit`` fails on the inherited option no
    matter what the local config says. Escaping it means inlining upstream's compiler options
    and never tracking them again, which is a poor trade for a typecheck-only bump.

    When it fails, read the new ``@docusaurus/tsconfig``. If ``baseUrl`` is gone, drop the
    ``typescript`` entry from the ``/website`` ``ignore``. If it is still there, move the
    constant to the version you just read.
    """
    lock = json.loads(WEBSITE_LOCK.read_text(encoding="utf-8"))
    entries = [
        meta
        for name, meta in lock.get("packages", {}).items()
        if name.endswith("node_modules/@docusaurus/tsconfig")
    ]
    assert len(entries) == 1, (
        f"expected exactly one locked @docusaurus/tsconfig, found {len(entries)}. The\n"
        "lockfile's shape changed; fix this walk before trusting the assertion below."
    )
    version = entries[0].get("version")
    assert version == _DOCUSAURUS_TSCONFIG_WITH_BASEURL, (
        f"@docusaurus/tsconfig is now {version!r}, was "
        f"{_DOCUSAURUS_TSCONFIG_WITH_BASEURL!r} when TypeScript 7 was deferred for the site.\n\n"
        "Read its shipped tsconfig.json. If `baseUrl` is gone, the block is gone: drop the\n"
        "`typescript` entry from the `/website` `ignore` in .github/dependabot.yml.\n"
        "If it still sets `baseUrl`, update the constant above and leave the ignore alone."
    )

    assert "typescript" in _npm_majors_ignored_in("/website"), (
        "@docusaurus/tsconfig still sets `baseUrl`, which TypeScript 7 removed, so\n"
        "`npm run typecheck` in website/ cannot pass on 7 however the local tsconfig is\n"
        "written (#414). Keep the ignore until this test tells you the option was dropped."
    )


#: The advisory-fixed versions the manual site pins by hand. ``serialize-javascript`` 7.1.3
#: clears GHSA-5c6j-r48x-rmvq (code injection through a spoofed ``RegExp.flags`` or
#: ``Date.prototype.toISOString``), GHSA-qj8w-gfj5-8c6v (CPU exhaustion on an array-like) and
#: GHSA-m5mm-p8h7-m29v (an unescaped ``</script`` closing a serialized function body).
#: ``uuid`` 11.1.1 clears GHSA-w5hq-g745-h8pq. ``qs`` 6.16.1 clears GHSA-4mjr-xmp4-gh2g
#: (``qs.stringify`` burns CPU on a crafted object), GHSA-x5fp-wj9c-mxmx (a parsed query
#: string walks past ``arrayLimit``) and GHSA-6pq8-jhm2-2vcw (``qs.stringify`` with
#: ``arrayFormat: "comma"`` throws on an element whose ``toString`` is not callable).
#: ``websocket-driver`` 0.8.3 clears eight frame-parsing and buffering advisories,
#: GHSA-9g4r-f5gq-qjrr, GHSA-v36f-rjg3-3v46, GHSA-c4gv-fww2-jp3r, GHSA-v674-7268-hvqh,
#: GHSA-7487-9gcw-9w8w, GHSA-j7r2-xppq-m353, GHSA-pgmr-8h6h-x8vv and GHSA-mxfr-rg9v-vp3c.
#: ``css-what`` 8.1.0 clears GHSA-2xp8-p559-r942, GHSA-4x64-245j-54h4 and
#: GHSA-9j36-46c5-8qff. ``parse5`` 8.1.1 clears GHSA-wp8c-jm64-5g84.
_WEBSITE_OVERRIDES = {
    "css-what": "8.1.0",
    "parse5": "8.1.1",
    "qs": "6.16.1",
    "serialize-javascript": "7.1.3",
    "uuid": "11.1.1",
    "websocket-driver": "0.8.3",
}

#: Why the pin has to be written by hand: each dependent declares a range that excludes its own
#: fix, so no semver-compatible upgrade exists and Dependabot raises an alert it cannot propose
#: a pull request for. Read as ``(dependent, dependency): declared range``, from the lockfile
#: rather than from upstream's repository, because node_modules is not committed and the
#: declaration is the only handle the suite has on somebody else's package.
#:
#: Each dependent ends its pins a different way. The two webpack plugins are the majors
#: Docusaurus 3.10.2 pins; ``copy-webpack-plugin`` 14 and ``css-minimizer-webpack-plugin`` 8
#: already take ``^7.0.3``, so a Docusaurus release that moves to them ends those two.
#: ``sockjs`` 0.3.24 is the newest there is and still wants ``uuid@^8`` and
#: ``websocket-driver@^0.7.4``, so those two end when ``webpack-dev-server`` 6 arrives, having
#: dropped ``sockjs`` for ``ws`` outright. ``express``
#: caps ``qs`` at a tilde range on 6.15, so that pin ends when ``express`` widens the range in a
#: release ``webpack-dev-server`` takes. ``cheerio-select`` 2.1.0 is the newest there is and
#: ``cheerio`` 1.2.0 still takes the ``parse5`` 7 adapters, so the ``css-what`` and ``parse5``
#: pins need new ``cheerio`` releases. The ``css-what`` pin needs a new ``svgo`` as well.
_WEBSITE_OVERRIDE_CAUSES = {
    ("cheerio-select", "css-what"): "^6.1.0",
    ("copy-webpack-plugin", "serialize-javascript"): "^6.0.0",
    ("css-minimizer-webpack-plugin", "serialize-javascript"): "^6.0.1",
    ("express", "qs"): "~6.15.1",
    ("parse5-htmlparser2-tree-adapter", "parse5"): "^7.0.0",
    ("parse5-parser-stream", "parse5"): "^7.0.0",
    ("sockjs", "uuid"): "^8.3.2",
    ("sockjs", "websocket-driver"): "^0.7.4",
    ("svgo", "css-what"): "^6.1.0",
}


def test_the_manual_sites_advisory_pins_still_have_a_reason() -> None:
    """An override that outlives its cause is a version nobody updates any more.

    ``website/package.json`` pins six transitive packages past the range their dependents ask
    for, because the fixed release sits outside the range those dependents allow. That is a fact
    about somebody else's package, it stops being true without anyone here doing anything, and
    ``package.json`` has no comment syntax to say so. This is what notices.

    No advisory here is reachable in this tree, so the pins are hygiene rather than a fix.
    ``copy-webpack-plugin`` reaches ``serialize-javascript`` only for a pattern carrying
    ``transform`` or ``transformAll`` and the site's static-directory copy carries neither,
    ``css-minimizer-webpack-plugin`` serializes build configuration whose one file-derived
    member is a string that cannot reach the vulnerable branch, and ``sockjs`` calls
    ``uuid.v4()`` with no ``buf`` while the advisory needs ``buf`` on v3, v5 or v6.
    ``websocket-driver`` loads only when ``webpack-dev-server`` runs its ``sockjs`` server, and
    Docusaurus keeps the default ``ws`` server. ``qs`` is
    reached only through ``express`` inside ``webpack-dev-server``, which ``docusaurus start``
    loads on a developer's machine and ``docusaurus build`` never loads at all. ``css-what``
    and ``parse5`` run in the build and read only the site's own pages and styles. They are
    held anyway, because an open alert nobody can action is one everybody learns to scroll
    past, and the next reader cannot tell it apart from one that matters.

    When it fails, re-read the dependent named in the message. If its new range admits the
    fixed major, drop that package from ``overrides`` in ``website/package.json`` and let the
    ordinary resolution take it. If it does not, move the constant above to the range you just
    read and leave the pin alone.
    """
    manifest = json.loads((REPO / "website" / "package.json").read_text(encoding="utf-8"))
    assert manifest.get("overrides") == _WEBSITE_OVERRIDES, (
        f"website/package.json overrides are now {manifest.get('overrides')!r},\n"
        f"expected {_WEBSITE_OVERRIDES!r}. These pin advisory fixes that no dependent's range\n"
        "admits; if you moved one, move this constant with it, and if you dropped one, the\n"
        "test below tells you whether its cause is actually gone."
    )

    lock = json.loads(WEBSITE_LOCK.read_text(encoding="utf-8"))
    packages = lock.get("packages", {})

    for name, pinned in _WEBSITE_OVERRIDES.items():
        entries = [meta for path, meta in packages.items() if path.endswith(f"node_modules/{name}")]
        assert len(entries) == 1, (
            f"expected exactly one locked {name}, found {len(entries)}. An override resolves a\n"
            "tree to a single copy, so a second one means the pin stopped applying to part of\n"
            "it; fix this walk before trusting the assertion below."
        )
        assert entries[0].get("version") == pinned, (
            f"website/package-lock.json resolves {name} to {entries[0].get('version')!r},\n"
            f"but package.json pins {pinned!r}. The override was edited without reinstalling:\n"
            "run `npm install` in website/ and commit the lockfile it writes."
        )

    for (dependent, dependency), declared in _WEBSITE_OVERRIDE_CAUSES.items():
        entries = [
            meta for path, meta in packages.items() if path.endswith(f"node_modules/{dependent}")
        ]
        assert len(entries) == 1, (
            f"expected exactly one locked {dependent}, found {len(entries)}. The lockfile's\n"
            "shape changed; fix this walk before trusting the assertion below."
        )
        current = (entries[0].get("dependencies") or {}).get(dependency)
        assert current == declared, (
            f"{dependent} now asks for {dependency} {current!r}, was {declared!r} when the\n"
            f"{dependency} override was written.\n\n"
            f"If the new range admits {_WEBSITE_OVERRIDES[dependency]!r}, the block is gone:\n"
            f"drop {dependency!r} from `overrides` in website/package.json, reinstall, and\n"
            "commit the lockfile. If it still excludes the fix, update the constant above and\n"
            "leave the pin alone."
        )


def _accepted_title_types() -> set[str]:
    """The Conventional Commit types ``pr-validation.yml`` lets a pull request title carry."""
    workflow = yaml.safe_load(PR_TITLE_WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["title"]["steps"]
    declared = next(s["with"]["types"] for s in steps if "types" in (s.get("with") or {}))
    return set(declared.split())


def test_a_dependabot_pull_request_arrives_shaped_like_every_other_one() -> None:
    """One fact about how a pull request must look, written in two files.

    A squash-merge makes the pull request title the permanent commit message, so
    ``pr-validation.yml`` gates it as a Conventional Commit. Dependabot's own default title
    ("Bump x from a to b") does not parse, so ``commit-message.prefix`` is what fixes that.
    Neither file names the other, so a type dropped from that workflow's list reads as
    Dependabot being broken, days later, on a pull request nobody opened.

    The labels are the same shape of fact: the queue is filtered by ``Kind/`` and
    ``Priority/``, and Dependabot applies only labels that already exist, silently dropping
    the rest. So a renamed label makes these pull requests invisible instead of failing loudly.
    """
    accepted = _accepted_title_types()
    assert accepted, (
        "no types parsed out of pr-validation.yml, so the check below would accept anything.\n"
        "The step's shape changed; fix _accepted_title_types before trusting this test."
    )

    problems: list[str] = []
    for update in _dependabot_updates():
        where = f"{update.get('package-ecosystem')} at {update.get('directory')}"
        prefix = (update.get("commit-message") or {}).get("prefix")
        if prefix not in accepted:
            problems.append(
                f"  {where}: commit-message.prefix {prefix!r} is not a type pr-validation.yml\n"
                f"    accepts ({', '.join(sorted(accepted))}), so every pull request it opens\n"
                "    fails the title check."
            )
        labels = update.get("labels") or []
        if not any(label.startswith("Kind/") for label in labels):
            problems.append(
                f"  {where}: no Kind/ label, so the pull request is missing from the queue"
            )
        priorities = [label for label in labels if label.startswith("Priority/")]
        if len(priorities) != 1:
            problems.append(f"  {where}: needs exactly one Priority/ label, has {priorities}")
    assert not problems, "dependabot.yml opens pull requests that do not fit here:\n" + "\n".join(
        problems
    )


def test_the_promotion_label_is_excluded_from_the_generated_notes() -> None:
    """One label name, written in `.github/release.yml` and in the ship skill's recipe.

    The promotion pull request is the only one merging into ``main``, and the next
    promotion's ours-strategy merge pulls it into that release's notes range. Without an
    exclusion, it would print in every release's notes as a chore beside the changes that
    actually shipped. ``.github/release.yml`` drops it by label, and the ship skill's
    ``gh pr create`` line is where the label gets applied. Neither file names the other, so a
    rename in one fails silently: the notes come out wrong months later, where nobody
    re-reads them.
    """
    config = yaml.safe_load((REPO / ".github" / "release.yml").read_text(encoding="utf-8"))
    excluded = (config.get("changelog", {}).get("exclude", {}) or {}).get("labels") or []
    assert excluded, (
        ".github/release.yml has no changelog.exclude.labels, so the promotion pull request\n"
        "is back in every release's notes (#934)."
    )

    skill = SHIP_SKILL.read_text(encoding="utf-8")
    recipe = next(
        (line for line in skill.splitlines() if "gh pr create --base main" in line),
        None,
    )
    assert recipe is not None, (
        "The ship skill no longer holds the promotion `gh pr create --base main` line, so this\n"
        "test cannot see whether the excluded label is still applied. Fix the test with it."
    )
    missing = [label for label in excluded if label not in recipe]
    assert not missing, (
        f".github/release.yml excludes {missing} from the release notes, but the ship skill's\n"
        f"promotion recipe does not apply it:\n  {recipe.strip()}\n"
        "A promotion opened by that line keeps printing in the next release's notes."
    )


CODEQL_WORKFLOW = REPO / ".github" / "workflows" / "codeql.yml"

#: Each language CodeQL analyzes, against the tree it is there for. Three cover the five names
#: the old settings page listed: ``javascript-typescript`` and ``typescript`` are aliases of
#: ``javascript`` in the action's own ``src/languages/builtin.json``, so the UI was naming one
#: extractor three times.
#:
#: The tree is half the pin and the reason this is not just a spelling check. A language whose
#: tree moved is analyzing nothing, and an empty analysis is reported as a clean one, the same
#: shape as a walk that silently collects no members.
_CODEQL_LANGUAGES = {
    "actions": ".github/workflows",
    "javascript-typescript": "frontend/src",
    "python": "src/reaper",
}

#: What ``codeql.yml`` declines to scan, which is ``ci.yml``'s prose lane written in glob
#: rather than in a shell ``case``. The two spellings cannot be diffed against each other, so
#: they are pinned instead and the failure below names the other file.
#:
#: The two arms agree on spelling but not on reach: ``ci.yml`` classifies ``manual/`` and
#: ``website/`` ahead of its prose arm, so a ``.md`` file there counts as site rather than
#: prose, while ``**/*.md`` here still covers it. Nothing depends on that difference, since
#: neither extractor reads markdown.
_CODEQL_PATHS_IGNORE = ["docs/**", ".claude/**", "**/*.md"]


def test_the_codeql_analysis_still_covers_every_tree() -> None:
    """Code scanning is configuration, so it is held to the same standard as the rest of it.

    A settings page has no diff: deselecting a language there stops analyzing a tree, and it
    looks exactly like a quiet week. Written as config, the same change is a deleted line,
    which this test can catch.

    Four facts checked here, each of which fails silently if it drifts. The languages and the
    trees they point at, because an extractor aimed at a moved directory reports no findings
    the same way a clean tree does. The absence of a ``queries:`` override, because adding the
    extended suite is a decision about triage load, not a tuning knob to reach for quietly.
    ``category``, because without it each upload replaces the last, and only the language that
    finished last keeps its results. And ``paths-ignore``, which is safe only while CodeQL is
    not a required check: a skipped workflow publishes no check run, so requiring one that a
    prose-only pull request never runs would strand that pull request forever.
    """
    workflow = yaml.safe_load(CODEQL_WORKFLOW.read_text(encoding="utf-8"))

    matrix = workflow["jobs"]["analyze"]["strategy"]["matrix"]["language"]
    assert set(matrix) == set(_CODEQL_LANGUAGES), (
        f"codeql.yml analyzes {sorted(matrix)}, expected {sorted(_CODEQL_LANGUAGES)}.\n"
        "Dropping one stops analyzing a whole tree and reports it as clean. If a language was\n"
        "added or genuinely retired, move the mapping above with it."
    )
    for language, tree in _CODEQL_LANGUAGES.items():
        assert (REPO / tree).exists(), (
            f"codeql.yml analyzes {language!r} for {tree}, which is not in this checkout any\n"
            "more. An extractor pointed at a directory that moved finds nothing, and nothing\n"
            "is what a clean tree looks like. Repoint the mapping above at the new path."
        )

    steps = workflow["jobs"]["analyze"]["steps"]
    init = [s for s in steps if "codeql-action/init" in (s.get("uses") or "")]
    analyze = [s for s in steps if "codeql-action/analyze" in (s.get("uses") or "")]
    assert len(init) == 1 and len(analyze) == 1, (
        f"expected one init and one analyze step, found {len(init)} and {len(analyze)}.\n"
        "The workflow's shape changed; fix this walk before trusting the assertions below."
    )

    assert "queries" not in (init[0].get("with") or {}), (
        "codeql.yml now sets `queries:`, so it is no longer running the `default` suite that\n"
        "default setup ran. The extended `security-and-quality` suite was declined against a\n"
        "measured ratio, not a preference: of eleven alerts this repository fixed seven and\n"
        "dismissed four. Re-read that ratio in the Security tab and, if it still holds, take\n"
        "the line back out."
    )

    assert (analyze[0].get("with") or {}).get("category") == "/language:${{ matrix.language }}", (
        "codeql.yml's analyze step lost its per-language `category`. Without one, each upload\n"
        "is read as replacing the last, and every language but the slowest appears to have\n"
        "found nothing."
    )

    for trigger in ("push", "pull_request"):
        declared = workflow[True][trigger]["paths-ignore"]
        assert declared == _CODEQL_PATHS_IGNORE, (
            f"codeql.yml's {trigger} paths-ignore is {declared}, expected "
            f"{_CODEQL_PATHS_IGNORE}.\n"
            "This is .github/workflows/ci.yml's prose lane (`docs/*|.claude/*|*.md` in its\n"
            "`changes` job) written as globs. Move both together, and remember the list is\n"
            "safe only while CodeQL is not a required status check."
        )


#: Both spellings of "which Node major" in this checkout: the image's ``FROM node:24-alpine``
#: and the workflow's ``node-version: "24"``. The quote is optional on the second because
#: YAML reads the bare form identically, and a matcher that only accepts quotes would go
#: blind on an edit that changes nothing.
_NODE_MAJOR = re.compile(r"""(?:FROM\s+node:|node-version:\s*)["']?(\d+)""")

#: The Dockerfile, ci.yml twice (the `frontend` and `site` jobs), and binaries.yml (the
#: packaged builds bundle the SPA on the same Node the frontend job tested it on). Pinned
#: because the agreement assertion below would be vacuously true on one site, or on none.
#:
#: The manual site's `site` job matters for the same reason as the others, not just as
#: bookkeeping: it builds with `npm ci` against a committed lockfile, so a Node major that
#: drifts from the one the lockfile was resolved on breaks a tree nothing else exercises.
#: Cloudflare Pages builds that same directory on its own Node and reads nothing from this
#: repository, so its major is set in the dashboard and cannot be pinned from here.
_EXPECTED_NODE_SITES = 4


def test_the_node_major_is_one_supported_lts_line_in_the_image_and_in_ci() -> None:
    """The image builds the bundle on the Node the frontend job tested it on, and it is an LTS.

    Two files name a Node major, and nothing else holds them together. Dependabot moves the
    Dockerfile's on its own, since ``node``'s tag carries a version, so a major bump can arrive
    as a pull request that edits only one of the two. Left unchecked, ``npm run build`` in CI
    would prove a bundle on one runtime while the shipped image builds it on another.

    Checking the two files agree is only half of what matters here, because "take the newest
    major" is wrong for Node specifically: only even majors are promoted to LTS, and an odd
    one reaches end of life within about eight months. This test rejects an odd major
    regardless of which file proposes it.
    """
    sites = [
        (path.relative_to(REPO), lineno, match.group(1))
        for path, text in _repo_text_files()
        for lineno, line in enumerate(text.splitlines(), 1)
        if (match := _NODE_MAJOR.search(line))
    ]
    assert len(sites) == _EXPECTED_NODE_SITES, (
        f"expected {_EXPECTED_NODE_SITES} declarations of the Node major, found {len(sites)}:\n"
        + "\n".join(f"  {p}:{n} -> {v}" for p, n, v in sites)
        + "\n\nIf you ADDED one, bump the number so it is covered. If you did not, one dropped\n"
        "out of the walk and the agreement below no longer reads it."
    )
    majors = {version for _, _, version in sites}
    assert len(majors) == 1, (
        "the Node major disagrees between the image and CI:\n"
        + "\n".join(f"  {p}:{n} -> {v}" for p, n, v in sites)
        + "\n\nMove both together, or CI tests the bundle on a runtime the image does not use."
    )
    (major,) = majors
    assert int(major) % 2 == 0, (
        f"Node {major} is an odd major, which Node never promotes to LTS and retires within\n"
        "about eight months. Move to the next EVEN major once it reaches LTS, rather than to\n"
        "the newest one that exists: https://github.com/nodejs/Release#release-schedule"
    )


#: Every spelling of the typecheck invocation: the workflow step, CONTRIBUTING's gate list, and
#: the review skill's apply-the-fixes list. Matched on the whole argument run rather than on a
#: fixed prefix, because a matcher anchored on ``mypy src/reaper`` would read a site that was
#: never widened as if it agreed with one that was.
_MYPY_INVOCATION = re.compile(r"uv run mypy ((?:[\w./\[\]*-]+ ?)+?)(?=\s*(?:#|`|$))", re.M)

#: `.github/workflows/ci.yml`, `CONTRIBUTING.md`, `.claude/skills/reaper-review/SKILL.md`, and
#: `tests/_fakes.py`'s own docstring, the copy most likely to go stale, since it is the file
#: arguing for its place on the gate. `docs/history/**` is frozen and records what the gate
#: was at the time, so it is skipped rather than counted. The translation plan's proposed gate
#: sits there now.
_EXPECTED_MYPY_SITES = 4

#: Files that quote the command as a record rather than as the instruction to follow. A record
#: is pinned to its moment, so holding it to today's gate would ask a finished plan to be edited
#: every time the gate moves.
_MYPY_RECORDS = ("docs/history/",)


def test_the_typecheck_gate_names_the_same_targets_everywhere_it_is_written() -> None:
    """`tests/` rides on the mypy run, and four files say so independently.

    Two things have to hold, and each is checked below. `tests/` must be named, or nothing in
    it is type-checked, and the structural fakes that inherit their real client prove nothing
    by doing so. `src/reaper` must be named alongside it, or mypy resolves `reaper` from
    site-packages, finds no py.typed marker, and reports import errors on nearly everything
    while silently checking almost none of the tree, a run that looks like it did the work.

    The invocation is written four times, by four authors reading each other. A developer
    running CONTRIBUTING's list would otherwise get a narrower check than CI runs, and see a
    clean tree that CI rejects, or the reverse. The direction is the dangerous one: a stale
    copy reads as the shorter, safer-looking command, so nothing about it looks wrong.
    """
    sites = [
        (path.relative_to(REPO), lineno, " ".join(match.group(1).split()))
        for path, text in _repo_text_files()
        if not any(rec in path.relative_to(REPO).as_posix() for rec in _MYPY_RECORDS)
        for lineno, line in enumerate(text.splitlines(), 1)
        if (match := _MYPY_INVOCATION.search(line))
    ]
    assert len(sites) == _EXPECTED_MYPY_SITES, (
        f"expected {_EXPECTED_MYPY_SITES} spellings of the typecheck gate, found "
        f"{len(sites)}:\n" + "\n".join(f"  {p}:{n} -> {t}" for p, n, t in sites) + "\n\n"
        "If you ADDED one, bump the number so it is covered. If you did not, one dropped out\n"
        "of the walk and the agreement below no longer reads it."
    )
    targets = {t for _, _, t in sites}
    assert len(targets) == 1, (
        "the typecheck gate names different targets in different files:\n"
        + "\n".join(f"  {p}:{n} -> {t}" for p, n, t in sites)
        + "\n\nMove them together. A developer running the narrow one sees a clean tree that\n"
        "CI rejects, or CI runs a check nobody can reproduce."
    )
    (targets_run,) = targets
    named = targets_run.split()
    assert any(target.startswith("tests") for target in named), (
        f"the typecheck gate runs `{targets_run}`, which no longer covers tests/.\n"
        "The structural fakes inherit their real client so that a signature change they stop\n"
        "matching fails the build; off the gate they are unchecked, and inheriting proves\n"
        "nothing (#580)."
    )
    assert "src/reaper" in named, (
        f"the typecheck gate runs `{targets_run}`, which no longer names src/reaper.\n"
        "Without it mypy resolves `reaper` from site-packages, finds no py.typed marker, and\n"
        "answers with import errors instead of checking the tree -- green-looking, and blind."
    )


#: Every `paths:` / `paths-ignore:` list under `.github/workflows/`, reconciled by hand and
#: named, not counted. `codeql.yml` filters both its triggers, `weblate-notes.yml` filters its
#: one (on the two files that can change what it does, `frontend/src/locales/en/ui.notes.json`
#: and `src/reaper/locales/en/backend.notes.json`), and `ci.yml` has none deliberately: it runs
#: on everything and classifies the diff inside a job, so its verdict can be read by other jobs
#: and a skipped lane still reports.
#:
#: This is a set rather than a count because two prose copies name which file holds which
#: list: `ci.yml`'s `changes` comment and the ship skill's "which jobs run" paragraph. A count
#: cannot see a filter moving between files: moving one of codeql's to `release.yml` would
#: keep a pinned count green while both prose copies went false.
_WORKFLOW_PATH_FILTERS = frozenset(
    {
        "codeql.yml:push:paths-ignore",
        "codeql.yml:pull_request:paths-ignore",
        "weblate-notes.yml:push:paths",
    }
)


def test_the_workflows_that_filter_themselves_by_path_are_the_ones_the_prose_names() -> None:
    """A `paths` filter decides whether a workflow starts, so it cannot read `ci.yml`.

    That is the whole reason more than one list exists: a workflow skipped by its own filter
    publishes no check run at all, which is safe here only while neither of these two is a
    required check. `ci.yml` answers the same question the other way, inside a job, and a job
    skipped by an `if:` does report, with conclusion `skipped`, which is what lets `CI gate`
    count it as a pass.

    Two prose copies say which file holds which list: `.github/workflows/ci.yml`'s `changes`
    comment, and the ship skill's "Which jobs run depends on the files changed" paragraph.
    Both are named in the failure below, since a set that moves without updating them leaves
    both descriptions wrong.
    """
    found: dict[str, list[str]] = {}
    workflows = REPO / ".github" / "workflows"
    # Both extensions, because GitHub reads both and the tree happens to use one. A walk
    # matching only what is there today would report a clean repository for a filter added in
    # the spelling it does not look for.
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        # `on` is YAML 1.1's boolean true, which is why the key is read both ways.
        triggers = workflow.get("on", workflow.get(True)) or {}
        for event, spec in triggers.items():
            if not isinstance(spec, dict):
                continue
            for key in ("paths", "paths-ignore"):
                if key in spec:
                    found[f"{path.name}:{event}:{key}"] = spec[key]

    assert frozenset(found) == _WORKFLOW_PATH_FILTERS, (
        "the workflow path filters moved.\n"
        f"  new:  {sorted(frozenset(found) - _WORKFLOW_PATH_FILTERS) or 'none'}\n"
        f"  gone: {sorted(_WORKFLOW_PATH_FILTERS - frozenset(found)) or 'none'}\n"
        "  now:  " + "\n        ".join(f"{w} -> {g}" for w, g in found.items()) + "\n\n"
        "Both prose copies name which file holds which, so either direction needs them\n"
        "corrected in the same commit: the `changes` job's comment in\n"
        ".github/workflows/ci.yml, and .claude/skills/ship/SKILL.md's paragraph on which jobs run."
    )
    # What codeql's two lists contain is pinned by `_CODEQL_PATHS_IGNORE` above, which asserts
    # each trigger equals it by value. That is strictly stronger than the two agreeing with
    # each other, so nothing is repeated here.


CI_WORKFLOW = REPO / ".github" / "workflows" / "ci.yml"

#: A `case` arm in `ci.yml`'s `changes` job: `manual/*|website/*)      site=true  ;;`.
_CI_LANE_ARM = re.compile(r"^\s*([^\s#)]+)\)\s*(\w+)=true\s*;;", re.MULTILINE)

#: A lane named in a job's `if:`: `needs.changes.outputs.code == 'true'`.
_CI_LANE_REF = re.compile(r"needs\.changes\.outputs\.(\w+)\s*==\s*'true'")

#: `ci.yml`'s lane classification, in the order the `case` tries the arms. First match wins, so
#: the order matters: `*.md` matches at any depth, and if prose came ahead of site, a
#: `manual/guide.md` would skip the site build while Cloudflare Pages still published it live.
_CI_LANE_ARMS = (
    ("manual/*|website/*", "site"),
    ("docs/*|.claude/*|*.md", "prose"),
    ("*", "code"),
)

#: Every lane each conditional job in `ci.yml` runs for. The two jobs with no lane in their
#: `if:` are excluded below and named there: `changes` produces the verdict and `ci-gate`
#: reports on every commit.
#:
#: `frontend` and `hygiene` each name `site` as well as the lane they were written for. Without
#: that, a commit touching only `manual/` or `website/` would run the site build alone, which
#: compiles a hand-edited generated page exactly as happily as a correct one, since both
#: guards below live in jobs that lane would not start.
_CI_JOB_LANES = {
    "check": {"code"},
    "frontend": {"code", "site"},
    "hygiene": {"prose", "site"},
    "docker": {"code"},
    "site": {"site"},
}

#: The guards that read `manual/` or `website/`, against the `ci.yml` job that runs each. Four
#: walks in this file read `manual/features.mdx`, `manual/**/*.mdx` and
#: `website/src/css/custom.css`; `manual.gen.test.ts` is the drift gate for every generated page
#: and is collected by `npm run test` in `frontend`.
_SITE_TREE_GUARDS = {
    "hygiene": SELF,
    "frontend": FRONTEND_SRC / "docs" / "manual.gen.test.ts",
}


def test_a_commit_touching_only_the_manual_runs_the_guards_that_read_it() -> None:
    """The site lane starts the jobs holding the guards for the trees it classifies.

    Three facts hold together here. `manual/` and `website/` classify as `site`, in an arm
    ordered ahead of prose. `frontend` and `hygiene` name `site` in their `if:` beside the
    lane each was written for. And the two guard files still sit where those jobs run them: a
    `manual.gen.test.ts` moved out of `frontend/src` would be dropped by vitest's include and
    report nothing, which is what a clean tree looks like.

    `if:` is what makes a skipped lane reportable, so widening one is safe for `CI gate`: a job
    skipped by an `if:` publishes a check run with conclusion `skipped`, which that gate counts
    as a pass, where a workflow skipped by its own `paths` filter publishes nothing at all.
    """
    workflow = yaml.safe_load(CI_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]

    decide = [s for s in jobs["changes"]["steps"] if s.get("id") == "decide"]
    assert len(decide) == 1, (
        f"expected one `decide` step in ci.yml's `changes` job, found {len(decide)}.\n"
        "The job's shape changed; fix this walk before trusting the arms below."
    )
    arms = tuple(_CI_LANE_ARM.findall(decide[0]["run"]))
    assert arms == _CI_LANE_ARMS, (
        f"ci.yml's lane classification is now {arms},\nexpected {_CI_LANE_ARMS}.\n"
        "Order is part of the pin: first match wins, and prose ahead of site re-opens #589."
    )

    lanes = {
        name: set(_CI_LANE_REF.findall(str(job["if"]))) for name, job in jobs.items() if "if" in job
    }
    unconditional = {n for n, job in jobs.items() if "if" not in job} | {
        n for n, seen in lanes.items() if not seen
    }
    assert unconditional == {"changes", "ci-gate"}, (
        f"ci.yml jobs that read no lane are now {sorted(unconditional)},\n"
        "expected ['ci-gate', 'changes']. Every other job reads the `changes` verdict rather\n"
        "than carrying globs of its own, and `CI gate` reports on every commit."
    )
    conditional = {n: seen for n, seen in lanes.items() if seen}
    assert conditional == _CI_JOB_LANES, (
        f"ci.yml's jobs now run for {conditional},\nexpected {_CI_JOB_LANES}.\n"
        "Dropping `site` from `frontend` or `hygiene` puts #783 back: a commit touching only\n"
        "manual/ or website/ builds the site and runs no test of either tree.\n"
        "The ship skill's paragraph on which jobs run says the same thing in prose (rule 144)."
    )

    for job, guard in _SITE_TREE_GUARDS.items():
        assert guard.is_file(), (
            f"{guard.relative_to(REPO)} reads manual/ or website/ and is run by ci.yml's\n"
            f"`{job}` job. It moved, so that job no longer guards those trees (#783)."
        )
        assert "site" in _CI_JOB_LANES[job], (
            f"the table above stopped running `{job}` for the site lane, and\n"
            f"{guard.relative_to(REPO)} is the guard that lane needs it for."
        )


BINARIES_WORKFLOW = REPO / ".github" / "workflows" / "binaries.yml"


def test_binaries_publish_is_gated_to_the_dev_ref() -> None:
    """A hand dispatch of binaries.yml on a branch may build and boot-probe, never publish.

    The Decide step's publish output feeds three channels at once: the dev-build prerelease,
    the snap edge channel, and the ghcr :dev arm64 fold. The workflow's own header recommends
    dispatching against a branch to prove a packaging change. Without the ref gate, ticking
    the publish input on that dispatch would replace all three with unmerged branch code
    described as dev until the next nightly. The gate is one line of shell the header's
    promise depends on, so its presence is pinned.
    """
    text = BINARIES_WORKFLOW.read_text(encoding="utf-8")
    assert '"${GITHUB_REF}" != "refs/heads/dev"' in text, (
        "binaries.yml's Decide step no longer refuses to publish from a non-dev ref:\n"
        "a branch dispatch with publish ticked would replace the dev-build prerelease,\n"
        "the snap edge channel, and the ghcr :dev image with unmerged branch code."
    )


#: Every ``run:`` script under `.github/workflows/` that turns on `pipefail`, counted so a
#: block leaving the walk is visible rather than silently dropping out of the ban below.
#: The other workflows set it nowhere, and a block without it is out of scope on purpose:
#: there the pipeline's status is the reader's, which is the answer the step wanted.
_PIPEFAIL_RUN_BLOCKS = 20


def test_no_pipefail_gate_reads_its_verdict_through_a_short_circuiting_pipe() -> None:
    """Under `pipefail` a pipeline reports its rightmost failure, and `head` makes one.

    `head -c N` and `grep -q` both exit as soon as they have their answer, which can kill the
    writer with SIGPIPE. The pipeline's status is then the writer's, so the step fails while
    the thing it was testing succeeded. Whether it fires depends on how much the writer
    produced: under the pipe buffer size, the writer finishes and exits 0 before either reader
    closes. So a healthy build whose output grows past that size can read as a failure with no
    code change at all.

    Accepted spellings: `| head`, `|head`, and the same two for `tail`, anywhere in a script
    that sets `pipefail`. A reader that short-circuits under another name is out of this
    check's reach and is named here rather than assumed covered. Redirect to a file and read
    the file instead.
    """
    workflows = REPO / ".github" / "workflows"
    scripts: list[tuple[str, str]] = []
    for path in sorted([*workflows.glob("*.yml"), *workflows.glob("*.yaml")]):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job_name, job in (workflow.get("jobs") or {}).items():
            for step in job.get("steps") or []:
                script = step.get("run")
                if isinstance(script, str) and "pipefail" in script:
                    scripts.append((f"{path.name}:{job_name}:{step.get('name', 'run')}", script))

    assert len(scripts) == _PIPEFAIL_RUN_BLOCKS, (
        f"the pipefail run blocks moved: {len(scripts)} found, "
        f"{_PIPEFAIL_RUN_BLOCKS} expected.\n"
        "Reconcile the count above by hand, then update _PIPEFAIL_RUN_BLOCKS. A block that\n"
        "left the walk is missing from the ban below as well as from this number.\n"
        "  " + "\n  ".join(name for name, _ in scripts)
    )

    offenders = [
        f"{name} -> {line.strip()}"
        for name, script in scripts
        for line in script.splitlines()
        if "| head" in line or "|head" in line or "| tail" in line or "|tail" in line
    ]
    assert not offenders, (
        "a pipefail'd workflow step decides on a pipeline whose reader short-circuits:\n  "
        + "\n  ".join(offenders)
        + "\n\nThe writer takes SIGPIPE once its output outgrows the pipe buffer, so the step\n"
        "fails on a healthy result. Redirect to a file and read the file instead:\n"
        '  curl -s "$url" > out.html || true\n'
        '  if grep -qi "<!doctype html>" out.html; then spa=true; fi'
    )


#: ``plan`` and the four jobs it fans out to. Pinned because the reconciliation below would be
#: vacuously true against a walk that stopped finding jobs: a publisher renamed out of the
#: scan is missing from the check and from its own count at the same time.
_EXPECTED_BINARIES_JOBS = 5


def test_every_nightly_publisher_gates_the_release_that_records_the_night() -> None:
    """The nightly's memory of "this sha is built" is only written when every target shipped.

    ``plan`` skips a whole scheduled run when the ``dev-build`` prerelease already targets
    dev's tip, and ``publish-dev`` is what moves that target. So the release doubles as the
    record of a finished night, and every job that publishes for one has to be a ``needs``
    of it: a target that failed must leave the sha unrecorded, or the next nightly reads the
    night as done and skips the retry. If ``docker-arm64`` were missing from that list, a
    failed arm64 image would be recorded as built, and ``:dev`` would keep serving an arm64
    layer older than its amd64 half until dev moved again.

    A publisher is any job gated on the publish decision, wherever it reads it: ``snap``
    checks it on the step that pushes to the store, ``docker-arm64`` on the job. The parsed
    job is searched rather than the file text, so neither placement can hide one.

    The second assertion is what makes the first safe. Adding a ``needs`` means ``publish-dev``
    now skips whenever that job skips, which is harmless only while ``docker-arm64`` cannot
    skip on its own: its ``if`` also reads ``build``, which is redundant only because
    ``plan`` never clears ``build`` without clearing ``publish`` in the same breath. Splitting
    those two assignments would make a no-op night stop refreshing the prerelease.
    """
    workflow = yaml.safe_load(BINARIES_WORKFLOW.read_text(encoding="utf-8"))
    jobs = workflow["jobs"]
    assert len(jobs) == _EXPECTED_BINARIES_JOBS, (
        f"expected {_EXPECTED_BINARIES_JOBS} jobs in binaries.yml, found {len(jobs)}: "
        f"{sorted(jobs)}\n\nIf you ADDED one, bump the number so the scan below covers it.\n"
        "If you did not, a job was renamed and dropped out of the publisher walk."
    )

    publishers = {
        name
        for name, job in jobs.items()
        if name not in {"plan", "publish-dev"}
        and "needs.plan.outputs.publish" in yaml.safe_dump(job)
    }
    assert publishers, (
        "no job in binaries.yml reads needs.plan.outputs.publish any more, so this test\n"
        "proves nothing. Either the publish decision was renamed, or the jobs that act on\n"
        "it were, and the walk above now returns an empty set that trivially passes."
    )
    recorded = set(jobs["publish-dev"]["needs"])
    assert publishers <= recorded, (
        f"binaries.yml publishes from {sorted(publishers - recorded)} without publish-dev\n"
        "depending on it, so a night where that target fails still moves the dev-build\n"
        "release onto the sha. plan reads the release to decide whether dev has moved, so\n"
        "the next nightly counts the night as done and never retries the failed target.\n"
        "Add the job to publish-dev's `needs` (#457)."
    )

    decide = next(s for s in jobs["plan"]["steps"] if s.get("id") == "decide")
    clears_build = [line for line in decide["run"].splitlines() if "build=false" in line]
    assert clears_build and all("publish=false" in line for line in clears_build), (
        "binaries.yml's Decide step turns off `build` without turning off `publish` in the\n"
        "same statement:\n" + "\n".join(f"  {line.strip()}" for line in clears_build) + "\n\n"
        "publish-dev needs docker-arm64, and docker-arm64's `if` also reads `build`. While\n"
        "those two are cleared together that extra condition is redundant and the two jobs\n"
        "skip as one. Split them and a build=false night skips docker-arm64 while publish\n"
        "stays true, which skips publish-dev with it and strands the prerelease."
    )


# --- the docs discipline -----------------------------------------------------------------
#
# These check the structure of docs/, never the truth of a sentence. CI can prove that an
# archived file says it is frozen; it cannot prove a paragraph is still accurate. The point is
# to make the cheap failures impossible so the expensive ones stay visible.


def test_status_doc_stays_small() -> None:
    """``docs/STATUS.md`` is the live state, and it only works while it is small.

    An append-only doc that grows past a few thousand lines makes each update start with
    reading enough of the file to find where the update belongs. A doc edited in place instead
    stays cheap to edit, and this budget is what keeps it that way.
    """
    lines = len(STATUS_DOC.read_text(encoding="utf-8").splitlines())
    assert lines <= STATUS_MAX_LINES, (
        f"docs/STATUS.md is {lines} lines, over its {STATUS_MAX_LINES}-line budget.\n"
        "Move reasoning to docs/DECISIONS.md, measured findings to docs/LEARNINGS.md, and the "
        "story of how a fix was chosen to docs/history/, then shorten what is left. Closed work "
        "leaves the file entirely. Do not raise this number to make the test pass."
    )


def test_status_doc_lines_stay_narrow() -> None:
    """No line of ``docs/STATUS.md`` is wider than the repo's one width.

    This is the other half of the line budget. With only a line cap, a file sitting at its
    limit can still absorb any amount of new text by lengthening a line that already exists: a
    "Decisions locked" cell once reached 21,210 characters, and an agent editing that row had
    to rewrite a paragraph-length line to change a phrase.

    A markdown table row cannot wrap, so this cap is also what keeps narration out of a table
    cell: at 100 columns a cell holds a phrase and nothing longer. The reasoning belongs in
    ``docs/DECISIONS.md``, where prose can wrap.
    """
    offenders = [
        f"  line {n} is {len(line)} columns: {line[:60]}..."
        for n, line in enumerate(STATUS_DOC.read_text(encoding="utf-8").splitlines(), start=1)
        if len(line) > STATUS_MAX_COLUMNS
    ]
    assert not offenders, (
        f"docs/STATUS.md has lines over its {STATUS_MAX_COLUMNS}-column budget:\n"
        + "\n".join(offenders)
        + "\n\nA table row cannot wrap, so a cell this long is narration in the wrong file. "
        "Cut the row to a phrase and move the reasoning to docs/DECISIONS.md."
    )


def _dagger_rows() -> set[str]:
    """Keys of the "Decisions locked" rows that promise a section in ``docs/DECISIONS.md``."""
    keys: set[str] = set()
    in_table = False
    for line in STATUS_DOC.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            in_table = line == "## Decisions locked"
            continue
        if not in_table or not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) == 2 and "†" in cells[1]:
            keys.add(cells[0])
    return keys


def test_the_documented_status_budget_matches_the_enforced_one() -> None:
    """The budget is stated in prose four times, so the prose is checked against the constants.

    One fact about how the tool works, written in several places by authors each reading a
    different one. Nothing here is generated, so a cap lowered in this file would leave four
    confident sentences quoting the old number, and a reader who trusts them would write to a
    budget that is no longer enforced. Naming the files in a failure message costs less than
    asking the next author to remember them.
    """
    phrase = f"{STATUS_MAX_LINES} lines and {STATUS_MAX_COLUMNS} columns"
    sites = [REPO / "AGENTS.md", DOCS / "README.md", STATUS_DOC]
    offenders = [
        str(p.relative_to(REPO)) for p in sites if phrase not in p.read_text(encoding="utf-8")
    ]
    assert not offenders, (
        f'these files no longer state the enforced budget as "{phrase}":\n'
        + "\n".join(offenders)
        + "\n\nCorrect the prose, or correct STATUS_MAX_LINES/STATUS_MAX_COLUMNS -- but do not "
        "raise a cap to make a test pass."
    )


#: The rewatch curve, as the two source comments quote it: dormancy band -> the percentage each
#: states. Both are prose justifying a shipped default (the 1,095-day dormancy floor, and the
#: 365/1825 UNWATCHED ramp), and the measurement behind them lives only in `docs/SIGNALS.md`.
#: No single constant ties the three together, since the engine that measured this curve is
#: gone.
_REWATCH_CURVE_CLAIMS = {
    "engine/gates.py": ("61%", "30%", "19%", "13%"),
    "engine/policy.py": ("61%", "13%"),
}


def test_the_rewatch_percentages_in_source_are_the_ones_signals_md_measured() -> None:
    """Checks that the file's most-quoted table agrees with what it quotes.

    Two docstrings in ``src/`` state percentages off the rewatch curve as the measured reason a
    shipped default is what it is, and neither is generated from anything. No constant in the
    tree carries those numbers today, so a re-measurement that edits ``docs/SIGNALS.md`` alone
    would leave two confident sentences quoting the old curve as justification for a floor
    derived from it. The operator reading the why-panel would then see a number nobody stands
    behind any more.

    Checked against the "Ground truth" table rather than against a copy here, so this test
    cannot drift from the measurement either. It names both source files in the failure, since
    a comment asking the next author to remember does nothing, and a failure message costs
    one line.
    """
    table = (DOCS / "SIGNALS.md").read_text(encoding="utf-8")
    heading = "## Ground truth: rewatch probability by dormancy"
    assert heading in table, f"{heading!r} is gone from docs/SIGNALS.md, so nothing anchors this"
    ground_truth = table.split(heading, 1)[1].split("###", 1)[0]

    offenders = []
    for rel, percentages in _REWATCH_CURVE_CLAIMS.items():
        source = (SRC / rel).read_text(encoding="utf-8")
        for percent in percentages:
            # `~61%` in the table, "about 61%" or "~61% of films" in the source.
            if percent not in source:
                offenders.append(f"{rel} no longer states {percent}")
            elif percent not in ground_truth:
                offenders.append(f"docs/SIGNALS.md's ground-truth table no longer states {percent}")
    assert not offenders, (
        "the rewatch curve is written in three places and they disagree:\n  "
        + "\n  ".join(sorted(set(offenders)))
        + "\n\nThe measurement is docs/SIGNALS.md's 'Ground truth' table. If it was re-measured, "
        "correct src/reaper/engine/gates.py's MinDormancyGate docstring and "
        "src/reaper/engine/policy.py's DEFAULT_MOVIE_POLICY signal comment in the same change -- "
        "both quote it as the reason a shipped default is the number it is."
    )


def test_every_decisions_section_matches_a_locked_decision_row() -> None:
    """``docs/STATUS.md`` and ``docs/DECISIONS.md`` name the same decisions, both ways.

    STATUS.md holds each choice as a phrase and marks with a dagger the ones whose reasoning
    lives in DECISIONS.md. That dagger is a promise to the reader, so it is checked: a section
    renamed on one side and not the other leaves either a pointer into nothing or reasoning
    nobody can find from the table. This is one fact written in two places, so the test names
    the other file rather than leaving a comment asking the next author to remember.
    """
    sections = {
        line.removeprefix("## ").strip()
        for line in DECISIONS_DOC.read_text(encoding="utf-8").splitlines()
        if line.startswith("## ")
    }
    rows = _dagger_rows()
    assert len(rows) == DECISION_SECTIONS, (
        f"the dagger walk collected {len(rows)} rows of 'Decisions locked', expected "
        f"{DECISION_SECTIONS}. Reconcile by hand, then correct DECISION_SECTIONS: comparing two "
        "collections cannot tell a row that agrees from one that fell out of the walk (rule 145)."
    )
    assert sections == rows, (
        "docs/DECISIONS.md sections and the daggered rows of docs/STATUS.md disagree.\n"
        f"  sections with no daggered row: {sorted(sections - rows)}\n"
        f"  daggered rows with no section: {sorted(rows - sections)}"
    )


def _worked_example_facts(*, watchers: int) -> Facts:
    """The one title every worked example in the repo is written about."""
    return Facts(
        title="A Film",
        days_observed_unwatched=Known(value=2059, source="t"),
        distinct_watchers=Known(value=watchers, source="t"),
        distinct_watchers_all_time=Known(value=max(watchers, 1), source="t"),
        size_bytes=Known(value=5_900_000_000, source="radarr"),
        imdb_rating_tenths=Known(value=54, source="imdb"),
        imdb_votes=Known(value=6_000, source="imdb"),
        season_rank=Absent(source="radarr"),
        is_streaming_now=Known(value=False, source="t"),
        is_managed=Known(value=True, source="radarr"),
        in_curated_list=Absent(source="lists"),
        is_whitelisted=Known(value=False, source="plex"),
        history_reach_days=Known(value=3_000, source="t"),
    )


def _checked_examples() -> dict[str, list[Path]]:
    """Each real "checked, did not fire" sentence, against the files quoting that one.

    Derived by running the gate, never transcribed by hand. Two different gates, because the
    docs do not all illustrate the same lane: the panel's own worked example is the dormancy
    sentence, and the manual's is the popularity one.
    """
    dormancy = MinDormancyGate(GateConfig(threshold=1_095))
    popularity = ServerPopularityGate(GateConfig(threshold=3, window_days=365))
    examples = {
        reason_text(dormancy.evaluate(_worked_example_facts(watchers=0)).detail): [
            REPO / "README.md",
            DECISIONS_DOC,
            SRC / "engine" / "explanation.py",
            FRONTEND_SRC / "components" / "WhyPanel.tsx",
            TESTS / "test_api.py",
        ],
        reason_text(popularity.evaluate(_worked_example_facts(watchers=2)).detail): [
            REPO / "manual" / "features.mdx",
        ],
    }
    assert len(examples) == 2, "two gates produced the same sentence; the guard lost a lane"
    return examples


def test_the_documented_checked_example_is_one_a_gate_emits() -> None:
    """Every file illustrating a checked protection quotes a string the code really builds.

    One fact about what the panel shows is written in six places, each by an author reading a
    different copy. An invented example reads as more specific and more reassuring than the
    real output, which is what makes a hand-written copy drift here in particular: it looks
    more convincing than the truth, so nobody double checks it.

    So the examples are derived here by running the gates, and this test names the other
    files rather than leaving a comment asking the next author to remember. Reword a gate's
    abstain branch and this fails with the list of files to correct.
    """

    # Both sides collapse to single spaces, because a doc wraps its prose and a quoted
    # sentence lands across two lines as often as not. That bounds the matcher to a
    # continuation line carrying no prefix of its own: a wrapped ``//`` comment keeps its
    # slashes and reads as a miss, which the message below tells the author to fix by
    # unwrapping. Only whitespace is normalized, never punctuation, since it is exactly the
    # punctuation that drifted in the invented copies.
    def flat(text: str) -> str:
        return " ".join(text.split())

    missing = [
        f"{path.relative_to(REPO)} no longer quotes {detail!r}"
        for detail, paths in _checked_examples().items()
        for path in paths
        if flat(detail) not in flat(path.read_text(encoding="utf-8"))
    ]
    assert not missing, (
        "a gate's wording moved and its documented copies did not follow:\n"
        + "\n".join(f"  {line}" for line in missing)
        + "\nQuote the new sentence verbatim in each file listed, in this same change."
    )


def test_no_file_invents_a_floor_the_operator_never_reads() -> None:
    """``your floor is`` is the tell of the invented example, and no gate says it.

    The positive test above pins the files that already quote the real string. It cannot see
    a new file inventing a new example the same way. Every real string names the bar in the
    operator's own words ("past the 3 years it has to sit unwatched first", "below the 7.5
    you keep"), never as "your floor is N". A gate that legitimately starts saying this must
    retire the ban in the same change.
    """
    haystacks = [*_source_files_to_scan(), REPO / "README.md", REPO / "manual" / "features.mdx"]
    offenders = [
        f"{path.relative_to(REPO)}:{n}"
        for path in haystacks
        if path.is_file() and path != SELF
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "your floor is" in line
    ]
    assert not offenders, (
        "no gate emits 'your floor is'; quote a real detail from src/reaper/engine/gates.py:\n"
        + "\n".join(offenders)
    )


#: The product tagline. One fact, stated on every surface that introduces Reaper.
TAGLINE = "Grave decisions, clearly explained"

#: The surfaces that state it. Written from the spec rather than scanned, because the slot is
#: not the fact: the recovery card fills the same ``auth-tagline`` element with "Single-use
#: admin access", which names that card and is correct, so a scan of the slot would demand the
#: tagline in the one place it does not belong.
TAGLINE_SITES = (
    "README.md",
    # The masthead (App.tsx) and the sign-in card (Login.tsx) both read the catalog's one
    # `shell.app.brandTagline` key, so the catalog is their site. The frontend's key gate
    # holds each component to that key.
    "frontend/src/locales/en/ui.json",
    "website/docusaurus.config.ts",
    "manual/index.mdx",
    "src/reaper/main.py",
    "scripts/gen_screenshot_mockup.py",
)

#: What the sign-in card said instead, until it was the only surface saying anything else.
RETIRED_TAGLINE = "Explainable pruning for Plex"


def test_every_surface_states_the_same_tagline() -> None:
    """The words under the mark are the same words wherever the app introduces itself.

    The masthead, the README, the manual's site header, and the API's own description all
    state this string. A surface that drifts to its own wording goes unnoticed as long as
    nobody reads two of these at once, since each is written by someone reading a different
    one.

    A tagline is retired by editing this constant, which fails here naming every file still
    on the old words.
    """
    absent = [
        site for site in TAGLINE_SITES if TAGLINE not in (REPO / site).read_text(encoding="utf-8")
    ]
    assert not absent, (
        f"these surfaces no longer state the tagline {TAGLINE!r}:\n"
        + "\n".join(f"  {site}" for site in absent)
        + "\nSay the same words on every one, in this same change."
    )


def test_the_tagline_sites_all_exist() -> None:
    """A site renamed out from under the list above drops silently out of the guard.

    ``read_text`` would raise there, which fails for the wrong reason and reads as a broken
    test rather than a missing surface.
    """
    gone = [site for site in TAGLINE_SITES if not (REPO / site).is_file()]
    assert not gone, (
        "TAGLINE_SITES names files that are not there; re-point it at where each surface "
        f"moved to: {gone}"
    )


def test_no_surface_keeps_the_retired_tagline() -> None:
    """The positive test cannot see a new surface inventing its own words.

    This check catches the one wording already known to have drifted, including a revert
    back to it, at the cost of one grep.
    """
    haystacks = [
        *_source_files_to_scan(),
        REPO / "README.md",
        *(REPO / "manual").rglob("*.mdx"),
    ]
    offenders = [
        f"{path.relative_to(REPO)}:{n}"
        for path in haystacks
        if path.is_file() and path != SELF
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if RETIRED_TAGLINE in line
    ]
    assert not offenders, (
        f"{RETIRED_TAGLINE!r} was retired; the tagline is {TAGLINE!r}:\n" + "\n".join(offenders)
    )


def test_archived_docs_declare_they_are_frozen() -> None:
    """Every file in ``docs/history/`` says so in its own banner.

    An archived doc that reads like a live one is worse than no doc: the review it holds was
    remediated, so its "still open" claims actively mislead whoever reads it next.
    """
    offenders = [
        str(p.relative_to(REPO))
        for p in sorted(HISTORY.rglob("*.md"))
        if "FROZEN" not in "".join(p.read_text(encoding="utf-8").splitlines(keepends=True)[:30])
    ]
    assert not offenders, "archived docs must open with a FROZEN banner:\n" + "\n".join(offenders)


#: A FILE under ``docs/history/``. The directory on its own is not one, and the status-doc
#: budget above tells an author to move the story of a fix there, which is where a retired
#: narrative goes. Naming a file in it inside an instruction is the defect.
_ARCHIVED_FILE = re.compile(r"docs/history/\S+\.md")


def _assert_messages(path: Path) -> list[tuple[int, str]]:
    """Every ``assert`` message in a file, as ``(line, its literal text)``.

    The constants are joined with nothing between them, so a message written as a dozen adjacent
    string literals reads back as one sentence, which is how every long one in this suite is
    written. An interpolated value contributes nothing, and the test below states that bound.
    """
    return [
        (
            node.lineno,
            "".join(
                n.value
                for n in ast.walk(node.msg)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
            ),
        )
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Assert) and node.msg is not None
    ]


def test_no_failure_message_sends_an_author_into_the_frozen_archive() -> None:
    """A gate's message is an instruction, and nothing under ``docs/history/`` can be edited.

    A failure message that tells the author to bump a figure inside an archived plan cannot
    be followed, since that file's own banner says not to update it. Following it anyway
    would also make a correct historical record false, since every figure there is a
    measurement tied to a specific commit.

    A docstring may still cite the archive for the reasoning behind a decision, which is why
    the plan is archived rather than deleted. This check reads assert messages alone.

    What it cannot see is a message built from a path assembled at runtime, such as an
    f-string over a tuple, rather than written as a literal string. A gate whose message is
    built that way needs to be found by reading, not by this check.

    Deliberately not a count. The population is every assert in the suite and it grows with
    ordinary writing, so a number here would be bumped without being read. The non-empty
    assertion below is what catches a walk that collected nothing at all.
    """
    #: The spellings the matcher takes and the ones it drops, run rather than claimed.
    #: A path hard-wrapped across two literals joins whole above. One wrapped at the slash,
    #: with the newline inside the literal, does not, and that is the hole this cannot close.
    assert _ARCHIVED_FILE.search("docs/history/SIMPLIFICATION_PLAN.md's S7 paragraph")
    assert _ARCHIVED_FILE.search("`docs/history/SIMPLIFICATION_" + "PLAN.md`")
    assert not _ARCHIVED_FILE.search("docs/history/\nSIMPLIFICATION_PLAN.md")
    assert not _ARCHIVED_FILE.search("move the story of how a fix was chosen to docs/history/")

    scanned = [
        (path, line, text)
        for path in sorted(TESTS.rglob("*.py"))
        for line, text in _assert_messages(path)
    ]
    assert scanned, "the walk read no assert messages at all, so it can report nothing"
    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{line}"
        for path, line, text in scanned
        if _ARCHIVED_FILE.search(text)
    ]
    assert not offenders, (
        "these failure messages name a file under docs/history/:\n"
        + "\n".join(offenders)
        + "\n\nThat tree is frozen, so the author cannot do what the message asks. State the "
        "figure's live home and stop there, and leave the archived copy at what it measured."
    )


def test_live_docs_carry_no_unresolved_placeholders() -> None:
    """A live doc never ships a ``TBD``.

    An unresolved ``(dev @ TBD)`` commit placeholder left in a live doc is a fact nobody
    finished writing. Placeholders in ``docs/history/`` are fine, since that file is a record
    of what was written then.
    """
    offenders = [
        f"{p.relative_to(REPO)}:{n}"
        for p in _live_docs()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if "TBD" in line
    ]
    assert not offenders, "resolve or remove these placeholders:\n" + "\n".join(offenders)


def test_docs_referenced_from_code_exist() -> None:
    """A ``docs/…`` path named in code resolves to a real file.

    Moving a doc without updating the comments that cite it leaves a reader chasing a path
    that is not there.
    """
    ref = re.compile(r"docs/[\w./-]+\.md")
    dangling: list[str] = []
    for path in [*_code_files(), REPO / "pyproject.toml"]:
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in ref.finditer(line):
                if not (REPO / match.group(0)).is_file():
                    dangling.append(f"{path.relative_to(REPO)}:{lineno} -> {match.group(0)}")
    assert not dangling, "these doc paths do not exist:\n" + "\n".join(dangling)


#: A dotted citation of one of this repository's own symbols, as prose writes it:
#: ``api.review._chip``, ``services.snapshot.build_facts``, ``engine.gates.PROTECT``. Anchored
#: on the four layered packages plus ``db`` and ``auth``, because those are the names that
#: appear bare in a comment. A fully-qualified ``reaper.api.review._chip`` matches too, since
#: the pattern is not anchored at a word start on the left.
#: A leading ``/`` is what tells a citation from a URL or a file path, and nothing else does:
#: ``https://api.github.com``, ``https://api.radarr.video/v1/…`` and
#: ``frontend/src/api.test.ts`` are all shaped exactly like ``api.review._chip``, and two of
#: the three sit in the same double backticks this repository cites code with. So the pattern
#: refuses a match preceded by a slash.
#: The lookbehind refuses ``/`` and a word character but not a dot, so a fully-qualified
#: ``reaper.api.review._chip`` matches on its ``api.`` segment. Adding a dot to that class
#: would read as tighter but would silently drop every ``:func:`reaper.…``` cross-reference in
#: the tree, which is how those references are written.
@functools.cache
def _ui_catalog_leaves() -> tuple[tuple[str, str], ...]:
    """Every (dotted key, message) leaf of the hand-edited en-US UI catalog."""
    catalog = json.loads((FRONTEND_SRC / "locales" / "en" / "ui.json").read_text(encoding="utf-8"))
    leaves: list[tuple[str, str]] = []

    def walk(node: object, prefix: str) -> None:
        if isinstance(node, str):
            leaves.append((prefix, node))
            return
        assert isinstance(node, dict)
        for name, child in node.items():
            walk(child, f"{prefix}.{name}" if prefix else name)

    walk(catalog, "")
    return tuple(leaves)


def _ui_catalog_keys() -> frozenset[str]:
    """Every dotted key a citation can legitimately name: leaves, the ``t()`` shape, plus every
    section path above them, the ``composeIn(namespace, reason)`` shape.

    A namespace argument names a section, never a leaf. ``composeIn("services.discord.testResult",
    reason)`` looks up ``services.discord.testResult.<reason.k>``, so the bare section is what
    the code and its comments cite, and ``services.discord.testResult`` on its own is a dict
    in ``ui.json``, not a string. ``_ui_catalog_leaves()`` stays leaf-only for its other
    callers (the word-scan tests), which read each entry as a rendered message.
    """
    catalog = json.loads((FRONTEND_SRC / "locales" / "en" / "ui.json").read_text(encoding="utf-8"))
    keys: set[str] = set()

    def walk(node: object, prefix: str) -> None:
        if prefix:
            keys.add(prefix)
        if isinstance(node, str):
            return
        assert isinstance(node, dict)
        for name, child in node.items():
            walk(child, f"{prefix}.{name}" if prefix else name)

    walk(catalog, "")
    return frozenset(keys)


_DOTTED_SYMBOL = re.compile(
    r"(?<![/\w])(api|services|clients|engine|db|auth)((?:\.[a-z_][\w]*)+)\.([A-Za-z_]\w{1,})\b"
)


def test_a_dotted_symbol_citation_resolves_to_a_real_symbol() -> None:
    """A comment naming ``package.module.symbol`` names one that exists.

    This is the same supply-chain check as ``test_docs_referenced_from_code_exist`` above, but
    for a symbol citation instead of a ``docs/`` path: a comment pointing at a symbol should
    still resolve after the symbol's module moves or splits.

    What this catches: a retired module named any of the three ways prose names one (a path, a
    bare module name, a dotted package path), and a symbol that is not reachable from the
    module cited. What this does not catch: a symbol that moved to a sibling module while the
    old module still imports it. ``api.simulate._replayed_evidence`` resolves green here,
    because ``simulate`` imports that name from ``review`` for its own use, and the guard
    cannot tell an import kept for use from one kept by accident. A stricter "defined here"
    check would also flag every monkeypatch target in the suite, since
    ``services.snapshot.utcnow`` is imported into ``snapshot``, which is exactly why patching
    it works there. That trade would swap this gap for a much larger false-positive class, so
    this check accepts the gap instead.

    Deliberately not a count. The population is every comment in the tree and it moves with
    ordinary writing, so a number here would be bumped without being read. What cannot drift
    is whether each one resolves.
    """
    import importlib
    import inspect

    #: A dotted name ending in one of these is a filename, not a symbol: `api.types.gen.ts`.
    suffixes = (".ts", ".tsx", ".py", ".md", ".mdx", ".json", ".css", ".html", ".yml", ".yaml")
    #: This file names the retired module to declare it, in `retired_modules` and in the prose
    #: explaining why the tombstone exists, so the tombstone check skips its own declaration.
    #: Scoped to that check alone: the dotted check below still reads this file.
    declares_the_tombstone = REPO / "tests" / "test_repo_hygiene.py"

    #: Every module under `src/reaper/`, to check the other two spellings prose uses for one.
    #: `api/routes.py` (a path) and `routes._chip` (a bare module name) are cited as often as
    #: the dotted form, and the pattern above misses both, since it requires a package prefix
    #: and refuses a leading slash. A guard covering only the dotted spelling misses citations
    #: written the other two ways.
    modules = {
        str(q.relative_to(REPO / "src" / "reaper")) for q in (REPO / "src" / "reaper").rglob("*.py")
    }
    #: The retired module's other two spellings, tombstoned rather than derived. A "does this
    #: path exist" check cannot be general here: prose legitimately names files the tree does
    #: not have yet, such as a planned or proposed module, so a derived check would flag the
    #: plan for planning. What is not legitimate is naming a module that used to exist and does
    #: not any more, which is exactly what a split leaves behind, so this is a list of one line
    #: per retirement.
    #: The bare form is undecidable in prose on its own: `routes._chip` and a local
    #: `result._asdict` are the same shape, and not every real site quotes it in backticks. So
    #: this is keyed on the retired name rather than derived. One entry per retirement:
    #: package, then module.
    retired_modules = {"routes": "api"}
    names = "|".join(retired_modules)
    packages = "|".join(dict.fromkeys(retired_modules.values()))
    cites = re.compile(rf"(?<![\w/.])(?:(?:{packages})/)?({names})\.(py\b|_?[A-Za-z]\w*)")
    assert modules, "the module walk found nothing, so every check below passes vacuously"

    dangling: list[str] = []
    for path in (*_code_files(), *_live_docs()):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if path != declares_the_tombstone:
                for m in cites.finditer(line):
                    dangling.append(
                        f"{path.relative_to(REPO)}:{lineno} -> {m.group(0)} "
                        f"({m.group(1)}.py was retired; it is now several modules)"
                    )
            for match in _DOTTED_SYMBOL.finditer(line):
                if match.group(0).endswith(suffixes):
                    continue
                # An i18n catalog key ("common.brand.discord") is shaped exactly like a
                # dotted citation of `reaper.common`. It resolves in its own symbol table,
                # the en-US catalog, and the frontend's missing-key gate (i18n-keys.test.ts)
                # is what holds a stale one, so this guard defers.
                if match.group(0) in _ui_catalog_keys():
                    continue
                package, middle, symbol = match.groups()
                # Resolve by importing the longest prefix that is a module, then walking what
                # is left with getattr. A citation is not always module-then-symbol: `httpx2`
                # in `clients.base.httpx2.AsyncHTTPTransport` is an alias bound inside a
                # module, and a monkeypatch target reads the same way. Splitting on the last
                # dot instead would flag every one of those as a missing module.
                parts = f"reaper.{package}{middle}.{symbol}".split(".")
                mod, depth = None, 0
                for i in range(len(parts), 1, -1):
                    try:
                        mod = importlib.import_module(".".join(parts[:i]))
                        depth = i
                        break
                    except ImportError:
                        continue
                if mod is None:
                    dangling.append(
                        f"{path.relative_to(REPO)}:{lineno} -> {match.group(0)} "
                        f"(no module under reaper.{package})"
                    )
                    continue
                rest = parts[depth:]
                if rest:
                    target: object | None = mod
                    for attr in rest:
                        target = getattr(target, attr, None)
                        if target is None:
                            break
                    if target is not None:
                        continue
                    symbol = rest[-1]
                    module = ".".join(parts[:depth])
                else:
                    continue
                # A method is cited as ``services.executor.execute``, without its class, because
                # the module has one obvious owner and the prose reads better for it. Accept the
                # symbol anywhere in the module's own classes.
                on_class = any(
                    inspect.isclass(member)
                    and member.__module__ == module
                    and hasattr(member, symbol)
                    for member in vars(mod).values()
                )
                if not on_class:
                    dangling.append(
                        f"{path.relative_to(REPO)}:{lineno} -> {match.group(0)} "
                        f"({symbol} is not in {module})"
                    )
    assert not dangling, (
        "these dotted citations do not resolve. A comment naming a symbol is part of that\n"
        "symbol's supply chain (rule 64): when it moves, the citation moves with it in the same\n"
        "change. Re-path each, or delete the citation if the thing it named is gone:\n  "
        + "\n  ".join(dangling)
    )


def test_live_docs_do_not_restate_the_numbered_rules() -> None:
    """The numbered rules have exactly one home: ``AGENTS.md`` and ``.claude/rules/``.

    Two review passes each carried their own "Agent Rules" section, and those wordings were
    deliberately changed when they were merged into the rules files. A second copy in a live
    doc is a copy that will disagree.
    """
    heading = re.compile(r"^#+\s.*agent rules", re.IGNORECASE)
    offenders = [
        f"{p.relative_to(REPO)}:{n}"
        for p in _live_docs()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        if heading.match(line)
    ]
    assert not offenders, "the rules live in .claude/rules/, not in docs/:\n" + "\n".join(offenders)


# Every notice the app renders, counted once. The assertion below cannot tell a notice that
# complies from one that dropped out of the walk, and reads green either way.
#
# Re-derive this number by running the test. Never update it by hand arithmetic on a diff.
_EXPECTED_NOTICES = 140


def _shipped_tsx() -> list[Path]:
    """The .tsx the app actually ships: no tests, no test harness."""
    return [
        p
        for p in FRONTEND_SRC.rglob("*.tsx")
        if ".test." not in p.name and "test" not in p.relative_to(FRONTEND_SRC).parts
    ]


def test_every_notice_goes_through_the_one_component_that_announces_it() -> None:
    """A hand-rolled ``.notice`` is a notice no screen reader will read out.

    Nothing the app says after an operator presses something, such as a failed save, a
    refused switch, or a wrong password on the control that arms deletion, reaches a screen
    reader unless it goes through ``Notice``. ``Notice`` owns ``role="alert"`` so the answer
    is written once, which is what stops the next copy being written by hand and shipping
    mute.

    The count is here rather than only the ban because a name-only ban cannot tell a
    component that carries no notice from one carrying it under a spelling the walk cannot
    see, so the count is checked against both ``Notice.tsx``'s own docblock and
    ``Notice.test.tsx``.
    """
    component = FRONTEND_SRC / "components" / "Notice.tsx"
    # Read the whole ``className`` value, a quoted literal or a ``{...}`` expression, and
    # then every quoted run inside it. A ternary and a template literal are ordinary ways to
    # write this attribute, and a pattern anchored on a quote immediately after
    # ``className=`` or after ``{`` would parse neither, going blind to a component whose
    # className is a ternary such as
    # ``className={runPending ? "help" : "notice notice-error"}``.
    #
    # The bare ``notice`` token, not a substring of one: ``budget-notice`` and ``kept-notice``
    # are layout classes that ride on a Notice via its ``className`` prop, and a ``\bnotice\b``
    # match counts them as offenders because the hyphen is a word boundary.
    #
    # ``_strip_prose`` is deliberately not used here. It drops every backticked span, which in
    # a .tsx file is a template literal rather than prose, so it would blind this check to one
    # of the two forms it needs to catch. Whole-line comments are skipped instead.
    attr = re.compile(r"className=(\{(?:[^{}]|\{[^{}]*\})*\}|\"[^\"]*\"|`[^`]*`)")
    quoted = re.compile(r"\"([^\"]*)\"|`([^`]*)`")
    offenders = list(
        dict.fromkeys(
            f"{p.relative_to(REPO)}:{n}"
            for p in _shipped_tsx()
            if p != component
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
            if not line.lstrip().startswith(("//", "*", "/*", "{/*"))
            for m in attr.finditer(line)
            for q in quoted.finditer(m.group(1))
            for g in q.groups()
            if g and "notice" in g.split()
        )
    )
    assert not offenders, (
        "these write a .notice class by hand, so they render with no role and are silent to a\n"
        "screen reader. Use <Notice tone=...>, which carries role=alert; pass `standing` only\n"
        "for text that is part of the page rather than a reaction to something:\n"
        + "\n".join(offenders)
    )

    used = sum(
        len(re.findall(r"<Notice[\s/>]", p.read_text(encoding="utf-8")))
        for p in _shipped_tsx()
        if p != component
    )
    assert used == _EXPECTED_NOTICES, (
        f"expected {_EXPECTED_NOTICES} <Notice> call sites, found {used}.\n"
        "If you ADDED or REMOVED a notice, bump _EXPECTED_NOTICES. Do NOT touch the 109 in\n"
        "Notice.tsx's docblock and Notice.test.tsx: that is how many hand-rolled notices this\n"
        "replaced, a fact about the past, not a count of what is here now (rule 144).\n"
        "If you added nothing, one dropped out of the walk: the ban above passes happily on\n"
        "a notice it can no longer see."
    )


# Every notice that opts out of announcing itself. The count above proves a notice exists,
# and says nothing about whether it speaks; this is the count for that other direction.
#
# Re-derive this number by running the test. Never update it by hand arithmetic on a diff.
_EXPECTED_STANDING = 38

# ``standing`` as a JSX attribute, never as a substring of a class name or a word in prose.
_STANDING_ATTR = re.compile(r"(?<![\w-])standing(?![\w-])")

# How far above a call site its justification may sit. Wide enough for the comment to precede a
# multi-line mount condition, narrow enough that the next notice down cannot borrow it.
_JUSTIFY_WINDOW = 12


def _notice_openings(text: str) -> list[tuple[int, str]]:
    """Every ``<Notice`` opening tag, as ``(line number, attribute text)``.

    Reads the whole tag rather than anchoring on a delimiter, since a pattern anchored on a
    quote would go blind to a ternary ``className``. The tag ends at the first ``>`` at brace
    depth zero and outside a string, so ``key={b.key}``, ``className={cx ? a : b}`` and a
    tag broken across five lines all read the same way.
    """
    out: list[tuple[int, str]] = []
    for match in re.finditer(r"<Notice(?![\w])", text):
        i, depth, quote = match.end(), 0, ""
        while i < len(text):
            ch = text[i]
            if quote:
                if ch == quote:
                    quote = ""
            elif ch in "\"'`":
                quote = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch == ">" and depth == 0:
                break
            i += 1
        out.append((text.count("\n", 0, match.start()) + 1, text[match.end() : i]))
    return out


def test_the_matcher_for_standing_reads_every_spelling_the_tree_uses() -> None:
    """The spellings a source-text scan accepts are written down and driven, both ways.

    A pattern anchored on a quote cannot parse a ternary ``className``, so the ban this sits
    beside would go blind to a Notice written that way. The accepted and rejected forms are a
    table here rather than a claim in a comment, and the walk below is only as good as this.
    """
    accepted = [
        '<Notice tone="warn" standing>',
        '<Notice tone="warn" standing as="div">',
        '<Notice standing tone="error">',
        '<Notice key={b.key} tone="warn" standing>',
        '<Notice tone="warn" className="kept-notice" standing>',
        '<Notice\n  tone="warn"\n  standing\n>',
        '<Notice tone={bad ? "error" : "warn"} standing>',
        "<Notice tone={t} standing />",
    ]
    rejected = [
        '<Notice tone="warn">',
        '<Notice tone="warn" className="standing-room">',
        '<Notice tone="warn" className="restore-armed" as="div">',
        # The word inside the CHILDREN is not the attribute, so the tag reader must stop at `>`.
        '<Notice tone="warn">A standing restore is armed.</Notice>',
        '<Notice\n  tone="warn"\n  as="div"\n>',
    ]
    for spelling in accepted:
        opens = _notice_openings(spelling)
        assert len(opens) == 1, f"did not read one tag out of {spelling!r}"
        assert _STANDING_ATTR.search(opens[0][1]), f"missed `standing` in {spelling!r}"
    for spelling in rejected:
        opens = _notice_openings(spelling)
        assert len(opens) == 1, f"did not read one tag out of {spelling!r}"
        assert not _STANDING_ATTR.search(opens[0][1]), f"read `standing` into {spelling!r}"


def test_every_silent_notice_says_why_it_is_silent() -> None:
    """``standing`` takes a notice out of the screen reader's path, so it argues for itself.

    ``Notice`` announces by default, and the flag is the opt-out, which makes the flag the
    only thing standing between an operator and a message they will never hear. A notice that
    is page furniture and interrupts anyway is one mistake; a notice that silences a real
    reaction with no explanation is the other, and it is the one that is silent in both the
    app and the diff, so ``Notice.tsx`` asks for the reason in a comment at the call site,
    since prose cannot bind an author who never read it.

    What this proves is that a reason was written, never that it is true: whether a mount
    condition is really furniture is a judgment no regex makes. It is deliberately the cheap
    half: an author who has to name the condition out loud has already done the thinking a
    silent flag would skip. The window can also be satisfied by a neighbour's comment where
    two standing notices sit within ``_JUSTIFY_WINDOW`` lines, which is a false pass and not a
    false failure.
    """
    component = FRONTEND_SRC / "components" / "Notice.tsx"
    silent: list[str] = []
    unjustified: list[str] = []
    for path in _shipped_tsx():
        if path == component:
            continue
        lines = path.read_text(encoding="utf-8").splitlines()
        for lineno, attrs in _notice_openings("\n".join(lines)):
            if not _STANDING_ATTR.search(attrs):
                continue
            site = f"{path.relative_to(REPO)}:{lineno}"
            silent.append(site)
            above = lines[max(0, lineno - 1 - _JUSTIFY_WINDOW) : lineno - 1]
            if not any("standing" in line for line in above):
                unjustified.append(site)
    assert not unjustified, (
        "these pass `standing`, so a screen reader never announces them, and nothing above them\n"
        "says why. Name the mount condition in a comment at the call site: what makes this text\n"
        "part of the page rather than a reply to something the operator pressed.\n"
        + "\n".join(unjustified)
    )
    assert len(silent) == _EXPECTED_STANDING, (
        f"expected {_EXPECTED_STANDING} `standing` notices, found {len(silent)}.\n"
        "If you silenced a notice or gave one its voice back, bump _EXPECTED_STANDING and say\n"
        "which in the comment above it. If you changed neither, one dropped out of the walk and\n"
        "the justification check above is passing on a site it can no longer see (rule 145).\n"
        + "\n".join(silent)
    )


# Every handle on a read's failure the shipped app binds, by the file that binds it. Counted
# rather than banned, because a branch that tests a query's failure without asking whether the
# value is still in hand is easy to miss during review, and nothing else counts the population.
#
# What a handle is: one `error` or `isError` a component can branch on, resolved to the hook
# that produced it: `const { isError } = useQuery(…)`, `const { error: vocabError } =
# useQuery(…)`, and `libraries.isError` where `libraries` came from a `useQuery`. A file with
# three components each destructuring `isError` has three.
#
# What is in the walk, and what is not: reads are in; a mutation's `error` is an action
# failure, a different population that a different check covers, and is out. The two lists
# below are the whole of what the matcher will accept, and an initializer spelled `use*` that
# is in neither fails the test rather than being guessed at either way, since a new read hook
# silently landing in the mutation bucket is exactly how a site would go missing from this walk.
#
# Roughly half of these are deliberately undivided, and that is the point of counting rather
# than banning. Every safety indicator reads an unreadable state as unknown on purpose, which
# is fail-closed: `App`'s two `useSafety` gates, `DeletionToggle`, `ReapPlan` and
# `ReapConfirm`'s safety reads, both `usePlexTrash` call sites, `ReapBreakdown`'s unknown-size
# allowance and its ledger (which states delete counts, so a held one would show a stale
# number as current), `queueSettings`' allowance, and `PolicyEditor`'s simulator column, which
# argues the same thing in as many words. `RewatchLadder` joins them: it says "couldn't read"
# outright rather than holding a previous ladder on screen, because the ladder and the echo
# below it exist so the operator's percentage box means what it says, and a stale number would
# defeat that. A ban would have to exempt all of them; a count does not care which way a site
# resolved, only that nobody added one without deciding.
_QUERY_FAILURE_HANDLES = {
    "frontend/src/App.tsx": 6,
    "frontend/src/components/AboutPanel.tsx": 1,
    "frontend/src/components/BackupPanel.tsx": 1,
    "frontend/src/components/DeletionToggle.tsx": 1,
    "frontend/src/components/Fairness.tsx": 1,
    "frontend/src/components/GeneralPanel.tsx": 1,
    "frontend/src/components/JobsPanel.tsx": 2,
    # Whether each protection list is still protecting anything. Undivided on purpose, like
    # the safety reads above: this screen exists so an operator can tell a list that stopped
    # working from one that is simply not on a title's side, so an unreadable answer must say
    # it could not tell them. Keeping a previous good answer on screen would state that the
    # lists are fine at the one moment nobody knows whether they are, which is the direction a
    # keep list must never fail in. Both arms are pinned in `ListsPanel.test.tsx`.
    #
    # The second read is the list definitions, which decides whether a row exists at all:
    # failing it silently would render a page with no rows and an Add button, which reads as
    # "you have no lists" to an operator who has several. Both reads share one failure branch
    # for that reason, and each is driven into it on its own in the tests.
    "frontend/src/components/ListsPanel.tsx": 2,
    "frontend/src/components/LogsPanel.tsx": 1,
    "frontend/src/components/NotificationsPanel.tsx": 1,
    # The panel's JSX branches on one read, but ``usePlexLibraries`` returns a bag with two
    # members, so the walk counts two handles for it. Counted rather than excused, because the
    # population is the thing this pins.
    "frontend/src/components/PlexPanel.tsx": 6,
    # `RewatchLadder`'s `isError` is undivided, see the docstring above. The delete-threshold
    # slider's consequence sentence reads its own `["threshold-curve", mediaType]` query but
    # never destructures `isError`: it is a readout, not a safety indicator, so a failed or
    # pending read renders nothing rather than a divided isError/isPending state, which is
    # nothing here for this walk to count.
    "frontend/src/components/PolicyEditor.tsx": 5,
    "frontend/src/components/PolicyRuleEditors.tsx": 3,
    "frontend/src/components/ReapBreakdown.tsx": 3,
    "frontend/src/components/ReapConfirm.tsx": 2,
    # The pre-flight read says what would turn a real run away. Deliberately undivided in the
    # same way as the safety reads above: an unreadable setup status is unknown, and the page
    # says so rather than staying silent, because silence there reads as "nothing is missing"
    # over a run the server is about to refuse.
    "frontend/src/components/ReapPlan.tsx": 3,
    # A past report's bins. Undivided like the safety reads: an unreadable list says so, since
    # an empty one would read as a run that had no bins.
    "frontend/src/components/RecycleBins.tsx": 1,
    # The collection screen's three fate-lane reads (condemned/protected/abstained) each
    # branch on their own failure. `isPending` alone reads true on an error exactly as it does
    # on a success, so a lane that exhausted its retries would otherwise render as loaded with
    # its count defaulted to 0, a false zero that undercounts "N in the last scan". Undivided
    # like the safety reads above: a failed lane withholds the whole summary rather than
    # mixing two real counts beside a false one, in the same `.error` text the queue's own
    # never-loaded branch already uses.
    "frontend/src/components/ReviewQueue.tsx": 6,
    # Moved out of App.tsx with the component rather than added: the banner's amber "we could
    # not look" branch is the same handle it always had, now in its own module so the wizard
    # states the regime from the same declaration.
    "frontend/src/components/SafetyBanner.tsx": 1,
    "frontend/src/components/SectionNav.tsx": 1,
    "frontend/src/components/SecurityPanel.tsx": 1,
    # The library pickers consult the sync's failure as well as the query's. A read that lands
    # empty while the sync that would fill it fails is the ordinary answer when Plex is not
    # linked at all. Consulting only the query would state as fact that the server holds no
    # libraries of this kind, about a server nobody reached.
    #
    # The save handler reads two of those lists a second time, to answer a different question.
    # "May I prune against this list" is what it asks. A failed read there means the list is
    # merely out of date, and pruning against it would delete a stored mapping nothing
    # confirmed is gone. The render branches beside them already keep their grid and say it
    # may be stale, which is why `.data` alone could not answer this.
    "frontend/src/components/ServiceModal.tsx": 7,
    "frontend/src/components/ServicesPanel.tsx": 1,
    "frontend/src/components/SetupConnectStep.tsx": 1,
    # The same sync failure, on the step that renders the Libraries grid. Without this, an
    # empty grid says nothing at all, so "no libraries" and "we never got to look" would look
    # the same.
    "frontend/src/components/SetupPlexStep.tsx": 2,
    # Whether a restore is already armed. Never-loaded only: the modal mounts on the press and
    # holds no earlier good answer to keep, and falling through to the idle card would invite an
    # upload on top of a restore already staged.
    "frontend/src/components/SetupRestoreModal.tsx": 1,
    "frontend/src/components/SetupWizard.tsx": 1,
    "frontend/src/components/queueSettings.tsx": 1,
    # The policy editor's probe: what the engine says a rule would do at a value the operator
    # is dragging. A read whose hook nulls the answer on failure rather than leaving the last
    # one on screen, because the last one is about a value the operator has already moved
    # past, and a points figure under a slider reads as being about where the slider is now.
    #
    # This is one handle rather than two because the hook answers the read-or-action question
    # once and hands down a `failed` boolean, so `PolicyEditor` stays at 4: its branch is on
    # the derived flag and this walk never sees it. That is the arrangement this population is
    # meant to encourage: the decision is made in one place instead of re-made at every call
    # site.
    "frontend/src/usePolicyProbe.ts": 1,
}

# The hooks that hand back a read's failure. The last three wrap a ``useQuery`` in their own
# module, so the branch that acts on the failure is written at the call site and only this
# list reaches it.
_READ_HOOKS = {
    "useQuery",
    "useInfiniteQuery",
    "useSafety",
    "usePlexTrash",
    "useRunBins",
    "useHoldsBackUnmeasured",
    # Hands back ``{ libraries, sync }``, a query and the mutation that fills it when it has
    # never been filled. Filed as a read because the handle every call site branches on is the
    # query's, "could we read your Plex libraries", and a failed refetch there leaves the last
    # good list in the pickers, which is exactly the keep-your-content case. Its mutation half
    # is not unclassified by omission: ``PlexPanel`` renders ``sync.error`` through the action
    # slot it already shared with ``saveLibraries``.
    "usePlexLibraries",
    # Wraps the general-settings query and returns the whole result, so `GeneralPanel` still
    # branches on `general.isError` and the number does not move.
    "useGeneralSettings",
    # Wraps the reap-breakdown query and returns the whole result, so both the Reap page's
    # summary tiles and its reasons/ledger card branch on `counts.isError`/`counts.isPending`.
    "useReapCounts",
    # Wraps the executed-history query (GET /api/runs, paged) and returns the whole result
    # plus a `showMore` page-advance, so the Reap page's history card branches on
    # `history.isError`/`history.isPending` the same as a bare `useQuery` would.
    "useExecutedHistory",
}

# The hooks that hand back payload and no failure handle at all, so a member of their result
# named ``error`` is the server's word rather than a read that failed.
#
# ``ScanStatus.error`` is the case: the scan bar and the wizard both render "The scan hit a
# problem: {status.error}", which is a finished scan reporting what went wrong, not a failed
# read. Filing it as a read would add handles for branches that do not exist.
_PAYLOAD_HOOKS = {"useScanStatus"}

# The hooks whose failure is an action's, not a read's. Listed rather than assumed, so the
# walk fails on a hook it has never seen instead of quietly filing it here.
#
# ``useOverrideMutations`` hands back ``{ setOverride, clearOverride, refresh }``, and the
# call site reads ``setOverride.isError``, so it arrives here through the member branch of
# the walk rather than through a directly bound ``useMutation``. Both members are
# ``useMutation``, so a spare or a reap that fails is an action's failure. It is listed for
# the shape as much as the answer: a read hook written this way would otherwise be invisible
# to this walk, and listing it here stops the run until someone says which kind a new one
# like it is.
_ACTION_HOOKS = {"useMutation", "useOverrideMutations"}

# React Query's own hooks, whose result shape the walk already knows: a member other than
# ``error``/``isError`` is payload, never a nested failure handle. A custom hook's is unknown.
_QUERY_PRIMITIVES = {"useQuery", "useInfiniteQuery", "useMutation"}

_OBJECT_BINDING = re.compile(r"const\s+(\w+)\s*=\s*(use[A-Z]\w*)\s*[(<]")
_DESTRUCTURED_BINDING = re.compile(r"const\s*\{([^}]*)\}\s*=\s*(use[A-Z]\w*)\s*[(<]")


def _shipped_frontend_source() -> list[Path]:
    """The .ts and .tsx the app ships: no tests, no test harness, no ambient declarations."""
    return [
        p
        for p in sorted(FRONTEND_SRC.rglob("*.ts*"))
        if ".test." not in p.name
        and "test" not in p.relative_to(FRONTEND_SRC).parts
        and not p.name.endswith(".d.ts")
    ]


def _query_failure_handles() -> tuple[dict[str, int], set[str]]:
    """Read-failure handles per file, and every ``use*`` hook name the walk met.

    Both binding spellings the tree uses: the whole result (``const libraries = useQuery(…)``,
    counted once per ``.error`` / ``.isError`` the same file goes on to read) and the
    destructure (``const { isError } = useSafety()``), including a rename (``error:
    vocabError``). Comments come out first, since several of them quote these very expressions.

    A handle passed into a function or through a prop is resolved at the parent instead:
    ``NotInScanPanel`` takes a plain ``error`` boolean from its parent, and the parent's own
    handle is what is counted. That is the right end to count from, since the parent is where
    the query lives.
    """
    per_file: dict[str, int] = {}
    hooks: set[str] = set()
    for path in _shipped_frontend_source():
        text = _without_comments(path.read_text(encoding="utf-8"))
        name = str(path.relative_to(REPO))
        found = 0
        for match in _OBJECT_BINDING.finditer(text):
            binding, hook = match.group(1), match.group(2)
            # A payload hook's ``.error`` is the server's message on the value, so it is neither
            # counted nor left unclassified. Same exclusion the member branch below applies to
            # React Query's own hooks, for the same reason.
            if hook in _PAYLOAD_HOOKS:
                continue
            reads = [
                a
                for a in ("isError", "error")
                if re.search(rf"\b{re.escape(binding)}\.{a}\b", text)
            ]
            if reads:
                hooks.add(hook)
                found += len(reads) if hook in _READ_HOOKS else 0
        for match in _DESTRUCTURED_BINDING.finditer(text):
            inner, hook = match.group(1), match.group(2)
            for part in (p.strip() for p in inner.split(",")):
                if not part:
                    continue
                key, local = part.split(":", 1)[0].strip(), part.split(":", 1)[-1].strip()
                if key in ("error", "isError"):
                    hooks.add(hook)
                    found += 1 if hook in _READ_HOOKS else 0
                    continue
                # A bag: ``const { health } = usePlexHealth()``, where the handle is a member of
                # the returned object and the ``useQuery`` lives in the hook's own module.
                # Without this, the walk would resolve nothing, since the member is not named
                # ``error`` and the hook's own file binds it to a name this file never
                # mentions, so such a read would be absent from both the count and the
                # unknown-hook arm, landing nowhere while the gate stayed green. The tree
                # already spells hooks this way.
                #
                # Only for a hook whose result shape this walk does not already know. React
                # Query's own hooks return payload under ``data``, and two of the tree's scan
                # lines rename it (``const { data: status } = useQuery``) and then read
                # ``status.error``, the server's error message on the payload, not a handle.
                # Counting those would move the number for a read that does not exist.
                if hook in _QUERY_PRIMITIVES or hook in _PAYLOAD_HOOKS:
                    continue
                reads = [
                    a
                    for a in ("isError", "error")
                    if re.search(rf"\b{re.escape(local)}\.{a}\b", text)
                ]
                if reads:
                    hooks.add(hook)
                    found += len(reads) if hook in _READ_HOOKS else 0
        if found:
            per_file[name] = found
    return per_file, hooks


def test_every_query_failure_branch_is_counted() -> None:
    """A branch on a failed read is a decision, so a new one cannot arrive without one.

    React Query keeps the last good value through a failed refetch and raises the failure
    beside it, so ``isError`` alone answers "did a read fail", never "is there still something
    to show". Half the sites in this tree want the first question (a safety indicator reading
    unknown, which is fail-closed) and half want the second (a panel keeping its content and
    saying it may be stale). Both are correct; picking without noticing there is a choice is
    not.

    This pins the population, not the shape. It cannot tell a divided branch from an undivided
    one, since that would need the answer to a question only a human has, so a file that swaps
    one kind for the other reads green here. What it does is make a new branch, or a deleted
    one, land as a failure with the classification comment above it in the message.
    """
    per_file, hooks = _query_failure_handles()
    unknown = sorted(hooks - _READ_HOOKS - _ACTION_HOOKS - _PAYLOAD_HOOKS)
    assert not unknown, (
        "these hooks hand back an `error`/`isError` the walk has never seen, so it cannot say\n"
        "whether they are reads or actions and will not guess:\n  " + "\n  ".join(unknown) + "\n"
        "Add each to _READ_HOOKS (a read, whose failure leaves the last good value in hand),\n"
        "to _ACTION_HOOKS (a mutation, whose failure is an action's), or to _PAYLOAD_HOOKS (it\n"
        "returns the value alone, so `.error` on it is the server's message and not a handle)."
    )
    assert per_file == _QUERY_FAILURE_HANDLES, (
        "the query-failure population moved.\n"
        f"expected: {_QUERY_FAILURE_HANDLES}\nfound:    {per_file}\n"
        "A new one: decide which question it is asking before bumping the number here. If the\n"
        "surface should KEEP its content through a failed refetch, test `error && !data` and pair\n"
        "it with <StaleReadNotice what=... />, and pin both arms in a test: the never-loaded arm\n"
        "is why the branch exists and a fix that only deletes `isError` breaks it. If it is a\n"
        "safety indicator, reading unreadable as unknown is right and fail-closed; say so in a\n"
        "comment beside it, the way the sites named above do."
    )


# Every sentence in the shipped app that says the word "reload", by the file that renders it.
#
# A reload discards whatever is typed, staged or selected, and there is no ``beforeunload``
# handler anywhere in ``frontend/src`` to ask first, so this advice is destructive exactly
# where there is something to destroy. What is left here is a deliberate keep, classified
# rather than typed freely.
#
# Per file:
#   AboutPanel.tsx (1)       the About read's never-loaded branch
#   BackupPanel.tsx (1)      the backup summary's never-loaded branch
#   Fairness.tsx (1)         not advice: the Refresh button's ``title``, "Reload requests and
#                            watch history". It is in the walk because the walk matches a
#                            word, and dropping it by hand is how a matcher starts lying about
#                            its own scope
#   GeneralPanel.tsx (1)     the general settings' never-loaded branch
#   JobsPanel.tsx (2)        two never-loaded branches, the upkeep jobs and the shelf status
#   NotInScanPanel.tsx (1)   a read-only panel with no draft, on the arm where the list never
#                            landed
#   PlexPanel.tsx (1)        the panel's own never-loaded status read
#   PolicyEditor.tsx (1)     the policy's never-loaded branch, above no form
#   ReapBreakdown.tsx (1)    the ledger's refusal, which is undivided on purpose
#   ReapConfirm.tsx (1)      the not-armed branch, before the confirmation box exists
#   ReapPlan.tsx (1)         the plan loader
#   RestoreCard.tsx (3)      the stopping state: the sentence, the button that performs it,
#                            and the call that button makes. The one site here where the
#                            advice is not about a failed read: it renders only after the
#                            operator presses `Restart now` and the server accepts it, so the
#                            page is about to stop answering whatever anyone does. Nothing is
#                            on screen to lose, since the staged summary and the password
#                            typed against it were used two states earlier, at the confirm,
#                            and what comes back is a different database anyway
#   SecurityPanel.tsx (1)    the security settings' never-loaded branch
#
# The component tree explains why some reads are safe to leave: ``<main>`` is a plain ternary
# on one ``view`` state, so exactly one section is mounted. The plan loader, the ledger
# refusal, and the not-in-scan panel all sit in a different arm from ``ReviewQueue``, so
# reaching them has already unmounted the queue and destroyed the selection, so their advice
# costs nothing the queue owned. The reap sheet is different: it renders outside ``<main>``,
# gated on ``reapSheetRun``, which the reap bar's View sets without touching ``view``, so it
# opens over a mounted queue by construction. Its line points at the close the modal already
# has, and ``App.tsx`` is gone from this dict.
_RELOAD_ADVICE = {
    # The word survives inside the backup.restore.reloadButton key literals; the advice
    # itself lives in the catalog row below.
    "frontend/src/components/RestoreCard.tsx": 2,
    # Every converted surface's advice, one count per catalog message carrying the word, plus
    # the catalog's own reloadButton label.
    #
    # Two entries are the error catalog's own English, already used server-side in
    # ``reaper.refusal.MESSAGES``: ``error.lists.not_found`` ("That list no longer exists.
    # Reload the page.") fires from an edit or remove on a list already gone, so there is no
    # draft worth keeping, since the thing it was an edit of no longer exists.
    # ``error.runs.confirmation_mismatch`` ("... Reload, review, and confirm again.") fires
    # when the reap plan on screen no longer matches what the server holds, so the
    # confirmation box it is about is already stale, and nothing else on that page is a
    # draft, a staged file, a secret, or a selection.
    "frontend/src/locales/en/ui.json": 13,
    # Not advice: `setLanguage`'s own `location.reload()`. Picking a display language reloads,
    # because module-scope tables across the tree read their labels from the catalog when
    # their chunk is first imported, and switching in place would freeze each in whatever
    # language its chunk loaded in (the reasoning is written out over that function). The
    # draft this walk exists to protect is the only one that can be on screen when it fires,
    # the General panel's own save bar, since Settings shows one panel at a time, and the
    # select is `disabled` while that bar holds anything, so there is nothing to lose by the
    # time the reload can happen.
    "frontend/src/i18n.ts": 1,
}

_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.S)


def _without_comments(text: str) -> str:
    """``text`` with every block comment and every ``//`` run to end-of-line removed.

    Block comments first, because a ``{/* … */}`` in JSX wraps over many lines and none of the
    inner lines start with a marker a per-line skip could see. That is the shape most of this
    tree's explanatory comments have, and several of them discuss reloads at length.
    """
    return _without_line_comments(_BLOCK_COMMENT.sub("", text))


def test_the_reload_advice_population_is_pinned_per_file() -> None:
    """Telling an operator to reload throws away their draft, so each one is deliberate.

    Matches the bare word ``reload``, case-insensitively, in what is left of a shipped ``.tsx``
    or ``.ts`` once comments are gone. Deliberately looser than the sentence it is about: the
    tree spells the advice three ways, "Reload to try again.", "Reload the page to try
    again." and "then reload this page.", and the second of those wraps across two source
    lines in ``NotInScanPanel``, so a per-line match on the full phrase would miss it. A word
    cannot wrap. The cost is that the walk also collects a Refresh button's tooltip, which is
    listed above rather than filtered out, because a matcher that quietly drops what does not
    fit stops being a count of anything.

    This proves the set of files carrying the advice, not which branch inside a file renders
    it, so a file swapping one occurrence for a new one still reads green here. The per-branch
    claims are pinned in the component tests.
    """
    found: dict[str, int] = {}
    for path in _shipped_frontend_source():
        n = len(re.findall(r"(?i)\breload", _without_comments(path.read_text(encoding="utf-8"))))
        if n:
            found[str(path.relative_to(REPO))] = n
    # A converted surface's sentences live in the catalog, advice included, so the catalog is
    # part of the population: moving a sentence into the catalog moves its count here, and a
    # new advice sentence still cannot arrive unpinned through either door.
    in_catalog = len(
        re.findall(r"(?i)\breload", " ".join(value for _, value in _ui_catalog_leaves()))
    )
    if in_catalog:
        found["frontend/src/locales/en/ui.json"] = in_catalog
    assert found == _RELOAD_ADVICE, (
        "the reload-advice population moved.\n"
        f"expected: {_RELOAD_ADVICE}\nfound:    {found}\n"
        "A new one: say what is on screen when it renders, and drop it if anything there is a\n"
        "draft, a staged file, a pasted secret or a selection -- a reload takes all four with no\n"
        "ask, since `frontend/src` has no `beforeunload` handler (grep: zero). Then add it here\n"
        "with that reasoning. One that went away: drop its entry."
    )


# Every "couldn't load" sentence the shipped tree renders, for a surface converted to the
# en-US catalog, keyed by sentence with the file rendering each one. The count above matches
# the word `reload` per file, so it is blind to two panels drifting apart on the sentence they
# print when a read never landed. This is that check, one entry per distinct sentence.
#
# `PolicyEditor`'s "Couldn't load these settings." is a deliberate fifth copy with its own
# key. The distinction is per branch rather than per panel: at `:1618` the whole draft failed
# to read, so the workspace never rendered and there is nothing to lose, while `:2355` sits
# inside a mounted editor whose savebar may be holding unsaved edits, and a reload takes them
# with no ask, since `frontend/src` has no `beforeunload` handler. The two keys differing by
# exactly that clause are both correct, and a sixth site dropping the advice earns its own key
# here with the same reasoning written down.
_NEVER_LOADED_COPY = {
    "Couldn't load Scales.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load new lines, and updates are paused.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load new lines. Reaper is trying again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the Leaving Soon settings.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the library list. Try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the log.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the reasons for this item. Close this panel and click the item to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the rest of the list, so nothing was selected. Your picks are as they"
    " were. Try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the seasons. Collapse and expand to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the shelf status. Reload to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the upkeep jobs. Reload to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load the watch history record.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load these settings.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load these settings. Reload to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load this page. Reload to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load this person's requests. Close this panel and click the card to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load what a reap would remove. Reload to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load your connections.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load your lists, so there is no way to tell here whether they are working.": [
        "frontend/src/locales/en/ui.json",
        "frontend/src/locales/en/ui.json",
    ],
    "Couldn't load your review queue.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Reaper couldn't load the things a rule can look at, so there's nothing to pick from. The"
    " rules you've already added are still here.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Reaper couldn't load past reaps. Reload to try again.": [
        "frontend/src/locales/en/ui.json",
    ],
    "Reaper couldn't load your lists, so there's nothing to pick from.": [
        "frontend/src/locales/en/ui.json",
    ],
}

#: What makes a run of text one of these. Accepts the spellings the tree uses plus the ones it
#: could reach for without anyone noticing: ``couldn't load``, ``could not load``, and the
#: same with a typographic apostrophe (U+2019, which an editor substitutes on its own), in any
#: casing and anywhere in the run.
_NEVER_LOADED = re.compile("(?i)could(?:n['\\u2019]t| not) load")

#: What bounds one. The key is the whole run between two of these, not the sentence starting
#: at the matched words, so a clause added at the front of one copy would move that key:
#: matching forward from ``could`` alone would leave the front open, letting a prefix like
#: "Something went wrong." merge into a pinned sentence unnoticed. These five characters are
#: where JSX text, a string literal, and a template all end.
#: Everything is read off the file flattened to a single line, so a sentence that wraps across
#: source lines is still one run, which several of them do. What this cannot see is a sentence
#: interpolating a value, since the run ends at the brace, and one assembled in a local
#: variable; both land as a shorter key rather than as a silent pass.
_TEXT_RUN = re.compile(r"[<>\"`{}]")


def test_the_never_loaded_sentences_are_pinned_per_sentence() -> None:
    """Some of these are written at more than one site, so they drift apart one copy at a time.

    One fact, "this panel has nothing to show you", is written as several different sentences,
    each by someone reading a different one. The reload-advice count above cannot see it: a
    file keeps its ``reload`` count while the sentence around the word changes.

    Keyed by sentence rather than by file, because a copy moving between files is not what
    this is about. A fifth panel picking up "Couldn't load these settings. Reload to try
    again." has to add itself to that key's list, where the four already on it are in view.

    Over ``.ts`` as well as ``.tsx``, because a sentence exported from a ``.ts`` module and
    rendered from a component would be invisible to a ``.tsx``-only walk.
    """
    found: dict[str, list[str]] = {}
    for path in _shipped_frontend_source():
        flat = " ".join(_without_comments(path.read_text(encoding="utf-8")).split())
        for run in _TEXT_RUN.split(flat):
            if _NEVER_LOADED.search(run):
                found.setdefault(run.strip(), []).append(str(path.relative_to(REPO)))
    # The catalog carries a converted surface's sentences, one value per key, so a sentence
    # two panels share appears once per key that spells it and drift stays visible.
    for _, value in _ui_catalog_leaves():
        for run in _TEXT_RUN.split(" ".join(value.split())):
            if _NEVER_LOADED.search(run):
                found.setdefault(run.strip(), []).append("frontend/src/locales/en/ui.json")
    assert {sentence: sorted(files) for sentence, files in found.items()} == _NEVER_LOADED_COPY, (
        "the never-loaded copy moved.\n"
        f"expected: {_NEVER_LOADED_COPY}\nfound:    {found}\n"
        "A new sentence: check first whether one of the keys above already says it, and reuse\n"
        "that rather than adding a 26th way to say the same thing. A new site on an existing\n"
        "key: add the file to that key's list. Adding or dropping 'Reload to try again.' is a\n"
        "separate decision, and _RELOAD_ADVICE above holds the reasoning behind it."
    )


#: Every `.field-sm` container the shipped tree writes, by file and by tag. `.field-sm` is a
#: `<label>` wherever exactly one control renders inside it, which is what lets the box name
#: its control with no `htmlFor`/`id` pair to keep in step, and a `<div>` wherever no single
#: control does. The four `<div>` sites and why each one is not a label: `ListModal`'s tag
#: editor holds a `TagsEditor` and a `Segmented`; `ServiceModal`'s library and instance
#: pickers each render a `<select>` per row of a `.map()`; `SetupPlexStep`'s manual address
#: holds a host box and a port box.
_FIELD_SM_CONTAINERS = {
    "frontend/src/components/DiscordModal.tsx": {"label": 1},
    "frontend/src/components/JobsPanel.tsx": {"label": 2},
    "frontend/src/components/ListModal.tsx": {"div": 1, "label": 3},
    "frontend/src/components/NotificationsPanel.tsx": {"label": 1},
    "frontend/src/components/RestoreCard.tsx": {"label": 1},
    "frontend/src/components/SecurityPanel.tsx": {"label": 3},
    "frontend/src/components/ServiceModal.tsx": {"div": 2, "label": 6},
    "frontend/src/components/SetupPasswordStep.tsx": {"label": 2},
    "frontend/src/components/SetupPlexStep.tsx": {"div": 1, "label": 2},
}

#: One whole line: a `<label>` or `<div>` open tag whose `className` is the only attribute on
#: it. Accepts the two spellings the tree uses, a string literal and any one-line braced
#: expression, which covers `SecurityPanel`'s `viaRecovery ? "field-sm dim" : "field-sm"` and
#: a template literal alike. Rejects a class list broken over several lines, a second
#: attribute on the open tag, and any other tag. Those three leave the walk while
#: `_FIELD_SM_WORD` still reads their line, so the assertion below names them rather than
#: skipping them.
_FIELD_SM_OPEN = re.compile(r'^\s*<(label|div) className=(?:"[^"\n]*"|\{[^\n]*\})>\s*$')
_FIELD_SM_WORD = re.compile(r"\bfield-sm\b")
_FIELD_LABEL_SPAN = '<span className="field-label">'


def test_every_field_sm_box_names_itself_and_the_population_holds_still() -> None:
    """A `<label>` around two controls names the first one and leaves the second nameless.

    Every box in this population follows that rule, with nothing enforcing it, so a new box
    would copy whichever example its author had open. `.field-sm` is a `<label>` wherever
    exactly one control renders inside it and a `<div>` wherever no single control does.

    This does not check the rule; it is named for what it does check. It pins two things:
    that every box opens with one `span.field-label`, and the population per file and per
    tag. What decides label-versus-div is invisible in source text, so a tag count alone
    would read some of the tree backwards. `ListModal`'s Plex library box holds a `<select>`
    and an `<input>` in the two arms of a ternary, so exactly one renders. `ServiceModal`'s
    two pickers hold one `<select>` inside a `.map()`, so more than one can render. A label
    over two controls therefore reads green here, and the per-file tag counts are what a
    wrong choice has to get past instead: a new `<div className="field-sm">` cannot be added
    without editing the comment above that says why each existing one is a div.

    Over `.ts` as well as `.tsx`, because a box taking its class from a constant in a `.ts`
    module would leave both the matcher and the count blind to it at once.
    """
    walked: dict[str, dict[str, int]] = {}
    unnamed: list[str] = []
    unread: list[str] = []
    for path in _shipped_frontend_source():
        lines = _without_comments(path.read_text(encoding="utf-8")).splitlines()
        for number, line in enumerate(lines):
            if not _FIELD_SM_WORD.search(line):
                continue
            name = str(path.relative_to(REPO))
            match = _FIELD_SM_OPEN.match(line)
            if not match:
                unread.append(f"{name}:{number + 1} -> {line.strip()[:70]}")
                continue
            walked.setdefault(name, {}).setdefault(match.group(1), 0)
            walked[name][match.group(1)] += 1
            below = lines[number + 1].strip() if number + 1 < len(lines) else ""
            if not below.startswith(_FIELD_LABEL_SPAN):
                unnamed.append(f"{name}:{number + 1} -> {below[:60]}")
    assert not unread, (
        "`field-sm` is written where the box matcher cannot read it:\n  "
        + "\n  ".join(unread)
        + "\nEach of these is either a box spelled in a form `_FIELD_SM_OPEN` rejects, which is a\n"
        "class list broken over several lines, a second attribute on the open tag, or a tag other\n"
        "than `<label>`/`<div>`, or a mention of the class that is not a box at all. Widen the\n"
        "matcher for the first. For the second, this walk needs a second population before it can\n"
        "tell one from the other, since one of each cancels out."
    )
    assert not unnamed, (
        "a `.field-sm` box whose first child is not its name:\n  " + "\n  ".join(unnamed) + "\n"
        f"Every one of them opens with {_FIELD_LABEL_SPAN}, which is what a screen reader reads\n"
        "out for the control inside. Put the span first, or say here why this box is different."
    )
    assert walked == _FIELD_SM_CONTAINERS, (
        "the `.field-sm` population moved.\n"
        f"expected: {_FIELD_SM_CONTAINERS}\nfound:    {walked}\n"
        'A new `<label className="field-sm">`: check exactly one control renders inside it,\n'
        "counting a `.map()` as many and a ternary as one, then bump the count here. If more\n"
        "than one renders, or none does, it is a `<div>` and the comment above gains a clause\n"
        "saying which of those it is."
    )


#: The surfaces that hold a connection-test verdict beside the fingerprint it was computed for,
#: so a badge can be withdrawn once it stops describing what is on screen. This is the
#: population the ban below scans, not a second one beside it: every shipped file spelling an
#: ``of:`` key outside a comment. Pinned by name, because a new surface is often written by
#: copying whichever of these its author happened to open, which can copy the wrong pattern
#: along with the right one.
_VOUCHED_TEST_SURFACES = {
    "frontend/src/components/ServiceModal.tsx",
    "frontend/src/components/ServicesPanel.tsx",
}

_OF_KEY = re.compile(r"\bof:")

#: What an ``of:`` key may be handed: a name, or a path of them. ``issued.of`` is the fingerprint
#: captured when the request was issued; ``string`` is the type annotation on the state that holds
#: it. Everything else is an expression, and an expression under ``of:`` is evaluated where it is
#: written, which is the question this asks.
_CAPTURED_NAME = re.compile(r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*$")


def _without_comments_keeping_lines(text: str) -> str:
    """``_without_comments``, with every removed line still there as an empty one.

    The offender list reports line numbers, so the collapsing form cannot be used. A block
    comment becomes its own newlines.
    """
    blanked = _BLOCK_COMMENT.sub(lambda m: "\n" * m.group(0).count("\n"), text)
    return _without_line_comments(blanked)


def _value_after_of(line: str) -> str | None:
    """The expression ``line`` hands to an ``of:`` key, or ``None`` where it has no such key.

    Bounded crudely, at the first ``,``, ``;`` or closing bracket. That cuts a value carrying
    one of those inside a string (``of: `${kind}, ${baseUrl()}` ``) short, and the check below
    is written so a short read is a failure rather than a pass, since half a template literal
    is not a name either. A bracket-depth walk would count brackets, not quotes, and so
    misread the same line the other way.
    """
    key = _OF_KEY.search(line)
    if key is None:
        return None
    for i in range(key.end(), len(line)):
        if line[i] in ",;)]}":
            return line[key.end() : i]
    return line[key.end() :]


def _settle_time_fingerprints(text: str) -> list[int]:
    """Line numbers where an ``of:`` key is handed anything but a name, outside ``onMutate``.

    Written as an allowlist rather than as a hunt for a call, because the defect is not "a call
    ran here" but "this value was computed here", and a template literal spelling out the same
    fingerprint is the same defect with no call in it. So the two shapes a stored fingerprint
    may take are named and everything else fails, which is the direction a gate on this tree
    resolves.
    """
    found = []
    for n, line in enumerate(_without_comments_keeping_lines(text).splitlines(), 1):
        if "onMutate" in line:
            continue
        value = _value_after_of(line)
        if value is not None and not _CAPTURED_NAME.match(value.strip()):
            found.append(n)
    return found


def test_a_held_test_result_is_stamped_when_its_request_is_issued() -> None:
    """A "Passed" badge must describe the address that was tested, not the one now on screen.

    Two surfaces store ``{ result, of }`` and show the badge only while ``of`` still matches
    what the form holds. That comparison is the whole honesty of the badge, and it can be
    satisfied by computing the fingerprint at either end, issuance or success. Computing it at
    success time is wrong: the box stays live while the request is out, so pasting a second
    address while the first is still in flight leaves the two matching by construction, and
    the badge reads "Passed" beside a channel nobody tried. ``ServiceModal`` captures it in
    ``onMutate`` instead.

    What this reads: the value an ``of:`` key is handed, on a line that does not also spell
    ``onMutate``, in a shipped ``.ts``/``.tsx`` with block comments blanked and ``//`` runs
    cut. It passes a name or a path of names, ``issued.of`` and ``string``; everything else
    fails, template literals and concatenations included.
    ``test_the_fingerprint_matcher_reads_every_spelling_the_tree_puts_after_of`` runs both lists.

    One thing it cannot see, and the population pin is what covers it: a fingerprint computed
    into a local at success time and handed over by that local's name. The pin is over the
    same ``of:`` keys this scans rather than over the helper's name, so a fifth surface arrives
    here to be read whatever it calls its fingerprint.

    One more blind spot, named rather than implied: ``_BLOCK_COMMENT`` reads a ``/*`` inside a
    string literal as an opener, so the span to the next ``*/`` is blanked. The tree holds one
    such string, in ``docs/toMdx.ts``'s ``GENERATED_MARKER``, which covers no ``of:`` key.
    """
    holders = {
        str(path.relative_to(REPO))
        for path in _shipped_frontend_source()
        if any(
            _OF_KEY.search(line)
            for line in _without_comments_keeping_lines(
                path.read_text(encoding="utf-8")
            ).splitlines()
        )
    }
    assert holders == _VOUCHED_TEST_SURFACES, (
        "the surfaces pairing a test result with its fingerprint moved.\n"
        f"expected: {sorted(_VOUCHED_TEST_SURFACES)}\nfound:    {sorted(holders)}\n"
        "A new one: capture the fingerprint in the mutation's `onMutate` and read it back off\n"
        "the context in `onSuccess`, the way `ServiceModal` does, then add the file here. One\n"
        "that went away: drop it."
    )

    offenders = [
        f"{path.relative_to(REPO)}:{n}"
        for path in _shipped_frontend_source()
        for n in _settle_time_fingerprints(path.read_text(encoding="utf-8"))
    ]
    assert not offenders, (
        "these compute a test result's fingerprint where the result is STORED, which is after\n"
        "the request came back. The operator can keep typing while it is out, so the answer gets\n"
        "filed against an address it was never asked about and the badge vouches for a host\n"
        "nobody tried (rule 85). Capture it at issuance instead:\n"
        "  onMutate: () => ({ of: testedWith() }),\n"
        "  onSuccess: (r, _v, issued) => setTest({ result: r, of: issued.of }),\n"
        + "\n".join(offenders)
    )


def test_the_fingerprint_matcher_reads_every_spelling_the_tree_puts_after_of() -> None:
    """Proves the matcher above reads every spelling the tree puts after ``of:``, both ways.

    Every case here is a way the check could read green over a real problem, or red over an
    innocent line: a call assembling the fingerprint from parts, an inlined template literal
    with no call in it at all, and a comma inside a template literal that could end the value
    early. The JSX case is the fail-closed one, a block comment's continuation line, which a
    per-line prefix skip could not see.
    """
    caught = [
        "      setTest({ result: r, of: testedWith() });",
        '      setTest({ result: r, of: [kind, baseUrl()].join(" ") });',
        "  setProbe({ of: fingerprint(), result: r });",
        "      setTest({ result: r, of: `${instance.base_url} ${instance.has_key}` });",
        '      setTest({ result: r, of: "a, " + testedWith() });',
        '      setTest({ result: r, of: host + ":" + port });',
    ]
    passed = [
        "      setTest({ result: r, of: issued.of });",
        "    onMutate: () => ({ of: testedWith() }),",
        "    of: string;",
        "  const [test, setTest] = useState<{ result: InstanceTest; of: string } | null>(null);",
        # The value is a name; the call belongs to the member after it.
        "      setTest({ of: issued.of, result: normalize(r) });",
        # Prose, in the three shapes the tree writes it. Both blocks are whole, because a
        # continuation line is only ever reached with its opener: `ListsPanel` writes the
        # JSDoc one, "covers only part of:".
        "      // of: testedWith() is what this used to be",
        "/** A list a rule covers\n *  only part of: what it keeps (roughly).\n */",
        "{/* Two lines, and this is the second:\n    of: the operator presses Test again. */}",
    ]
    for line in caught:
        assert _settle_time_fingerprints(line) == [1], f"should be caught: {line}"
    for line in passed:
        assert _settle_time_fingerprints(line) == [], f"should NOT be caught: {line}"


# Every ``<select>`` the app ships, counted by the scan below rather than believed. Pinned as
# a count because an unnamed one added later could otherwise hide behind the ones that already
# have names.
_EXPECTED_SELECTS = 23


#: A ``//`` that starts a comment, which is any ``//`` not preceded by a colon. Splitting on the
#: bare pair truncated a line at the first URL in it, taking the rest of that line out of every
#: walk below: `ServiceModal` writes an example address in running help text, and a sentence after
#: one would have been unscannable.
_LINE_COMMENT = re.compile(r"(?<!:)//.*")


def _without_line_comments(chunk: str) -> str:
    """``chunk`` with every ``//`` run to end-of-line removed, leaving a URL's ``//`` alone."""
    return "\n".join(_LINE_COMMENT.sub("", line) for line in chunk.splitlines())


def _select_is_named(tag: str, text: str) -> bool:
    """Whether ``tag`` carries a name a screen reader can say, resolved against its own file.

    Accepted spellings:
      - ``aria-label="…"`` and ``aria-label={…}``
      - ``aria-labelledby=…``
      - ``id=X`` where the same file holds a ``htmlFor=X``, matched on the raw attribute value
        so ``id="tz"``/``htmlFor="tz"`` and ``id={rowId}``/``htmlFor={rowId}`` both resolve.

    Rejected:
      - ``id=X`` with no ``htmlFor`` anywhere, since an id names nothing on its own
      - ``id=X`` where the file's only ``htmlFor`` points at a different id
      - a comment inside the tag that merely mentions ``aria-label=`` or ``id=``
    """
    if re.search(r"\baria-label(?:ledby)?=", tag):
        return True
    ident = re.search(r'\bid=("[^"]*"|\{[^}]*\})', tag)
    if not ident:
        return False
    return re.search(rf"\bhtmlFor={re.escape(ident.group(1))}", text) is not None


def _shipped_selects() -> list[tuple[Path, int, str]]:
    """Every ``<select>`` opening tag in shipped .tsx, as (path, line, tag text).

    Brace-aware, and that is the whole implementation. Every other check in this file is a
    per-line regex, and here that shape would be wrong: JSX wraps, and a picker with a handler
    and three attributes always wraps across several lines. A per-line matcher would report
    many false offenders and miss real ones.

    So the walk goes from ``<select`` to the first ``>`` at brace depth 0, past every
    ``onChange={(e) => ...}`` whose own ``>`` and ``}`` sit inside the attribute, and hands
    back the whole tag to be inspected as one string. This reads the whole attribute instead
    of anchoring on a delimiter that only one spelling happens to put there.

    A ``//`` comment inside the tag is dropped before anything reads it, and that is not
    hypothetical tidying: some selects in this tree carry a multi-line comment between their
    attributes. Left in, the comment text is part of the string the name search runs against,
    so a comment merely mentioning ``aria-label=`` would name the control, and a ``>`` inside
    the comment would end the walk early, handing back half a tag.
    """
    found: list[tuple[Path, int, str]] = []
    for path in _shipped_tsx():
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"<select\b", text):
            i, depth = match.end(), 0
            while i < len(text):
                # Skip a line comment whole: its `{`, `}` and `>` are prose, not syntax.
                if text.startswith("//", i):
                    nl = text.find("\n", i)
                    i = len(text) if nl == -1 else nl
                    continue
                char = text[i]
                if char == "{":
                    depth += 1
                elif char == "}":
                    depth -= 1
                elif char == ">" and depth == 0:
                    break
                i += 1
            tag = " ".join(_without_line_comments(text[match.start() : i + 1]).split())
            # The bare word ``<select>`` inside a comment is prose about a select, not one: the
            # tree talks about the element in running comments, and a scan that counts them
            # would report permanent offenders nobody can fix. A real one always carries at
            # least a `value` or a `defaultValue`, so an attribute-free tag is never markup here.
            if tag == "<select>":
                continue
            found.append((path, text[: match.start()].count("\n") + 1, tag))
    return found


def test_every_select_says_what_it_is_for() -> None:
    """A ``<select>`` with no name is a control a screen reader can only call "combo box".

    The component tests reach controls by the name an operator can hear, which is the right
    shape and is blind in one specific way: a control on a branch no fixture mounts is missing
    from the walk and from the count alike, and the two absences hide each other. A static
    scan closes that for ``<select>`` specifically, where the defect is absence of a name and
    a scanner can see absence.

    Why ``<select>`` and not every control: a static ``<input>`` scan would flag most inputs
    that are already correctly wrapped in a ``<label>``, so that gate would be mostly noise.
    ``<button>`` is worse still, because its defect class is an ambiguous but present name,
    which no scanner can see. ``<select>`` is the one control where a static scan finds real
    defects without also flagging correct code.
    """
    selects = _shipped_selects()
    assert len(selects) == _EXPECTED_SELECTS, (
        f"expected {_EXPECTED_SELECTS} shipped <select> elements, found {len(selects)}:\n"
        + "\n".join(f"  {p.relative_to(REPO)}:{n}" for p, n, _ in selects)
        + "\n\nIf you ADDED or REMOVED one, bump _EXPECTED_SELECTS. If you did not, one dropped\n"
        "out of the walk -- and the assertion below passes happily on a select it cannot see."
    )
    unnamed = [
        f"{path.relative_to(REPO)}:{lineno} -> {tag}"
        for path, lineno, tag in selects
        if not _select_is_named(tag, path.read_text(encoding="utf-8"))
    ]
    assert not unnamed, (
        "every <select> needs a name a screen reader can say -- aria-label, aria-labelledby, or\n"
        "an id a <label htmlFor> points at. Without one it is announced as an unlabeled combo\n"
        "box, and the operator has to guess which row it belongs to:\n" + "\n".join(unnamed)
    )


def test_the_select_name_matcher_rejects_what_it_claims_to_reject() -> None:
    """The gate above is a source-text scan, so it is worth exactly what its matcher can parse.

    A matcher ships with the spellings it accepts and the ones it rejects, run. Both
    rejections below are real risks: an ``id`` with no matching ``<label htmlFor>`` names
    nothing, and a comment that merely mentions ``aria-label=`` or ``id=`` must not be read
    as naming the control.
    """
    labelled = '<label htmlFor="tz">Zone</label>'
    accepted = [
        ('<select aria-label="Time zone" value={tz}>', ""),
        ("<select aria-label={label} value={tz}>", ""),
        ('<select aria-labelledby="tz-head" value={tz}>', ""),
        ('<select id="tz" value={tz}>', labelled),
        ("<select id={rowId} value={tz}>", "<label htmlFor={rowId}>Zone</label>"),
    ]
    rejected = [
        ("<select value={tz}>", labelled),
        # An id names nothing on its own, and nothing in this tree points a label at one.
        ('<select id="tz" value={tz}>', ""),
        # A label, but pointed somewhere else.
        ('<select id="tz" value={tz}>', '<label htmlFor="other">Zone</label>'),
    ]
    for tag, text in accepted:
        assert _select_is_named(tag, text), f"should count as named: {tag}"
    for tag, text in rejected:
        assert not _select_is_named(tag, text), f"should NOT count as named: {tag}"

    # And the comment stripping, which happens before the matcher ever sees the tag: prose
    # about a name is not a name, so a comment mentioning either spelling must not survive
    # into the string that gets searched.
    for comment in ("// no aria-label= needed here", "// matches the id= of the row above"):
        stripped = " ".join(
            _without_line_comments(f"<select\n  {comment}\n  value={{tz}}>").split()
        )
        assert not _select_is_named(stripped, ""), f"comment named the control: {comment}"


# Test files that mount a tree and deliberately do not audit it, because what they render is
# not an operator surface of its own. The first five are shared primitives, audited wherever
# they are actually mounted: auditing them alone would pin the same tree twice, and for a
# primitive that needs a labelled parent, would report a defect the running app does not
# have. The rest drive behavior (an announcement, a history entry, a focus move, a failed
# read) against whatever markup is cheapest, so their trees are fixtures rather than screens.
_A11Y_RENDERS_NO_SURFACE_OF_ITS_OWN = {
    "components/ModalShell.test.tsx": "the shell every modal is audited through",
    "components/Notice.test.tsx": "a primitive, audited in each panel that raises one",
    "components/Poster.test.tsx": "a primitive, audited inside the queue rows",
    "components/QuantityInput.test.tsx": "a primitive, audited inside the policy editor",
    "components/StatusChip.test.tsx": "a primitive, audited inside the rows that carry it",
    "announce.test.tsx": "live-region plumbing; the markup is a fixture",
    "backnav.test.tsx": "history entries, not a screen",
    "components/SettingsStaleRead.test.tsx": "a failed read's branch, audited in the panels",
    "components/StaleReadNotice.test.tsx": "one notice, audited in the panels that raise it",
    "components/StaleReadSweep.test.tsx": "a failed read's branch, audited in the panels",
    "components/TestBadgeFreshness.test.tsx": "one badge's freshness, audited in the panels",
    "components/PlexPin.test.tsx": "the poll's state machine; it mounts the announcer, no screen",
    "focus.test.tsx": "focus moves, not a screen",
    "AppStalePanel.test.tsx": "when a panel closes, audited in the panels and the queue",
    "useSeedLanguage.test.tsx": "one hook's write, through renderHook; it renders no markup",
    "AppFocus.test.tsx": "which view holds a jump's aim; both routes it drives to are stubs",
    "AppUrl.test.tsx": (
        "which section a URL lands on; its Settings rail is audited in SettingsNav.test.tsx"
    ),
    "components/PolicyEditor.warnings.test.tsx": (
        "the same policy page PolicyEditor.test.tsx mounts and audits; this file walks its warnings"
    ),
}

# The population the walk itself collects: every `*.test.tsx` under frontend/src that mounts
# something. Pinned separately from the audited count because they are different sets, and a
# file that drops out of the walk is otherwise missing from both halves while the two numbers
# still agree with each other. Re-derive by running the test, never by arithmetic on the maps
# above.
_EXPECTED_RENDERING_TEST_FILES = 66


def test_every_rendered_surface_is_audited_or_says_why_not() -> None:
    """A new panel must not ship unaudited just because nobody remembered.

    ``src/test/a11y.ts`` is the only layer that reads the tree the browser built, so a name
    assembled from props or a role that prunes its own children is visible to it and to
    nothing else. Whether a surface carries this audit was previously just a convention: a
    component could ship with a test that mounts it, render a control with no accessible
    name, and leave every gate green.

    So membership is total. Every rendering test file is audited, or named in one of the two
    maps above, and a new one that is neither fails here with its own path in the message. The
    count of the walk is pinned beside it, because a flag-shaped assertion alone cannot tell a
    member that complies from one that dropped out of the walk.
    """
    rendering: dict[str, int] = {}
    for path in sorted(FRONTEND_SRC.rglob("*.test.tsx")):
        body = path.read_text(encoding="utf-8")
        # Every spelling of "mounts a tree" the suite uses, not just the bare one:
        # testing-library's `render(` and `renderHook(`, the shared `renderWithProviders(` and
        # `renderHookWithProviders(`, and the file-local `renderPanel(`/`renderQueue(` helpers
        # that wrap them. `\b` keeps `rerender(` out, which mounts nothing new. The count below
        # is what catches a file silently leaving this walk if the spelling changes again.
        if not re.search(r"\brender[A-Za-z]*\(", body):
            continue
        rel = path.relative_to(FRONTEND_SRC).as_posix()
        rendering[rel] = len(re.findall(r"\bexpectNoA11yViolations\(", body))

    assert len(rendering) == _EXPECTED_RENDERING_TEST_FILES, (
        f"expected {_EXPECTED_RENDERING_TEST_FILES} frontend test files that mount a tree, "
        f"found {len(rendering)}.\nIf you ADDED or REMOVED one, bump "
        "_EXPECTED_RENDERING_TEST_FILES. If you did not, a file dropped out of the walk and is "
        "now missing from this gate AND from its own coverage."
    )

    named = _A11Y_RENDERS_NO_SURFACE_OF_ITS_OWN.keys()
    unaccounted = sorted(f for f, audits in rendering.items() if not audits and f not in named)
    assert not unaccounted, (
        "these test files mount a tree, never audit it, and say nothing about why:\n"
        + "\n".join(f"  {f}" for f in unaccounted)
        + "\n\nAdd `await expectNoA11yViolations(container)` after the file's own arrival await "
        "(a whole page takes `{ pageLevel: true }` so the region rule runs), or, if it renders "
        "no operator surface of its own, add it to _A11Y_RENDERS_NO_SURFACE_OF_ITS_OWN with the "
        "reason."
    )

    # The other direction: a map entry that has since gained an audit, or that names a file the
    # walk no longer finds. Either way the map is now describing a tree that does not exist, and
    # an exemption nobody can see the subject of is how a stale suppression outlives its reason.
    settled = sorted(f for f in named if rendering.get(f))
    assert not settled, (
        "these files are exempted from the axe audit but now call it:\n"
        + "\n".join(f"  {f}" for f in settled)
        + "\n\nDrop them from _A11Y_RENDERS_NO_SURFACE_OF_ITS_OWN."
    )
    missing = sorted(f for f in named if f not in rendering)
    assert not missing, (
        "these files are named in an axe-audit map but no longer mount a tree:\n"
        + "\n".join(f"  {f}" for f in missing)
    )


def test_the_plex_sign_in_window_has_a_page_that_closes_it() -> None:
    """The forward path, the page it names, and the two callers that ask for it agree.

    Reaper closes the Plex sign-in window by having plex.tv forward it to a page whose only
    job is ``window.close()``. Nothing fails loudly when that breaks: the sign-in still works
    and the window simply stays open with nothing telling the operator to close it by hand.
    So the three halves are pinned to each other here rather than left to a rename.
    """
    forward_path = re.search(
        r'^PLEX_FORWARD_PATH = "([^"]+)"$', (SRC / "api" / "schemas.py").read_text(), re.M
    )
    assert forward_path, "PLEX_FORWARD_PATH is gone from api/schemas.py"
    page = REPO / "frontend" / "public" / forward_path.group(1).lstrip("/")

    assert page.is_file(), (
        f"PLEX_FORWARD_PATH names {forward_path.group(1)}, but frontend/public/{page.name} "
        "does not exist. plex.tv would forward the sign-in window to a 404."
    )
    assert "window.close()" in page.read_text(), (
        f"{page.name} is what closes the Plex sign-in window, and it no longer calls "
        "window.close(). The window is opened with noopener, so nothing else can."
    )

    # The browser names its own origin (the server's Host is rewritten by every proxy in
    # front of it), so a caller that stops sending one silently stops closing its window.
    callers = (FRONTEND_SRC / "api.ts").read_text()
    for route in ("/api/auth/plex/start", "/api/settings/plex/link/start"):
        # The body is whatever follows the path on that line. Matching a balanced argument
        # list would reject `plexForward()` on its own parenthesis.
        call = re.search(rf'"{re.escape(route)}",([^\n]+)', callers)
        assert call, f"{route} is no longer posted from api.ts under a matchable spelling"
        assert "plexForward()" in call.group(1), (
            f"{route} stopped sending the browser's origin, so the window it opens will "
            "never close. Both Plex start routes send plexForward()."
        )


# --- the reap-readiness tie -------------------------------------------------------------
#
# `reap_ready` is one fact declared in Python and re-derived in TypeScript, because "not
# ready" is not a sentence: the Reap page and the wizard's last step each need to say what to
# go and do. A test that hand-transcribes the Python expression into its own assertion can
# only prove the module agrees with that transcription, not with the real server code. So
# this test reads the real expression out of `setup.py` by parsing it, and compares that
# against what the frontend actually reads, rather than trusting a comment to keep the two in
# sync.


def _reap_ready_fields() -> set[str]:
    """The `SetupStatus` fields the server's own `reap_ready` is built from.

    Parsed, never transcribed. The expression is read off the `SetupStatus(...)` call, each name
    that is itself a pure and/or of other names is expanded to its leaves (so `scan_ready`
    becomes the instance checks the frontend words separately), and each leaf is mapped back to
    the payload field it is assigned to in the same call.
    """
    import ast

    tree = ast.parse((SRC / "api" / "setup.py").read_text(encoding="utf-8"))
    fn = next(
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.AsyncFunctionDef | ast.FunctionDef) and n.name == "setup_status"
    )
    call = next(
        n
        for n in ast.walk(fn)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "SetupStatus"
    )

    # local name -> the expression it was assigned, for the pure-boolean ones we can expand
    assigns: dict[str, ast.expr] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                assigns[target.id] = node.value

    def pure_bool(expr: ast.expr) -> bool:
        if isinstance(expr, ast.Name):
            return True
        if isinstance(expr, ast.BoolOp):
            return all(pure_bool(v) for v in expr.values)
        return False

    def leaves(name: str, seen: frozenset[str]) -> set[str]:
        expr = assigns.get(name)
        if name in seen or expr is None or not pure_bool(expr):
            return {name}
        out: set[str] = set()
        for sub in {n.id for n in ast.walk(expr) if isinstance(n, ast.Name)}:
            out |= leaves(sub, seen | {name})
        return out

    reap_ready = next(k.value for k in call.keywords if k.arg == "reap_ready")
    names: set[str] = set()
    for n in {x.id for x in ast.walk(reap_ready) if isinstance(x, ast.Name)}:
        names |= leaves(n, frozenset())

    # local name -> payload field, off the same constructor call (`has_password=password_set`)
    to_field = {k.value.id: k.arg for k in call.keywords if isinstance(k.value, ast.Name) and k.arg}
    return {to_field.get(n, n) for n in names}


def test_the_frontend_reap_blockers_read_the_fields_the_server_builds_reap_ready_from() -> None:
    """A conjunct added on one side and not the other must fail here.

    The failure it exists for is silent and points the reassuring way: the server gains a
    requirement, the browser does not hear about it, and an install is told "You're all set"
    over a run that will be refused at the button.
    """
    server = _reap_ready_fields()

    body = (FRONTEND_SRC / "reapReadiness.ts").read_text(encoding="utf-8")
    # Comments name fields while explaining them, and a prose mention is not a read.
    code = re.sub(r"/\*.*?\*/", "", body, flags=re.DOTALL)
    code = re.sub(r"//[^\n]*", "", code)
    frontend = set(re.findall(r"\bsetup\.(\w+)", code))

    assert frontend == server, (
        "frontend/src/reapReadiness.ts and src/reaper/api/setup.py disagree about what a real "
        f"reap needs.\n  setup.py builds reap_ready from: {sorted(server)}\n  reapReadiness.ts "
        f"reads: {sorted(frontend)}\nEvery conjunct of reap_ready needs a sentence in "
        "reapReadiness.ts saying what to go and do about it, or the Reap page and the wizard's "
        "last step promise a run the server refuses."
    )


# ---------------------------------------------------------------------------
# The manual site's palette
# ---------------------------------------------------------------------------

#: The site copies Reaper's tokens rather than importing them, because the app and the site are
#: separate builds and sharing a stylesheet across that boundary would tie two node projects
#: together for a handful of hex values. The copy is checked here instead of trusted.
_APP_TOKEN_CSS = REPO / "frontend" / "src" / "styles" / "00-tokens.css"
_SITE_TOKEN_CSS = REPO / "website" / "src" / "css" / "custom.css"

#: Reconciled by hand against `website/src/css/custom.css`: every `--rp-*` token it declares
#: in both themes. Pinned because the comparison below is driven by what the site declares,
#: and a token deleted from the site would drop out of the comparison rather than fail it.
_EXPECTED_SHARED_TOKENS = 19


def _css_block(text: str, opener: str) -> str:
    """The brace-balanced body of the first block introduced by ``opener``."""
    start = text.index(opener) + len(opener)
    depth = 1
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start:i]
    raise AssertionError(f"unbalanced braces after {opener!r}")


#: `--accent-text` is deliberately not the same declaration in the two files, so comparing it
#: would fail forever on a difference that is correct. The app writes a measured ink at
#: runtime (`accent.ts` searches for a value clearing WCAG AA against each theme's ground,
#: because the accent is operator-configurable and a fixed darken does not clear a pale
#: yellow), and the token there is `var(--accent-text-light, <fallback>)` so the measurement
#: can win. The site has no runtime measurement and no custom accent, so it carries the
#: fallback alone. The fallbacks themselves are compared: they are the substring this
#: exclusion does not reach.
_PALETTE_EXCLUDED = {"--rp-accent-text"}


def _declarations(block: str) -> dict[str, str]:
    """``--name: value`` pairs, whitespace collapsed so formatting cannot fail the compare.

    Comments are stripped first. Both files explain their tokens inline, and a `/* … */`
    sitting between two declarations would otherwise land inside the preceding value, turning
    `--radius-sm` into seven pixels followed by a paragraph about progress fills.
    """
    block = re.sub(r"/\*.*?\*/", "", block, flags=re.DOTALL)
    return {
        m.group(1): " ".join(m.group(2).split())
        for m in re.finditer(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", block)
    }


def test_the_site_palette_matches_the_app_palette() -> None:
    """Every color the manual site copies from the app still says what the app says.

    The failure this exists for is quiet and cosmetic-looking: someone retunes an accent in
    the app for contrast, the site keeps the old value, and the two surfaces of one product
    drift apart a shade at a time. The accent tokens matter most, because the app's are the
    output of a WCAG AA contrast search, and a stale copy here fails that bar while looking
    fine.
    """
    app = _APP_TOKEN_CSS.read_text(encoding="utf-8")
    site = _SITE_TOKEN_CSS.read_text(encoding="utf-8")

    themes = {
        "light": (
            _declarations(_css_block(app, ":root {")),
            _declarations(_css_block(site, ":root {")),
        ),
        "dark": (
            _declarations(_css_block(app, "@media (prefers-color-scheme: dark) {")),
            _declarations(_css_block(site, '[data-theme="dark"] {')),
        ),
    }

    compared: set[str] = set()
    wrong: list[str] = []
    for theme, (app_decls, site_decls) in themes.items():
        for name, site_value in site_decls.items():
            if not name.startswith("--rp-") or name in _PALETTE_EXCLUDED:
                continue
            app_name = "--" + name.removeprefix("--rp-")
            if app_name not in app_decls:
                continue
            # The site's values reference `--rp-*`; the app's reference the same names without
            # the prefix. Normalizing lets a `color-mix(...)` be compared as text like any
            # other value, rather than being skipped as too hard.
            normalized = site_value.replace("var(--rp-", "var(--")
            compared.add(name)
            if normalized != app_decls[app_name]:
                wrong.append(
                    f"  {theme}: {name} is {normalized!r} here, "
                    f"but {app_name} is {app_decls[app_name]!r} in the app"
                )

    assert not wrong, (
        "website/src/css/custom.css has drifted from frontend/src/styles/00-tokens.css:\n"
        + "\n".join(wrong)
        + "\nThe app's tokens are the source. Copy the new value across, and re-read the "
        "contrast note beside it before assuming the change is cosmetic."
    )
    assert len(compared) == _EXPECTED_SHARED_TOKENS, (
        f"the palette walk compared {len(compared)} tokens, expected "
        f"{_EXPECTED_SHARED_TOKENS}. If you added or removed a --rp-* token in both themes of "
        "website/src/css/custom.css, move this number with it; if you did not, a token dropped "
        f"out of the comparison and is no longer checked. Compared: {sorted(compared)}"
    )


# --------------------------------------------------------------------------------------------
# The reaper-artifact skill hands an agent Reaper's live look for a mockup: which files carry the
# tokens and the component styles, and which variables to build on. A moved file or a renamed
# token turns that guidance into a wrong mockup silently, so both are pinned here rather than
# trusted. See .claude/skills/reaper-artifact/SKILL.md.
# --------------------------------------------------------------------------------------------
_ARTIFACT_SKILL = REPO / ".claude" / "skills" / "reaper-artifact" / "SKILL.md"

#: Files the skill sends an agent to read for the app's current look. Each must exist and
#: still be named in the skill: a token file that moves without updating the skill is exactly
#: the failure this catches.
_ARTIFACT_SKILL_SOURCES = (
    "frontend/src/index.css",
    "frontend/src/styles/00-tokens.css",
)

#: Concrete `--tokens` the skill names in "The variables you will reach for", reconciled by
#: hand against that section. Family forms (`--text-*`, `--space-*`) are excluded on purpose:
#: the matcher takes only a backtick span whose whole content is `--<name>`, so a `*` form
#: never matches, and a family cannot be checked against one declaration anyway. Pinned so a
#: token dropped from the skill leaves the scan rather than failing it.
_ARTIFACT_SKILL_TOKENS = 16


def test_the_artifact_skill_points_at_files_that_exist() -> None:
    """The reaper-artifact skill's file pointers still resolve, so its mockup guidance is live.

    The skill tells an agent to read the app's own stylesheet and token file to build an
    artifact in Reaper's look. When one of those files moves and the skill is not repointed,
    the guidance reads fine and sends the agent nowhere.
    """
    skill = _ARTIFACT_SKILL.read_text(encoding="utf-8")
    for rel in _ARTIFACT_SKILL_SOURCES:
        assert (REPO / rel).exists(), (
            f"reaper-artifact sends an agent to {rel}, which is gone. Repoint the skill at the "
            "file's new home, or every mockup built from it inherits a dead reference."
        )
        assert rel in skill, (
            f"{rel} is guarded here but no longer named in the skill. Fix whichever is wrong so "
            "the guard and the skill agree on the file (rule 144)."
        )


def test_the_artifact_skill_names_live_tokens() -> None:
    """Every design token the reaper-artifact skill names still exists in 00-tokens.css.

    The skill lists the variables an agent reaches for: the verdict colors, the accent, the
    neutrals. Rename or drop one in the token file without fixing the skill, and a mockup
    built on the old name renders wrong with no error, because the browser resolves an
    undefined custom property to nothing. The count is pinned because a name silently dropped
    from the skill would leave the scan and stop being checked, and a "names a live token"
    assertion alone cannot tell that from compliance.
    """
    skill = _ARTIFACT_SKILL.read_text(encoding="utf-8")
    root = _declarations(_css_block(_APP_TOKEN_CSS.read_text(encoding="utf-8"), ":root {"))

    # The population: every backtick span whose entire content is `--<name>`. A family spelled
    # `--text-*` carries a `*` and never matches, which is deliberate: it names a scale, not
    # one declaration.
    named = set(re.findall(r"`(--[a-z0-9-]+)`", skill))

    missing = sorted(t for t in named if t not in root)
    assert not missing, (
        "reaper-artifact names tokens that are gone from 00-tokens.css: "
        f"{missing}. A rename here breaks every mockup built from the skill; point the skill at "
        "the new token names, then re-read the contrast note beside them in the token file."
    )
    assert len(named) == _ARTIFACT_SKILL_TOKENS, (
        f"the skill names {len(named)} concrete tokens, expected {_ARTIFACT_SKILL_TOKENS}. If you "
        "added or removed one in the variables list, move this number with it; if you did not, a "
        f"token dropped out of the scan and is no longer checked (rule 145). Named: {sorted(named)}"
    )


def test_the_manual_states_the_ramp_the_shipped_policy_actually_uses() -> None:
    """The manual's signals table is the fourth copy of "what earns these points".

    The signal card's two bound boxes, the strip under them, and the why-panel row all derive
    the ramp from the policy the operator is holding. This table is written by hand, and the
    other three copies being derived makes the fourth more dangerous, not less, because the
    derived ones are demonstrably right and vouch for a consistency nobody checked. It fails
    in the reassuring direction too, since a reader told a signal is worth 10 points and not
    told it adds none of them above IMDb 6.0 concludes the wrong thing about their own library.

    So the figures are held against the shipped policies here rather than by a comment asking
    the next author to remember.
    """
    from reaper.clock import humanize_days
    from reaper.engine.policy import DEFAULT_MOVIE_POLICY, DEFAULT_TV_POLICY
    from reaper.engine.signals import SignalId

    page = (FRONTEND_SRC / "docs" / "content" / "understandingPolicy.ts").read_text()
    shipped = {
        s.signal: s for policy in (DEFAULT_MOVIE_POLICY, DEFAULT_TV_POLICY) for s in policy.signals
    }

    # Each phrase is BUILT from the shipped bound, so moving a default in `engine/policy.py`
    # fails here with the sentence the manual now has to carry.
    unwatched = shipped[SignalId.UNWATCHED]
    low_rating = shipped[SignalId.LOW_RATING]
    expected = {
        "unwatched": (
            f"Nothing until {humanize_days(unwatched.floor)}, "
            f"all of it at {humanize_days(unwatched.saturate_at)}"
        ),
        "few_watchers": (
            f"Nothing at {shipped[SignalId.FEW_WATCHERS].saturate_at} viewers or more, "
            "all of it at 0"
        ),
        "season_rank": (f"all of it at the {shipped[SignalId.SEASON_RANK].saturate_at}th-newest"),
        # Stored in tenths, said the way a person reads a rating.
        "low_rating": (
            f"Nothing at IMDb {low_rating.saturate_at / 10:.1f} or above, "
            f"all of it at IMDb {low_rating.floor / 10:.1f}"
        ),
    }

    missing = [
        f"  {name}: expected {phrase!r}" for name, phrase in expected.items() if phrase not in page
    ]
    assert not missing, (
        "frontend/src/docs/content/understandingPolicy.ts no longer states the ramp the "
        "shipped policy uses:\n"
        + "\n".join(missing)
        + "\nThe signal card, the strip and the why-panel row all derive this from the "
        "policy; this table is hand-written, so it is the copy that drifts (rule 144). "
        "Update the 'What it adds' column, and re-read frontend/src/components/signalRamp.ts "
        "so the manual and the app word the same bound the same way."
    )


_JOBS_PANEL_TSX = FRONTEND_SRC / "components" / "JobsPanel.tsx"
#: ``jobMeta`` read as the whole function up to the ``}`` that closes it, then picked apart
#: inside, rather than anchored on a delimiter one spelling happens to put there. Each job id
#: is a ``case`` whose arm reads its ``jobs.meta.*`` keys, and a case may name the id as a
#: literal or through a module constant, both are ordinary here.
_JOB_META_BLOCK = re.compile(r"function jobMeta\(id: string\): JobMeta \{(.*?)\n\}", re.DOTALL)
_JOB_META_KEY = re.compile(r'^    case (?:(\w+)|"(\w+)"):', re.MULTILINE)
_ID_CONST = re.compile(r'const (SCAN_ID|UPDATE_CHECK_ID) = "(\w+)";')
#: Every case's arm carries exactly one multiline ``title:``, so counting them counts the
#: population the key matcher is supposed to collect (the ``default`` arm returns inline and
#: is rightly not counted: it is the fallback, not copy). A flag-shaped assertion alone
#: cannot tell an entry that complies from one this parser stopped seeing, since both would
#: read green.
_JOB_META_TITLE = re.compile(r"^        title:", re.MULTILINE)


def test_every_scheduled_job_has_operator_copy_on_the_jobs_page() -> None:
    """A job the server schedules renders on the Jobs page with a title a person wrote.

    The list itself is the server's: ``JobsPanel`` maps over the response, so a job added in
    ``scheduler.DEFAULT_MAINTENANCE_CRONS`` appears with no frontend edit at all, and
    ``jobMeta``'s fallback then prints the raw id as its title, so the operator reads
    "check_for_updates" where every neighbor reads a sentence, with no description and no
    off-warning under the switch that turns it off. Nothing fails when a job like that is
    added, which is why this is a test and not a note: the fallback exists for the type
    checker, not as a shipping state.

    Both directions. A stale entry for a job that no longer exists is dead copy nobody will
    ever see, and it is the half a hand-maintained map keeps longest.
    """
    source = _JOBS_PANEL_TSX.read_text(encoding="utf-8")
    block_match = _JOB_META_BLOCK.search(source)
    assert block_match, "parsed no jobMeta function out of JobsPanel.tsx -- the matcher is stale"
    block = block_match.group(1)

    constants = dict(_ID_CONST.findall(source))
    assert constants, "parsed no id constants out of JobsPanel.tsx -- the matcher is stale"

    keys = {
        constants[computed] if computed else literal
        for computed, literal in _JOB_META_KEY.findall(block)
    }
    entries = len(_JOB_META_TITLE.findall(block))
    assert len(keys) == entries, (
        f"jobMeta holds {entries} arms but this test collected {len(keys)} case keys. "
        "The key matcher missed a spelling -- fix it before trusting the comparison below, "
        "which cannot tell an entry that complies from one it never saw (rule 147)."
    )

    assert keys == set(SCHEDULABLE_JOB_IDS), (
        "frontend/src/components/JobsPanel.tsx's jobMeta and the jobs the server schedules "
        "disagree.\n"
        f"  scheduled with no copy: {sorted(set(SCHEDULABLE_JOB_IDS) - keys) or 'none'}\n"
        f"  copy for no such job:   {sorted(keys - set(SCHEDULABLE_JOB_IDS)) or 'none'}\n"
        "Add a case reading the job's jobs.meta.* title/desc/offWarning from the catalog, or "
        "drop the stale one. The off-warning states what stops happening when the job is off "
        "(rule 55)."
    )


# --- the layering backend.md's *Architecture* section describes -----------------------------

#: The four packages *Architecture* names, top of the stack first. An import that reaches a
#: package LATER in this tuple runs downward and is fine; one that reaches a package EARLIER
#: runs upward, and refusing that is the whole of the test below.
#:
#: `clients` above `engine` is the one position the prose does not hand you directly, and the
#: live edge is what fixes it: `clients/plex.py` takes `PlexFile`, `PlexItem`, `parse_guids`
#: and `to_basename` from `engine/identity.py`, whose own *Why this module is pure* section
#: says it holds data types and pure functions while the index builders that call Plex and
#: Tautulli live above it and hand the frozen types in. So that edge is the shape the module
#: was designed for. The wrong direction would be its reverse, the decision engine reaching
#: for a client, which is zero today and which this ordering is what holds at zero.
#:
#: **Scoped to these four deliberately.** `notify` and `services` are a real runtime two-cycle
#: (`notify/discord.py` <-> `services/leaving_soon.py`), so a gate that swept every package under
#: `src/reaper` would be red the day it landed and would get deleted rather than fixed.
#:
#: That pair is a cycle between packages and not between modules: `discord.py` imports
#: `services/app_settings.py`, `leaving_soon.py` imports `discord.py`, and neither module
#: reaches itself. So `test_every_import_cycle_under_src_is_one_someone_declared` below does
#: sweep all of `src/reaper`, at module granularity, and the pair is not one of the two it
#: declares. The two gates answer different questions and both are wanted: this one holds a
#: direction across four packages, that one holds the module graph to a declared set of cycles.
_LAYERS = ("api", "services", "clients", "engine")

#: Every `.py` file under those four, which is the population the walk parses. It moves when a
#: module is added, split or deleted, and it is pinned because a walk that quietly stopped
#: reading the tree would satisfy every assertion below by finding nothing at all.
_EXPECTED_LAYERED_MODULES = 92

#: Every ordered pair where one of the four imports another, reconciled by hand: all six
#: downward pairs are live, and no upward pair is. Asserted as an equality rather than a subset,
#: so a pair that goes to zero is a change someone declares here rather than one nobody sees.
_EXPECTED_LAYER_EDGES = frozenset(
    {
        ("api", "services"),
        ("api", "clients"),
        ("api", "engine"),
        ("services", "clients"),
        ("services", "engine"),
        ("clients", "engine"),
    }
)

#: Every cross-package import that does not run at module import time, by importing file,
#: target, and how it is deferred. Written out rather than counted: a deferred import is how
#: a layering violation hides from a runtime graph, so a new one is a decision made here by
#: hand, never a number bumped to make a red test go green.
#:
#: Empty is the interesting state for this set, not a broken one: every cross-package edge in
#: the four packages currently runs at import time, so the runtime graph is the whole truth
#: about them. A `TYPE_CHECKING` block or a function-local import that merely repeats a
#: module already imported at runtime hides nothing and does not belong here.
_DEFERRED_CROSS_PACKAGE_IMPORTS: frozenset[tuple[str, str, str]] = frozenset()


class _Edge(NamedTuple):
    """One import statement, resolved to the packages it leaves and reaches."""

    #: Repo-relative path of the importing file, posix-spelled.
    path: str
    lineno: int
    #: The importing package and the imported one, both members of `_LAYERS`.
    src: str
    dst: str
    #: The full dotted module the import names.
    target: str
    #: "" when the import runs at module import time, else how it is deferred.
    deferred: str


def _is_type_checking(test: ast.expr) -> bool:
    """``if TYPE_CHECKING:`` and ``if typing.TYPE_CHECKING:``, and nothing else.

    ``if not TYPE_CHECKING:`` is deliberately not one of them: it runs, so whatever it imports
    is a runtime edge however it is spelled.
    """
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING"


def _deferred_import_lines(tree: ast.Module) -> dict[int, str]:
    """Line -> how it is deferred, for every import that does not run at module import time.

    Two spellings defer one and the tree uses both: inside a ``def``/``async def``, which runs
    on the first call, and inside ``if TYPE_CHECKING:``, which never runs. TYPE_CHECKING wins
    where they nest, since that import has no runtime existence to defer.
    """
    deferred: dict[int, str] = {}
    for scope in ast.walk(tree):
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for node in ast.walk(scope):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    deferred[node.lineno] = "function-local"
    for scope in ast.walk(tree):
        if isinstance(scope, ast.If) and _is_type_checking(scope.test):
            for node in ast.walk(scope):
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    deferred[node.lineno] = "TYPE_CHECKING"
    return deferred


def _imported_modules(node: ast.Import | ast.ImportFrom, package: str) -> list[str]:
    """Every dotted module ``node`` reaches, made absolute against its containing ``package``.

    ``import a.b`` and ``import a.b as c`` both name ``a.b``. ``from a.b import c`` names
    ``a.b``, the ``c`` being a symbol rather than a module in every case but one.

    The exception is ``from reaper import services``, where the `from` clause is the parent
    and the imported name is the package itself. Reading the clause alone would miss that
    edge entirely, which would report a layering violation as clean. The idiom is live in the
    tree: `api/logs.py` and `api/settings.py` both spell it, and both are non-edges today
    only because `logbuffer` and `launcher` are not among the four; one package over and it
    would go silent. So each imported name is checked too, whenever the clause resolves to
    `reaper` itself. `from a.b import c` is left alone: `c` there really is a symbol, and a
    package that deep would already have been named by the clause.

    A relative ``from . import x`` resolves against ``package``. The four hold none today,
    and one that arrives must not drop out of the walk unseen.
    """
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    base = node.module or ""
    if node.level:
        parent = package.rsplit(".", node.level - 1)[0]
        base = f"{parent}.{node.module}" if node.module else parent
    if base == "reaper":
        return [f"reaper.{alias.name}" for alias in node.names]
    return [base] if base else []


def _edges_in(source: str, path: str) -> list[_Edge]:
    """Every cross-package import in ``source``, for a file at repo-relative ``path``.

    Split out from the walk so the classifier can be run against import forms the tree does
    not currently spell as well as the ones it does.
    """
    parts = Path(path).with_suffix("").parts
    src = parts[1]
    # The containing package, which is what a relative import resolves against. The same
    # expression serves `__init__.py`, where `.` means the package the file *is* rather than
    # the one above it, because dropping the last part gets there from either side.
    package = ".".join(parts[:-1])
    tree = ast.parse(source)
    deferred = _deferred_import_lines(tree)
    edges: list[_Edge] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        for target in _imported_modules(node, package):
            bits = target.split(".")
            if len(bits) < 2 or bits[0] != "reaper" or bits[1] not in _LAYERS:
                continue
            if bits[1] == src:
                continue
            edges.append(
                _Edge(path, node.lineno, src, bits[1], target, deferred.get(node.lineno, ""))
            )
    return edges


@lru_cache(maxsize=1)
def _layered_modules() -> tuple[tuple[str, str], ...]:
    """Every module under the four packages, as (repo-relative posix path, source)."""
    return tuple(
        (p.relative_to(SRC.parent).as_posix(), p.read_text(encoding="utf-8"))
        for layer in _LAYERS
        for p in sorted((SRC / layer).rglob("*.py"))
    )


@lru_cache(maxsize=1)
def _cross_package_edges() -> tuple[_Edge, ...]:
    """Every import that leaves one of the four packages for another."""
    return tuple(edge for path, source in _layered_modules() for edge in _edges_in(source, path))


def test_the_four_packages_import_only_downward() -> None:
    """backend.md's *Architecture* section describes a stack, and nothing held it to one.

    The claim it makes is a dependency direction: routers sit on services, services compose
    the decision engine and the HTTP clients, and neither of those two reaches back up. That
    holds today only because everyone who has touched it kept it true by hand. The failure
    this prevents is not a crash, since Python imports a cycle happily until it does not; it
    is `engine/` growing a reason to know about `services/`, at which point the one place a
    fate is decided stops being separable from the code that acts on it.

    The pinned module count is the load-bearing half. A direction assertion is a flag: it
    cannot tell a module that complies from one the walk never opened, so a scan scoped to
    the wrong root, or one that stopped parsing, would report a clean stack while reading
    nothing. The same applies to `_EXPECTED_LAYER_EDGES`, which is an equality for the same
    reason.

    Every cross-package import that does not run at module import time still runs downward,
    so deferred imports are held to the same rule as the rest and pinned by name in the test
    below.
    """
    modules = _layered_modules()
    assert len(modules) == _EXPECTED_LAYERED_MODULES, (
        f"expected {_EXPECTED_LAYERED_MODULES} modules under {'/, '.join(_LAYERS)}/, walked "
        f"{len(modules)}.\n\nIf you ADDED or DELETED one, bump the number here, and here only.\n"
        "The archived simplification plan restates this figure in two places and is frozen\n"
        "history, so both copies stay at the number they measured.\n"
        "`_EXPECTED_SOURCE_MODULES` moves with the same module, counting all of src/reaper\n"
        "rather than these four, and it fails separately rather than telling you about this.\n"
        "If you did not add or delete one, the walk lost part of the tree -- and every\n"
        "assertion below passes on what it cannot see."
    )
    rank = {layer: i for i, layer in enumerate(_LAYERS)}
    upward = [e for e in _cross_package_edges() if rank[e.dst] < rank[e.src]]
    assert not upward, (
        "these imports run UP the stack:\n"
        + "\n".join(f"  {e.path}:{e.lineno}  {e.src} -> {e.dst}  ({e.target})" for e in upward)
        + "\n\nThe order is "
        + " -> ".join(_LAYERS)
        + ", and a package may only import one to its right. If the\n"
        "import is right and the order is wrong, move _LAYERS and say why -- but read\n"
        "engine/identity.py's 'Why this module is pure' section first: it is the reason the\n"
        "decision engine is at the bottom and takes nothing from anywhere."
    )
    found = frozenset((e.src, e.dst) for e in _cross_package_edges())
    assert found == _EXPECTED_LAYER_EDGES, (
        "the set of package pairs that import each other moved.\n"
        f"  new:  {sorted(found - _EXPECTED_LAYER_EDGES) or 'none'}\n"
        f"  gone: {sorted(_EXPECTED_LAYER_EDGES - found) or 'none'}\n\n"
        "A new pair is a layer boundary being crossed for the first time; one that went away\n"
        "is a dependency the stack no longer has. Both are worth a sentence in the pull\n"
        "request, and both are declared here rather than discovered later."
    )


def test_every_deferred_cross_package_import_is_named() -> None:
    """An import that does not run at module import time is invisible to a runtime graph.

    That is what makes the escape hatch worth pinning rather than counting. `if TYPE_CHECKING:`
    and a `def`-local import are both legitimate, since they are how a genuine cycle gets
    broken, and they are also exactly where a layering violation would go to hide, since the
    module graph a tool draws does not have the edge at all.

    Empty, and still a live assertion. It fires on any deferred cross-package import that
    arrives. What it cannot notice on its own is a walk that collects nothing, since an empty
    walk equals an empty expectation. `test_the_four_packages_import_only_downward` covers
    that, pinning the module count and a non-empty edge set off the same walk.
    """
    deferred = frozenset(
        (e.path, e.target, e.deferred) for e in _cross_package_edges() if e.deferred
    )
    assert deferred == _DEFERRED_CROSS_PACKAGE_IMPORTS, (
        "the deferred cross-package imports moved.\n"
        f"  new:  {sorted(deferred - _DEFERRED_CROSS_PACKAGE_IMPORTS) or 'none'}\n"
        f"  gone: {sorted(_DEFERRED_CROSS_PACKAGE_IMPORTS - deferred) or 'none'}\n\n"
        "The set is empty, so anything here at all is NEW, and a new one needs a\n"
        "reason written down: it is a cross-package dependency that no import graph will show,\n"
        "so if it is here to break a cycle, name the cycle."
    )


def test_the_import_classifier_reads_every_form_the_tree_spells_an_import() -> None:
    """The walk above is worth what its parser can resolve, so the forms are run, not assumed.

    A matcher ships with the spellings it accepts and the ones it rejects. The relative forms
    are the sharp ones: the four packages hold none today, so nothing in the tree would
    notice `from ..engine import x` silently resolving to nothing and dropping out of the
    walk, which is a layering violation the gate would report as clean.
    """
    cases = {
        "from reaper.engine.gates import Facts": ("engine", "reaper.engine.gates", ""),
        "from reaper.engine import gates": ("engine", "reaper.engine", ""),
        "import reaper.clients.plex": ("clients", "reaper.clients.plex", ""),
        "import reaper.clients.plex as plex": ("clients", "reaper.clients.plex", ""),
        "from ..engine.gates import Facts": ("engine", "reaper.engine.gates", ""),
        "from ..engine import gates": ("engine", "reaper.engine", ""),
        # The `from` clause is the parent, so the package is the imported name. Reading the
        # clause alone would drop this edge entirely, and `from reaper import <name>` is
        # spelled in two of the four packages already, for modules outside them, which is the
        # only reason it is not a live hole.
        "from reaper import engine": ("engine", "reaper.engine", ""),
        "from .. import engine": ("engine", "reaper.engine", ""),
        "from reaper import engine as e": ("engine", "reaper.engine", ""),
        "if TYPE_CHECKING:\n    from reaper.engine import gates": (
            "engine",
            "reaper.engine",
            "TYPE_CHECKING",
        ),
        "if typing.TYPE_CHECKING:\n    from reaper.engine import gates": (
            "engine",
            "reaper.engine",
            "TYPE_CHECKING",
        ),
        "def f():\n    from reaper.engine import gates": (
            "engine",
            "reaper.engine",
            "function-local",
        ),
        "async def f():\n    from reaper.engine import gates": (
            "engine",
            "reaper.engine",
            "function-local",
        ),
        "class C:\n    def m(self):\n        from reaper.engine import gates": (
            "engine",
            "reaper.engine",
            "function-local",
        ),
        # It runs, so it is a runtime edge whatever the condition is called.
        "if not TYPE_CHECKING:\n    from reaper.engine import gates": (
            "engine",
            "reaper.engine",
            "",
        ),
        # A class body runs at import time too.
        "class C:\n    from reaper.engine import gates": ("engine", "reaper.engine", ""),
    }
    for source, (dst, target, deferred) in cases.items():
        edges = _edges_in(source, "reaper/services/thing.py")
        assert len(edges) == 1, f"expected one edge from {source!r}, got {edges}"
        assert (edges[0].dst, edges[0].target, edges[0].deferred) == (dst, target, deferred), (
            f"{source!r} classified as {edges[0].dst}/{edges[0].target}/"
            f"{edges[0].deferred!r}, expected {dst}/{target}/{deferred!r}"
        )

    # And the forms that are correctly not an edge: the package importing itself, a package
    # outside the four, and a third-party module whose name merely starts the same way.
    for source in (
        "from reaper.services.planner import MediaRef",
        "from reaper.notify.discord import DiscordNotifier",
        "from reaper.config import Settings",
        "import structlog",
        # The `from reaper import <name>` arm above must not turn a module outside the four
        # into an edge. Both of these are spelled in the tree today.
        "from reaper import logbuffer",
        "from reaper import launcher, crypto",
    ):
        assert not _edges_in(source, "reaper/services/thing.py"), f"should be no edge: {source}"


# --- the import cycles under src/reaper are declared, not discovered -----------------------

#: Every `.py` file under `src/reaper`, which is the population the cycle walk parses. Pinned
#: for the same reason `_EXPECTED_LAYERED_MODULES` is: a walk that stopped reading the tree
#: finds no cycles at all, and the assertion below cannot tell that from a clean graph. A
#: different population from that constant, which counts what is under the four packages
#: only, so a bump to one has no reason to touch the other. The failure message below names
#: the constant the same way.
_EXPECTED_SOURCE_MODULES = 127

#: Every import cycle under `src/reaper`, each rotated to start at its smallest member. Two,
#: and both are one edge: `api/settings.py` imports `reaper.launcher` at module level,
#: `launcher` reaches `main` to serve, and `main` mounts every router. Written out rather
#: than counted, because a cycle is a coupling someone chose and the next reader needs to
#: know which two.
#:
#: That edge is two function calls, not two constants, so it is not a one-string fix:
#: `_desktop_out` calls `launcher.desktop_platform()` and the desktop save calls
#: `launcher.write_conf_values()`. Breaking it means moving behavior, not a name.
#:
#: Nothing fails while a cycle like this exists, which is why this list exists: a constant
#: imported only for its value, such as a filename, is the shape most likely to add one back.
_KNOWN_IMPORT_CYCLES = frozenset(
    {
        ("reaper.api.plex", "reaper.api.settings", "reaper.launcher", "reaper.main"),
        ("reaper.api.settings", "reaper.launcher", "reaper.main"),
    }
)


def _module_candidates(node: ast.Import | ast.ImportFrom, package: str) -> list[str]:
    """Every dotted name ``node`` could be naming, made absolute against ``package``.

    `_imported_modules` above answers which package an import reaches, which is all the
    layering walk needs. This needs the module, so each imported name is offered as a
    submodule too: `from reaper.services import app_settings` reaches
    `services/app_settings.py`, and reading the `from` clause alone would stop at the
    package's empty `__init__.py` and lose the edge. Names that are symbols rather than
    modules resolve to nothing and drop out in `_module_import_graph`.
    """
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    base = node.module or ""
    if node.level:
        parent = package.rsplit(".", node.level - 1)[0]
        base = f"{parent}.{node.module}" if node.module else parent
    if not base:
        return []
    return [base, *(f"{base}.{alias.name}" for alias in node.names)]


@lru_cache(maxsize=1)
def _module_import_graph() -> dict[str, frozenset[str]]:
    """Every module under `src/reaper`, mapped to the in-tree modules it imports at runtime.

    Top-level and function-local imports both count; `if TYPE_CHECKING:` does not, because it
    never runs and cannot make a cycle real. Counting the function-local ones is the whole
    reason this gate works: the top-level graph alone is acyclic today and stays acyclic when
    the cycles below are put back, since `launcher.main()` imports `reaper.preflight` and
    `reaper.main` from inside the function. A cycle broken by deferring one edge is still a
    cycle, and the deferral is what a module graph drawn from top-level imports cannot see.

    A package's `__init__.py` is a module here like any other, because importing
    `reaper.services.app_settings` executes `reaper/services/__init__.py` as well. Every such
    file imports nothing today, so they carry no outgoing edges.
    """
    names = {}
    for path in sorted(SRC.rglob("*.py")):
        parts = list(path.relative_to(SRC.parent).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        names[".".join(parts)] = path
    graph: dict[str, frozenset[str]] = {}
    for name, path in names.items():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        deferred = _deferred_import_lines(tree)
        package = name if path.name == "__init__.py" else name.rsplit(".", 1)[0]
        reached: set[str] = set()
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            if deferred.get(node.lineno) == "TYPE_CHECKING":
                continue
            for candidate in _module_candidates(node, package):
                if candidate in names and candidate != name:
                    reached.add(candidate)
        graph[name] = frozenset(reached)
    return graph


def _import_cycles(graph: dict[str, frozenset[str]]) -> set[tuple[str, ...]]:
    """Every simple cycle in ``graph``, each rotated to start at its smallest member.

    Enumerated from the smallest member outward, so each cycle is found exactly once and the
    result needs no de-duplication. The graph is a DAG plus a small number of back edges,
    which is what keeps a walk over simple paths cheap.
    """
    order = {node: i for i, node in enumerate(sorted(graph))}
    found: set[tuple[str, ...]] = set()

    def walk(start: str, node: str, path: list[str]) -> None:
        for nxt in sorted(graph[node]):
            if nxt == start:
                found.add(tuple(path))
            elif nxt not in path and order[nxt] > order[start]:
                walk(start, nxt, [*path, nxt])

    for start in sorted(graph):
        walk(start, start, [start])
    return found


def test_every_import_cycle_under_src_is_one_someone_declared() -> None:
    """Nothing held the module graph, and a returning cycle costs one import line to add.

    A constant imported only for its value, such as a filename, is the shape most likely to
    create a cycle like this: `services/backup.py` or `services/restore.py` importing
    `reaper.launcher` for one filename would close a cycle through `launcher` and `main`.

    Nothing would fail while such an import exists, and three other gates would miss it too.
    The layering walk above reads the four packages only, and `reaper.launcher` is outside
    them. The deferred-import gate reads cross-package imports that do not run, and this one
    would run. A graph built from top-level imports alone stays acyclic either way, because
    the edge that closes the cycle is a function-local import inside `launcher.main()`.

    Python imports a cycle happily until it does not. The failure this prevents is a module
    cut whose graph would not boot, reading as clean right up to the boot.

    It excludes ``TYPE_CHECKING`` edges, so a cycle broken by a type-only import is invisible
    to it. That is deliberate, since those imports do not run and cannot fail a boot, but it
    means the walk is not an inventory of every coupling. ``services/lists.py`` and
    ``services/list_config.py`` are a live example: they import each other, one of them under
    ``TYPE_CHECKING``, and promoting that one raises ``ImportError`` on three modules. Nothing
    here would say so, and the deferred-import gate skips it too for being same-package.
    """
    graph = _module_import_graph()
    assert len(graph) == _EXPECTED_SOURCE_MODULES, (
        f"expected {_EXPECTED_SOURCE_MODULES} modules under src/reaper/, walked {len(graph)}.\n\n"
        "If you ADDED or DELETED one, bump the number. `_EXPECTED_LAYERED_MODULES` counts a\n"
        "narrower population (the four packages only) and moves separately.\n"
        "If you did not, the walk lost part of the tree, and the assertion below passes on\n"
        "what it cannot see."
    )
    found = _import_cycles(graph)
    assert found == _KNOWN_IMPORT_CYCLES, (
        "the import cycles under src/reaper moved.\n"
        + "  new:  "
        + (
            "\n        ".join(" -> ".join(c) for c in sorted(found - _KNOWN_IMPORT_CYCLES))
            or "none"
        )
        + "\n  gone: "
        + (
            "\n        ".join(" -> ".join(c) for c in sorted(_KNOWN_IMPORT_CYCLES - found))
            or "none"
        )
        + "\n\nOne that went away is wave 9 landing, and the entry comes out. A NEW one is a\n"
        "coupling to break where the dependency is wrong, never by deferring the import:\n"
        "a function-local or `TYPE_CHECKING` import leaves the coupling and hides the edge.\n"
        "Where a constant or a type is the whole reason for the edge, move it to a leaf both\n"
        "sides already import. `config.LAUNCHER_CONF_NAME` is what that looks like."
    )


def test_the_cycle_walk_reports_the_cycles_it_is_given() -> None:
    """The gate above is mostly an absence, so the detector is driven directly by test cases.

    A walk that returned nothing would be green on any tree with no cycles left to lose, and
    two of these shapes are ones a wrong detector could misreport: a diamond has two paths to
    one module and no cycle, and a self-edge-free chain has neither.

    The classifier gets the same treatment. `from reaper.services import app_settings` is
    the form that decides whether this graph has module edges at all, and reading the `from`
    clause alone would resolve it to the package's empty `__init__.py`.
    """
    two = {"a": frozenset({"b"}), "b": frozenset({"a"})}
    assert _import_cycles(two) == {("a", "b")}
    long_way = {
        "a": frozenset({"b"}),
        "b": frozenset({"c"}),
        "c": frozenset({"a"}),
        "d": frozenset(),
    }
    assert _import_cycles(long_way) == {("a", "b", "c")}
    # Two cycles sharing a module, so a detector that stops at the first one is short here.
    figure_eight = {
        "a": frozenset({"b"}),
        "b": frozenset({"a", "c"}),
        "c": frozenset({"b"}),
    }
    assert _import_cycles(figure_eight) == {("a", "b"), ("b", "c")}
    diamond = {
        "a": frozenset({"b", "c"}),
        "b": frozenset({"d"}),
        "c": frozenset({"d"}),
        "d": frozenset(),
    }
    assert _import_cycles(diamond) == set()
    assert _import_cycles({"a": frozenset({"b"}), "b": frozenset()}) == set()

    forms = {
        "from reaper.services import app_settings": "reaper.services.app_settings",
        "from reaper.config import Settings": "reaper.config",
        "import reaper.clients.plex": "reaper.clients.plex",
        "from reaper import launcher": "reaper.launcher",
        "from ..engine import gates": "reaper.engine.gates",
        "from ..engine.gates import Facts": "reaper.engine.gates",
    }
    modules = set(_module_import_graph())
    for source, expected in forms.items():
        node = ast.parse(source).body[0]
        assert isinstance(node, (ast.Import, ast.ImportFrom))
        resolved = [c for c in _module_candidates(node, "reaper.services") if c in modules]
        assert expected in resolved, f"{source!r} resolved to {resolved}, expected {expected}"


# --- the frontend has no import cycles at all ----------------------------------------------

#: Every `.ts`/`.tsx` file under `frontend/src`, which is the population the walk below
#: parses. Pinned for the same reason as `_EXPECTED_SOURCE_MODULES`, and it carries more
#: weight here: the expected cycle set is empty, so a walk that stopped reading the tree
#: would agree with a clean graph exactly.
_EXPECTED_FRONTEND_MODULES = 252

#: The two extensions a module in this tree can carry, and the only ones the walk resolves to.
_TS_SUFFIXES = (".ts", ".tsx")

#: A static `import`/`export` of a relative specifier, in every spelling the tree uses: a
#: bare side-effect import, a default, a braced list running over several lines, and a
#: re-export. The body may not cross a quote, a backtick, a paren, or a semicolon, so it
#: cannot run out of its own statement into the next one's string. Anchored at a line start
#: or a `;`, since prettier puts every statement on its own line and the `;` arm is the belt
#: for a file that somehow arrives unformatted.
#:
#: `import type` and `export type` are left out, and under `verbatimModuleSyntax` (set in
#: `frontend/tsconfig.json`) that is the exact line the compiler draws: the `type` statement
#: is erased, and `import { type A } from "./x"` emits `import {} from "./x"`, a real
#: runtime edge this therefore counts.
#:
#: It runs over `_without_comments`, so a commented-out import is not an edge. Reading a
#: quotation of an import as a real one is fail-closed: it invents a cycle nobody wrote,
#: which is the harmless direction and still a false red somebody has to chase.
_TS_STATIC_IMPORT = re.compile(
    r"""(?m)(?:^|;)[ \t]*(?:import|export)\s+(?!type[\s{])"""
    r"""(?:[^'"`();]*?\bfrom\s*)?['"](\.[^'"]+)['"]"""
)

#: `await import("./x")`, which is a runtime edge like any other: `App.tsx` reaches five of
#: the six routes this way, and the policy editor is reached by nothing else in that file.
#:
#: Three spellings this must still catch, all of them fail-open, which is the direction that
#: loses a cycle rather than inventing one: Vite's documented
#: `import(/* @vite-ignore */ "./x")`, a backtick specifier, and `typeof` separated from
#: `import(` by anything but one space. `typeof` is matched and discarded rather than
#: excluded by a lookbehind, because Python's lookbehind is fixed-width and
#: `typeof\n  import("./x")` is legal.
_TS_DYNAMIC_IMPORT = re.compile(
    r"""(?P<typeof>\btypeof\s+)?\bimport\(\s*(?:/\*.*?\*/\s*)?['"`](\.[^'"`]+)['"`]""",
    re.S,
)


def _ts_module_key(path: Path) -> str:
    """``frontend/src``-relative, extension dropped: `components/PolicyEditor`."""
    return path.relative_to(FRONTEND_SRC).with_suffix("").as_posix()


@lru_cache(maxsize=1)
def _frontend_import_graph() -> dict[str, frozenset[str]]:
    """Every module under `frontend/src`, mapped to the in-tree modules it imports at runtime.

    Test files are in the population rather than filtered out. A component never imports a
    test, so they close no cycle, and leaving them in means no skip list to keep current.

    A specifier resolves the way the bundler resolves it, and the near-miss is the bug. The
    candidates are the specifier itself only when it already spells a module extension, then
    the specifier plus each extension, then an `index` barrel under it. Taking the bare
    specifier unconditionally and stripping a suffix off it instead would resolve
    `./dissolve.generated` to `brand/dissolve`, giving a module an edge its source does not
    have, and would resolve `./index.css` to nothing at all.

    There are no barrels in the tree today, so that pair of candidates is what stops a future
    one from silently dropping its edges. Every candidate is checked for containment before it
    is made relative: `resolveJsonModule` is on and two files already import JSON, so a
    specifier reaching out of `frontend/src` is ordinary and must drop out rather than raise.
    """
    paths = [
        path
        for path, _ in _repo_text_files()
        if path.suffix in _TS_SUFFIXES and path.is_relative_to(FRONTEND_SRC)
    ]
    files = {_ts_module_key(path): path for path in paths}
    # `announce.ts` beside `announce.tsx` is one key for two files: one module's imports are
    # never parsed and the other's are silently replaced. The pinned count below counts KEYS and
    # cannot see it, so the collision is caught here instead of arriving as a missing edge.
    collided = sorted(k for k, n in Counter(_ts_module_key(p) for p in paths).items() if n > 1)
    assert not collided, (
        f"two files under frontend/src share a module key: {collided}. One of them is missing "
        "from the graph entirely and the other's edges were overwritten. Rename one, or teach "
        "`_ts_module_key` to keep the extension."
    )
    graph: dict[str, frozenset[str]] = {}
    for name, path in files.items():
        text = _without_comments(path.read_text(encoding="utf-8"))
        specs = [m.group(1) for m in _TS_STATIC_IMPORT.finditer(text)]
        specs += [m.group(2) for m in _TS_DYNAMIC_IMPORT.finditer(text) if not m.group("typeof")]
        reached = set()
        for spec in specs:
            base = (path.parent / spec).resolve()
            candidates = [base] if base.suffix in _TS_SUFFIXES else []
            candidates += [base.with_name(base.name + s) for s in _TS_SUFFIXES]
            candidates += [base / f"index{s}" for s in _TS_SUFFIXES]
            for candidate in candidates:
                if not candidate.is_relative_to(FRONTEND_SRC):
                    continue
                target = _ts_module_key(candidate)
                if target in files and target != name:
                    reached.add(target)
        graph[name] = frozenset(reached)
    return graph


def test_the_frontend_has_no_import_cycles() -> None:
    """The SPA has no import cycles, and the expected set is empty rather than declared.

    A browser bundle tolerates a cycle until an initialization order changes under it, and
    nothing here needs one, unlike the Python twin above, which declares its two because
    those are a coupling someone chose and cannot cheaply undo.

    The walk is shared: this builds the graph, `_import_cycles` finds the cycles, and
    `test_the_cycle_walk_reports_the_cycles_it_is_given` is what proves the finder is not
    simply returning nothing.
    """
    graph = _frontend_import_graph()
    assert len(graph) == _EXPECTED_FRONTEND_MODULES, (
        f"expected {_EXPECTED_FRONTEND_MODULES} .ts/.tsx files under frontend/src/, walked "
        f"{len(graph)}.\n\n"
        "If you ADDED or DELETED one, bump the number. If you did not, the walk lost part of\n"
        "the tree, and an empty expected cycle set is green on a graph it never read."
    )
    found = _import_cycles(graph)
    assert found == set(), (
        "a new import cycle under frontend/src:\n  "
        + "\n  ".join(" -> ".join(c) for c in sorted(found))
        + "\n\nBreak it where the dependency is wrong, never by deferring the import: a\n"
        "`import type` or a dynamic `import()` written to dodge this leaves the coupling and\n"
        "hides the edge. Where a constant, a type or one small component is the whole reason\n"
        "for the edge, move it to a leaf both sides already import.\n"
        "`components/PosterFallback.tsx` is what that looks like."
    )


def test_the_frontend_import_walk_reads_the_spellings_the_tree_uses() -> None:
    """The gate above is an absence, so the two matchers behind it are driven by test cases.

    A regex is bounded by the syntax it parses. The synthetic half fixes what each spelling
    must resolve to, including every one that must resolve to nothing, since those are the
    cases a matcher passes by doing nothing at all, so they are written out rather than
    assumed. The live half then asserts edges the real tree has, because a matcher can be
    right about a string and still never fire against a file: `App.tsx` reaches
    `ReviewQueue` statically and the policy editor only through
    `lazy(async () => (await import(...)))`, which is that file's one non-type reference to
    it, so those two edges are one proof each for the two matchers.

    The fail-open cases are the ones worth the lines. A spelling the dynamic matcher misses
    is a real runtime edge dropped, which is a cycle this gate then reports as absent:
    `import(/* @vite-ignore */ "./x")`, a backtick specifier, and `typeof` separated from
    `import(` by a newline. A spelling the static matcher over-reads is the other direction,
    a cycle nobody wrote, and those are listed too.
    """
    graph = _frontend_import_graph()
    assert "components/ReviewQueue" in graph["App"], (
        "the static-import matcher found no edge from App.tsx to the review queue, which it "
        "imports at the top of the file."
    )
    assert "components/PolicyEditor" in graph["App"], (
        "the dynamic-import matcher found no edge from App.tsx to the policy editor, which is "
        "reached only through `lazy(async () => (await import(...)))`."
    )

    static = {
        'import { PosterFallback } from "./PosterFallback";': ["./PosterFallback"],
        'import App from "./App";': ["./App"],
        'import "./index.css";': ["./index.css"],
        'export { humanDays } from "../format";': ["../format"],
        'import {\n  a,\n  b,\n} from "./x";': ["./x"],
        # Erased by the compiler, so it cannot make a cycle real.
        'import type { Focus } from "./navIntent";': [],
        'export type { Panel } from "./Settings";': [],
        # A value import that merely mentions `type` inline still emits, and still counts.
        'import { type Focus, goTo } from "./navIntent";': ["./navIntent"],
        # Not an import at all, and the shape a `from`-anchored matcher reads as one.
        'const cfg = { from: "./x" };': [],
        # Nor is a quotation of one inside a template literal, which the body's own character
        # class is what rejects: the backtick is excluded along with the quotes.
        'export const N = `copied from "./x"`;': [],
        # Two statements on one line, which prettier never writes and which the `;` arm of the
        # anchor is here for: reading only the first is an edge silently dropped.
        'export { a } from "./x"; export { b } from "./y";': ["./x", "./y"],
    }
    for source, expected in static.items():
        assert [m.group(1) for m in _TS_STATIC_IMPORT.finditer(source)] == expected, (
            f"the static-import matcher misread {source!r}"
        )
    # The block-comment case is the walk's, not the pattern's: the pattern has no way to see a
    # `/* */` around a line, and `_without_comments` is what takes it away first.
    commented = '/*\nimport { a } from "./x";\n*/'
    assert [m.group(1) for m in _TS_STATIC_IMPORT.finditer(commented)] == ["./x"]
    assert _TS_STATIC_IMPORT.search(_without_comments(commented)) is None, (
        "a commented-out import still reads as an edge, so the walk must not have stripped "
        "comments before matching."
    )

    dynamic = {
        'const m = await import("./components/Settings");': ["./components/Settings"],
        'type Api = typeof import("./api");': [],
        # Vite's documented escape hatch, which prettier keeps exactly where it is.
        'await import(/* @vite-ignore */ "./x");': ["./x"],
        "await import(`./x`);": ["./x"],
        # `typeof` is matched and discarded rather than excluded by a lookbehind, so the space
        # between the two words may be anything.
        'type A = typeof\n  import("./api");': [],
        'type B = typeof  import("./api");': [],
    }
    for source, expected in dynamic.items():
        assert [
            m.group(2) for m in _TS_DYNAMIC_IMPORT.finditer(source) if not m.group("typeof")
        ] == expected, f"the dynamic-import matcher misread {source!r}"


# --- the HTTP status an InstanceError means is declared once ---------------------------

#: Every `except` arm in `api/` that catches one of the `services.instances` errors. Pinned
#: because the ban below can only judge the handlers the walk collected, and a walk that
#: stopped reading the tree would pass by finding none. Six today: five map the error to a
#: response, and `test_new_instance`'s arm reports it as `map_error` copy beside a passed
#: connection test instead, which is why the second number is not the first.
_EXPECTED_INSTANCE_ERROR_HANDLERS = 6
_EXPECTED_INSTANCE_ERROR_RESPONSES = 5

#: The three the walk recognizes, by the trailing name. Spelled as a suffix set rather than
#: matched on the dotted path, so `instances.InstanceError` and a bare `InstanceError` are one
#: case and a future subclass is caught by being named here rather than by being missed.
_INSTANCE_ERROR_NAMES = frozenset(
    {"InstanceError", "InstanceNotFoundError", "InstanceConflictError"}
)


def _names_an_instance_error(node: ast.expr | None) -> bool:
    """Whether an ``except`` clause catches one of them, in any form the tree may spell it.

    Four forms reach here: a bare ``InstanceError``, a dotted ``instances.InstanceError``, a
    tuple holding either beside an unrelated error (``(IntegrationError,
    instances.InstanceError)``, live in the tree), and a bare ``except:``, which names
    nothing and so catches these too, but cannot be told apart from any other blanket catch
    and is banned elsewhere. Reading the trailing name is what makes the first two one case;
    anchoring on the dotted spelling instead would only read the one the tree happens to use.
    """
    if node is None:
        return False
    if isinstance(node, ast.Tuple):
        return any(_names_an_instance_error(el) for el in node.elts)
    if isinstance(node, ast.Attribute):
        return node.attr in _INSTANCE_ERROR_NAMES
    return isinstance(node, ast.Name) and node.id in _INSTANCE_ERROR_NAMES


def _http_status_sites(handler: ast.ExceptHandler) -> list[tuple[int, str, ast.expr | None]]:
    """Every call inside ``handler`` that turns the caught error into an HTTP response: its
    line, its callee name, and the status argument it hand-writes (``None`` for
    ``refuse_from``, which takes no status argument at all).

    ``ast.walk`` visits the ``ast.Call`` node itself whether it sits under an ``ast.Raise``
    (``raise HTTPException(...)``) or a bare ``ast.Expr`` (``refuse(...)``, ``refuse`` being
    typed ``NoReturn`` and raising internally), so neither wrapper needs its own branch.

    Four spellings, because the tree spells it four ways: ``raise HTTPException(status,
    ...)`` positionally; ``status_code=``, which ``api/lists.py`` uses twice; ``refuse(status,
    code, ...)``, hand-writing a status the same way; and ``refuse_from(exc)``, the one
    spelling that carries no status argument at all, because ``api.errors.refuse_from``
    always reads ``exc.status`` internally, which is what makes the five instance-error arms
    this walk exists for structurally unable to hand-write one any more. A reader missing any
    one spelling does not report that arm as a violation. It drops the arm out of the
    population entirely, so the count below fails saying an arm stopped answering when the
    truth is that it answered in a spelling nobody could read.
    """
    out: list[tuple[int, str, ast.expr | None]] = []
    for node in ast.walk(handler):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
        if name == "refuse_from":
            out.append((node.lineno, name, None))
        elif name in ("HTTPException", "refuse"):
            keyword = next((kw.value for kw in node.keywords if kw.arg == "status_code"), None)
            status = node.args[0] if node.args else keyword
            if status is not None:
                out.append((node.lineno, name, status))
    return sorted(out, key=lambda site: site[0])


def _instance_error_handlers() -> list[tuple[str, int, ast.ExceptHandler]]:
    """Every such arm across ``api/``, as (repo-relative path, line, node)."""
    found: list[tuple[str, int, ast.ExceptHandler]] = []
    for path in sorted((SRC / "api").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and _names_an_instance_error(node.type):
                found.append((path.relative_to(REPO).as_posix(), node.lineno, node))
    return found


def test_no_route_hand_writes_the_status_an_instance_error_already_declares() -> None:
    """The status comes from ``exc.status``, never from a number typed at the ``except``.

    ``services.instances`` declares one status per subclass: 422 for the base, 404 for
    not-found, 409 for a name clash, and each subclass's docstring says why. Hand-writing the
    number at the call site instead can go stale silently: a callee that can currently raise
    only ``InstanceNotFound`` and gets a hand-written 404 would keep answering 404 even after
    it grows a reason to raise the base class, telling the operator the instance does not
    exist when the real problem is something else. Reading the declaration through
    ``refuse_from(exc)`` is what makes that unable to happen.

    All five arms use ``refuse_from(exc)``, which reads ``exc.status`` internally and takes
    no status argument to hand-write in the first place, so what this guards is that a sixth
    arm (or an edit to one of the five) does not slip back to a bare
    ``refuse``/``HTTPException`` call that types the number in again.
    """
    handlers = _instance_error_handlers()
    assert len(handlers) == _EXPECTED_INSTANCE_ERROR_HANDLERS, (
        f"{len(handlers)} `except InstanceError` arms under api/, expected "
        f"{_EXPECTED_INSTANCE_ERROR_HANDLERS}. Update the count once the new arm reads "
        f"`exc.status`: {[(p, n) for p, n, _ in handlers]}"
    )

    answered = 0
    for path, _, handler in handlers:
        for lineno, name, status in _http_status_sites(handler):
            answered += 1
            assert name == "refuse_from" and status is None, (
                f"{path}:{lineno} answers with `{name}`, hand-writing a status. Use "
                "`refuse_from(exc)`, which always reads `exc.status`."
            )
    assert answered == _EXPECTED_INSTANCE_ERROR_RESPONSES, (
        f"{answered} of those arms answer with an HTTP response, expected "
        f"{_EXPECTED_INSTANCE_ERROR_RESPONSES}"
    )


def test_the_instance_error_matcher_reads_every_form_the_clause_can_take() -> None:
    """The four forms it must collect, and the ones it must leave alone.

    The ban above is only as wide as this classifier: an arm it does not collect is absent
    from the count and from the assertion at once, so the two agree while disagreeing with the
    tree. Only one of the accepted forms is live in `api/` today.
    """
    accepted = (
        "except InstanceError as exc: pass",
        "except instances.InstanceError as exc: pass",
        "except (IntegrationError, instances.InstanceError) as exc: pass",
        "except (instances.InstanceNotFoundError, ValueError): pass",
        "except InstanceConflictError: pass",
        "except services.instances.InstanceError: pass",
    )
    for clause in accepted:
        tree = ast.parse(f"try:\n    pass\n{clause}")
        handler = next(n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler))
        assert _names_an_instance_error(handler.type), f"should be collected: {clause}"

    for clause in (
        "except IntegrationError as exc: pass",
        "except (ValueError, KeyError): pass",
        "except restore.RestoreError as exc: pass",
        # Catches one, and is indistinguishable from any other blanket catch.
        "except Exception: pass",
    ):
        tree = ast.parse(f"try:\n    pass\n{clause}")
        handler = next(n for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler))
        assert not _names_an_instance_error(handler.type), f"should be left alone: {clause}"


def test_the_status_reader_finds_a_hand_written_one_wherever_it_sits() -> None:
    """``_http_status_sites`` reads the whole handler body, not its first line.

    An arm that logs first, or branches before raising, still raises a status, and a reader
    that only inspected ``handler.body[0]`` would call both of those clean. Driven against a
    nested raise, since that is the shape a future arm most plausibly takes, against
    ``status_code=``, which is a live spelling in ``api/lists.py`` and reaches the ban only
    because the reader takes it, and against both ``refuse(...)`` and ``refuse_from(...)``,
    bare calls rather than a ``raise`` at all.
    """
    nested = ast.parse(
        "try:\n"
        "    pass\n"
        "except InstanceError as exc:\n"
        "    log.warning('x')\n"
        "    if exc.status:\n"
        "        raise HTTPException(404, str(exc)) from exc\n"
        "    raise HTTPException(status_code=409, detail=str(exc)) from exc\n"
    )
    handler = next(n for n in ast.walk(nested) if isinstance(n, ast.ExceptHandler))
    sites = _http_status_sites(handler)
    assert len(sites) == 2, f"both raises should be read, got {len(sites)}"
    (_, _, positional), (_, _, keyword) = sites
    assert isinstance(positional, ast.Constant) and positional.value == 404
    assert isinstance(keyword, ast.Constant) and keyword.value == 409

    # And the compliant spellings, so the ban's accept side is driven too.
    clean = ast.parse(
        "try:\n"
        "    pass\n"
        "except InstanceError as exc:\n"
        "    raise HTTPException(exc.status, str(exc)) from exc\n"
    )
    handler = next(n for n in ast.walk(clean) if isinstance(n, ast.ExceptHandler))
    ((_, name, arg),) = _http_status_sites(handler)
    assert name == "HTTPException"
    assert isinstance(arg, ast.Attribute) and arg.attr == "status"

    # The refuse() spelling: a bare call, never a `raise`, and still readable.
    refuses_clean = ast.parse(
        "try:\n"
        "    pass\n"
        "except InstanceError as exc:\n"
        '    refuse(exc.status, "error.instances.not_found", error=str(exc))\n'
    )
    handler = next(n for n in ast.walk(refuses_clean) if isinstance(n, ast.ExceptHandler))
    ((_, name, arg),) = _http_status_sites(handler)
    assert name == "refuse"
    assert isinstance(arg, ast.Attribute) and arg.attr == "status"

    refuses_dirty = ast.parse(
        "try:\n"
        "    pass\n"
        "except InstanceError as exc:\n"
        '    refuse(404, "error.instances.not_found", error=str(exc))\n'
    )
    handler = next(n for n in ast.walk(refuses_dirty) if isinstance(n, ast.ExceptHandler))
    ((_, name, arg),) = _http_status_sites(handler)
    assert name == "refuse"
    assert isinstance(arg, ast.Constant) and arg.value == 404

    # The refuse_from() spelling: no status argument at all, since it always reads exc.status.
    refuse_from_clean = ast.parse(
        "try:\n    pass\nexcept InstanceError as exc:\n    refuse_from(exc)\n"
    )
    handler = next(n for n in ast.walk(refuse_from_clean) if isinstance(n, ast.ExceptHandler))
    ((_, name, arg),) = _http_status_sites(handler)
    assert name == "refuse_from"
    assert arg is None

    # A raise that is not an HTTPException contributes nothing, so a `raise` re-raising the
    # original cannot be read as an arm that stopped answering.
    bare = ast.parse("try:\n    pass\nexcept InstanceError:\n    raise\n")
    handler = next(n for n in ast.walk(bare) if isinstance(n, ast.ExceptHandler))
    assert _http_status_sites(handler) == []


# --- the bold-when-active strut, and the sentence enumerating it ---------------------

_STYLES = FRONTEND_SRC / "styles"

#: Selecting a control bumps its label 500 -> 600, which would widen it and shove its
#: neighbors sideways. A hidden bold copy of the label reserves the wider width at every
#: weight. `04-buttons.css` holds the rule for four of the five controls carrying one and a
#: comment enumerating all five; `02-masthead.css` holds `.view-tab`'s, byte-identical.
_STRUT_ENUMERATION = _STYLES / "04-buttons.css"

#: Every control that bolds when active or selected. Pinned because both assertions below
#: are set comparisons, and a walk that stopped reading the tree would satisfy a set
#: comparison by finding nothing on both sides at once.
_EXPECTED_BOLD_WHEN_ACTIVE = 6

#: The one that bolds and deliberately carries no strut, with the reason. Classified in
#: writing rather than silenced, since the assertion below is an equality and would otherwise
#: just be relaxed. A vertical list has no sideways neighbor to shove.
_BOLDS_WITHOUT_A_STRUT = {".filter-mi": "a vertical menu item, so nothing sits beside it"}

#: A selector carrying a chosen state. `.sel` and `.active` are both live spellings here.
_ACTIVE_STATE = re.compile(r"\.active\b|\.sel\b|\[aria-selected|\[data-active")
_CSS_RULE = re.compile(r"(?m)^([^{}/@]+?)\{([^{}]*)\}")
#: The leading class of a selector, which is the control the rule is about.
_LEAD_CLASS = re.compile(r"^\s*(\.[a-z0-9-]+)")


def _css_rules() -> list[tuple[str, int, str, str]]:
    """Every flat CSS rule under `styles/`, as (file, line, selector, body).

    Flat, so a rule nested in `@media` is read too: ``10-layout.css`` turns `.view-tab`'s
    strut back off inside one, and a walk that skipped media queries would not see it.
    """
    out: list[tuple[str, int, str, str]] = []
    for path in sorted(_STYLES.glob("*.css")):
        text = path.read_text(encoding="utf-8")
        for match in _CSS_RULE.finditer(text):
            line = text[: match.start()].count("\n") + 1
            out.append((path.name, line, " ".join(match.group(1).split()), match.group(2)))
    return out


def _lead_classes(selector: str) -> set[str]:
    """The control each comma-separated part of ``selector`` is about."""
    found = set()
    for part in selector.split(","):
        lead = _LEAD_CLASS.match(part)
        if lead:
            found.add(lead.group(1))
    return found


def _bolding_and_strutted() -> tuple[set[str], set[str]]:
    """(controls that bold when chosen, controls carrying a strut), by leading class."""
    bolding: set[str] = set()
    strutted: set[str] = set()
    for _, _, selector, body in _css_rules():
        if "font-weight" in body and _ACTIVE_STATE.search(selector):
            bolding |= _lead_classes(selector)
        # `content: none` is the phone bar turning the strut off, not a control carrying one.
        if "[data-label]" in selector and "::after" in selector and "content: none" not in body:
            strutted |= _lead_classes(selector)
    return bolding, strutted


#: The sentence in ``04-buttons.css`` that makes the claim. The matcher anchors on it rather
#: than on the comment block, and the block rather than the file, because both wider readings
#: are satisfied by prose: the file mentions `.seg2` and `.intent-band` in unrelated comments,
#: and the block's own closing paragraph names `.view-tab` while narrating the history, so
#: deleting a name from the list there would still leave the test green. Reading the claim
#: itself is the only scope where a name's presence means what the test says it means.
_STRUT_CLAIM_OPENER = "Applied to every control that bolds when active"


def _strut_comment() -> str:
    """The enumeration sentence, from its opener to the end of that paragraph."""
    text = _STRUT_ENUMERATION.read_text(encoding="utf-8")
    start = text.find(_STRUT_CLAIM_OPENER)
    assert start != -1, (
        f"{_STRUT_ENUMERATION.name} no longer contains the sentence enumerating the "
        f"bold-width strut ({_STRUT_CLAIM_OPENER!r}). Restore it or retarget this gate: "
        f"without it nothing reconciles the comment against the selectors"
    )
    end = text.find("\n\n", start)
    return text[start : end if end != -1 else len(text)]


def test_every_control_that_bolds_when_chosen_reserves_the_bold_width() -> None:
    """A control that bolds on selection carries the strut, or is classified as not needing it.

    Without one the label widens on click and shoves its neighbors sideways. The exemption is
    written out rather than the assertion relaxed, so a sixth control that quietly stops
    reserving its width fails here instead of being covered by a subset check.
    """
    bolding, strutted = _bolding_and_strutted()
    assert len(bolding) == _EXPECTED_BOLD_WHEN_ACTIVE, (
        f"{len(bolding)} controls bold when chosen, expected {_EXPECTED_BOLD_WHEN_ACTIVE}: "
        f"{sorted(bolding)}. A new one either gets a `[data-label]::after` strut or a line in "
        f"_BOLDS_WITHOUT_A_STRUT saying why it does not need one"
    )
    assert bolding - strutted == set(_BOLDS_WITHOUT_A_STRUT), (
        f"unstrutted: {sorted(bolding - strutted)}, exempt: {sorted(_BOLDS_WITHOUT_A_STRUT)}"
    )


def test_the_strut_comment_names_every_control_that_carries_one() -> None:
    """The enumeration in ``04-buttons.css`` and the selectors are one fact, checked both ways.

    `.view-tab`'s rule lives in ``02-masthead.css``, a different file from the one making the
    claim, so the author of either file could read their own copy and believe it complete.
    This checks both directions, because they fail differently: a strutted control missing
    from the sentence is drift that already happened, and a name in the sentence with no
    rule behind it is a strut someone deleted while leaving the claim standing.
    """
    _, strutted = _bolding_and_strutted()
    named = {f".{name}" for name in re.findall(r"`\.([a-z0-9-]+)`", _strut_comment())}

    missing = strutted - named
    assert not missing, (
        f"{_STRUT_ENUMERATION.name} enumerates the controls carrying the bold-width strut and "
        f"does not name {sorted(missing)}. Add them to the comment above "
        f"`.tab[data-label]::after`, or the next author reads a list that says it is complete"
    )
    claimed = named - set(_BOLDS_WITHOUT_A_STRUT)
    assert claimed <= strutted, (
        f"{_STRUT_ENUMERATION.name} names {sorted(claimed - strutted)} as carrying a strut, and "
        f"no `[data-label]::after` rule does"
    )


def test_the_css_walk_reads_the_forms_the_stylesheets_spell(tmp_path: Path) -> None:
    """The two assertions above are only as wide as this walk.

    Driven against the spellings `styles/` uses: a grouped selector, a rule nested in a media
    query, a state class other than `.active`, and against the one that must not count, the
    phone bar's `content: none`, which turns a strut off rather than declaring one. A walk
    that counted that would report `.view-tab` strutted on a build where it is not.
    """
    assert _lead_classes(".tab[data-label]::after, .seg[data-label]::after") == {".tab", ".seg"}
    assert _lead_classes(".view-tab.active:hover:not(:disabled)") == {".view-tab"}
    assert _lead_classes(".filter-mi.sel") == {".filter-mi"}
    assert _lead_classes("  .settings-tab[data-label]::after") == {".settings-tab"}

    scratch = tmp_path / "styles"
    scratch.mkdir()
    (scratch / "x.css").write_text(
        ".a.active {\n  font-weight: var(--weight-semi);\n}\n"
        "@media (max-width: 40rem) {\n"
        "  .a[data-label]::after {\n    content: none;\n  }\n}\n"
        ".b[data-label]::after {\n  content: attr(data-label);\n}\n"
    )
    global _STYLES
    real, _STYLES = _STYLES, scratch
    try:
        bolding, strutted = _bolding_and_strutted()
    finally:
        _STYLES = real
    assert bolding == {".a"}, bolding
    # `.a`'s only `[data-label]` rule is the media query switching it off, so it is not strutted.
    assert strutted == {".b"}, strutted


# ---------------------------------------------------------------------------
# A scan-sized ``IN`` is chunked
# ---------------------------------------------------------------------------

#: The membership operators SQLAlchemy spells a ``WHERE col IN (...)`` with. ``not_in`` and
#: its legacy ``notin_`` alias expand identically, one bound variable per element, so a ban
#: that read only ``in_`` would miss half the population it claims to cover.
_MEMBERSHIP_CALLS = frozenset({"in_", "not_in", "notin_"})

#: The third spelling, and the one that hides: a placeholder list built by hand and pasted
#: into the SQL, which is neither an ORM operator nor an ``expanding`` bindparam.
#: ``imdb_dataset.lookup`` does exactly this. A walk collecting only the first two would miss
#: it entirely: a form that never enters the walk is missing from the ban and from the count
#: alike.
#:
#: Read against string literals only, so the ``#:`` comments spelling ``IN (...)`` in prose
#: are not sites. Uppercase with a word boundary, so ``MIN(``, ``JOIN (`` and the rest do not
#: match.
_RAW_IN = re.compile(r"\bIN\s*\(")


class _Membership(NamedTuple):
    """What one function does with membership filters."""

    sites: int
    """How many it carries. Counted rather than flagged so a second filter added inside an
    already-classified function fails here too, instead of riding the first one's line."""
    chunked: bool
    """Whether its code reads ``KEY_CHUNK``. Not proof that the chunking is correct, it is
    what stops a line below claiming "chunked" about a function that does no chunking. Read
    off the syntax tree rather than the text, because the text includes the comment saying
    why the read is chunked, and a check that only reads the comment would prove nothing."""


class _MembershipWalk(ast.NodeVisitor):
    """Collects membership filters, remembering which ``def`` each one sits inside."""

    def __init__(self, rel: str, found: dict[str, _Membership]) -> None:
        self._rel = rel
        self._found = found
        self._stack: list[ast.AST] = []

    def _scope(self, node: ast.AST) -> None:
        self._stack.append(node)
        self.generic_visit(node)
        self._stack.pop()

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scope(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._scope(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scope(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        operator = isinstance(func, ast.Attribute) and func.attr in _MEMBERSHIP_CALLS
        expanding = (
            isinstance(func, ast.Name)
            and func.id == "bindparam"
            and any(kw.arg == "expanding" for kw in node.keywords)
        )
        if operator or expanding:
            self._record(node)
        self.generic_visit(node)

    def visit_Constant(self, node: ast.Constant) -> None:
        # Hand-written SQL, including the constant halves of an f-string. Recorded against the
        # innermost enclosing def, which is where the placeholder list is built.
        if isinstance(node.value, str) and _RAW_IN.search(node.value):
            self._record(node)
        self.generic_visit(node)

    def _record(self, node: ast.AST) -> None:
        names = [getattr(n, "name", "") for n in self._stack]
        key = f"{self._rel}::{'.'.join(names) or '<module>'}"
        enclosing = self._stack[-1] if self._stack else node
        prior = self._found.get(key)
        self._found[key] = _Membership(
            sites=(prior.sites if prior else 0) + 1,
            chunked=any(
                isinstance(inner, ast.Name) and inner.id == "KEY_CHUNK"
                for inner in ast.walk(enclosing)
            ),
        )


def _membership_sites(root: Path) -> dict[str, _Membership]:
    """Every ``IN``-shaped filter under ``root``, keyed by ``path::enclosing qualname``.

    Three spellings reach one SQL construct and all three are collected: the ORM operators
    above, ``bindparam(..., expanding=True)``, which is how the raw-SQL readers bind
    ``IN :keys``, and a hand-built placeholder list pasted into the SQL text. Keyed on the
    enclosing function rather than a line number, because line numbers move and a reviewer
    needs to know which read is being classified.
    """
    found: dict[str, _Membership] = {}
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(REPO).as_posix()
        _MembershipWalk(rel, found).visit(ast.parse(path.read_text(encoding="utf-8")))
    return found


#: Every membership filter in ``src/reaper``, and what bounds the list it expands. A line
#: starting ``chunked`` means the read loops on ``KEY_CHUNK``; one starting ``bounded`` says
#: what holds its input under SQLite's ceiling without chunking. Reconciled by hand, and by
#: site count, so a filter added beside a classified one cannot ride its line.
_MEMBERSHIP_INVENTORY: dict[str, tuple[int, str]] = {
    "src/reaper/api/review.py::list_candidates": (
        5,
        "bounded: four over the operator's hand overrides, one over the page (limit le=500)",
    ),
    "src/reaper/api/review.py::_group_rollups": (2, "chunked"),
    "src/reaper/api/review.py::_decided_keys": (2, "chunked"),
    "src/reaper/api/review.py::_group_out": (1, "bounded: the seasons of one show"),
    "src/reaper/api/runs.py::_run_outcomes": (
        1,
        "bounded: the fixed run_totals.TERMINAL_DELETE_KINDS set",
    ),
    "src/reaper/api/runs.py::get_run_outcomes": (1, "bounded: the page (limit le=500)"),
    "src/reaper/services/condemned.py::_reap_overridden_rows": (
        2,
        "bounded: the operator's reap overrides, one row per hand click",
    ),
    "src/reaper/services/condemned.py::overridden_lane_shifts": (
        2,
        "bounded: the operator's overrides, one row per hand click",
    ),
    "src/reaper/services/executor.py::Executor.execute": (1, "chunked"),
    "src/reaper/services/executor.py::Executor._rolling_30d_deletions": (
        1,
        "bounded: the fixed _TERMINAL_DELETE_KINDS set",
    ),
    "src/reaper/services/fairness.py::_evidence_index": (1, "chunked"),
    "src/reaper/services/fairness.py::_distinct_episodes": (1, "chunked"),
    "src/reaper/services/grace.py::grace_report": (1, "chunked"),
    "src/reaper/services/imdb_dataset.py::ImdbRatings.lookup": (1, "chunked"),
    "src/reaper/services/instances.py::arr_rows": (1, "bounded: two enum members"),
    "src/reaper/services/library_seen.py::record": (1, "chunked"),
    "src/reaper/services/library_seen.py::removed_by_reaper": (
        1,
        "bounded: the fixed _REMOVING_KINDS set",
    ),
    "src/reaper/services/retention.py::_doomed": (
        2,
        "bounded: both take a subquery, so nothing is bound at all",
    ),
    "src/reaper/services/retention.py::sweep_old_snapshots": (1, "bounded: SWEEP_BATCH ids"),
    "src/reaper/services/recycle_bins.py::read_bins": (
        1,
        "bounded: the Sonarr and Radarr instances one reap deletes from",
    ),
    "src/reaper/services/recycle_bins.py::still_off": (1, "bounded: the fixed OFF_STATES pair"),
    "src/reaper/services/rewatch.py::movie_rewatch_outcomes": (1, "chunked"),
    "src/reaper/services/rewatch.py::movie_rewatch_stats": (1, "chunked"),
    "src/reaper/services/rewatch.py::show_rewatch_outcomes": (1, "chunked"),
    "src/reaper/services/rewatch.py::show_rewatch_stats": (1, "chunked"),
    "src/reaper/services/run_totals.py::totals_query": (
        1,
        "bounded: the fixed TERMINAL_DELETE_KINDS set",
    ),
    "src/reaper/services/season_scan.py::season_watch_stats": (3, "chunked"),
    "src/reaper/services/snapshot.py::record_first_flagged_bulk": (1, "chunked"),
    "src/reaper/services/snapshot.py::_fold_merged_watch_stats": (1, "chunked"),
}


def test_every_scan_sized_in_clause_is_chunked_or_classified() -> None:
    """An expanding ``IN`` binds one variable per key and SQLite refuses a statement past its
    ceiling, so a filter over a library-sized set is a scan or a report that dies outright
    rather than one that runs slowly, with no error type distinct enough to be caught
    anywhere else.

    Reading the code is the only way to tell a scan-sized list from a two-element one, so
    this does not try to: it collects the three spellings the tree uses and requires each
    site to carry a written classification. A new site fails here, since nothing else would
    make anyone look at it. A fourth spelling would be missing from this walk and from its
    counts alike, which is why the walk is driven against each form in the test below rather
    than trusted.
    """
    found = _membership_sites(SRC)

    missing = sorted(set(found) - set(_MEMBERSHIP_INVENTORY))
    assert not missing, (
        "membership filters with no classification:\n"
        + "\n".join(missing)
        + "\n\nChunk the read on `db.KEY_CHUNK` if its list is scan-sized, then add a line to "
        "_MEMBERSHIP_INVENTORY saying which it is (rule 94)."
    )
    gone = sorted(set(_MEMBERSHIP_INVENTORY) - set(found))
    assert not gone, (
        "_MEMBERSHIP_INVENTORY classifies filters that no longer exist, so the list is "
        "vouching for reads nobody can find:\n" + "\n".join(gone)
    )
    counts = {
        key: (found[key].sites, expected)
        for key, (expected, _why) in _MEMBERSHIP_INVENTORY.items()
        if found[key].sites != expected
    }
    assert not counts, (
        "these functions gained or lost a membership filter; re-read the classification "
        f"before moving the count (found, classified): {counts}"
    )
    unchunked = sorted(
        key
        for key, (_n, why) in _MEMBERSHIP_INVENTORY.items()
        if why.startswith("chunked") and not found[key].chunked
    )
    assert not unchunked, (
        "classified as chunked, but the function never names KEY_CHUNK:\n" + "\n".join(unchunked)
    )


def test_the_membership_walk_reads_the_forms_the_tree_spells(tmp_path: Path) -> None:
    """The guard above is only as wide as this walk.

    Driven against every spelling ``src/`` uses: the three ORM operators, a raw-SQL
    ``expanding`` bindparam, a hand-built placeholder list inside an f-string, several filters
    in one function, a method inside a class, and against the three that must not count: a
    plain ``bindparam`` binds one value and cannot overflow anything, an unrelated method whose
    name merely ends in the same letters is not a membership filter, and neither is SQL naming
    a function that happens to end in those two letters.

    The chunked flag is driven both ways too, and the negative case is the one that matters:
    ``one`` carries ``KEY_CHUNK`` in a comment and nowhere in its code, which is exactly what
    a chunking loop deleted from under its own explanatory comment looks like.
    """
    scratch = tmp_path / "src" / "reaper"
    scratch.mkdir(parents=True)
    (scratch / "m.py").write_text(
        "def one():\n"
        "    # chunked on KEY_CHUNK, says the comment nothing here implements\n"
        "    return T.a.in_(keys), T.b.not_in(keys), T.c.notin_(keys)\n"
        "def two():\n"
        "    return text('x IN :k').bindparams(bindparam('k', expanding=True))\n"
        "def three():\n"
        "    q = 'SELECT MIN(x) FROM t JOIN (SELECT 1) u'\n"
        "    return text('x = :k').bindparams(bindparam('k')), obj.join_(keys), q\n"
        "class C:\n"
        "    def four(self):\n"
        "        for chunk in batched(keys, KEY_CHUNK):\n"
        "            yield T.a.in_(chunk)\n"
        "    def five(self):\n"
        "        marks = ', '.join(f':id{i}' for i in range(len(keys)))\n"
        "        return text(f'SELECT 1 FROM t WHERE k IN ({marks})')\n",
        encoding="utf-8",
    )
    global REPO
    real, REPO = REPO, tmp_path
    try:
        found = _membership_sites(scratch)
    finally:
        REPO = real

    assert set(found) == {
        "src/reaper/m.py::one",
        "src/reaper/m.py::two",
        "src/reaper/m.py::C.four",
        "src/reaper/m.py::C.five",
    }, found
    assert found["src/reaper/m.py::one"].sites == 3
    assert not found["src/reaper/m.py::one"].chunked
    assert found["src/reaper/m.py::C.four"].chunked
    # The placeholder list is attributed to the innermost def that builds it, not to its class.
    assert found["src/reaper/m.py::C.five"].sites == 1


#: Every argument a Sonarr or Radarr client must be handed, beyond the URL and the key.
#: Omitting ``api_path_prefix`` or ``verify`` is not a crash: the client falls back to its own
#: default, ``/api/v3`` for the path and ``True`` for TLS. Both are the *narrow* direction, so
#: the failure is a scan that reads nothing or a Test Connection that validates a path the
#: scan will never send to, never a wider deletion. ``safety`` is the one that crashes, being
#: keyword-only and required, so this gate can only ever report on the other two.
_ARR_CONSTRUCTION_ARGS = frozenset({"safety", "verify", "api_path_prefix"})

#: The two classes the argument set above belongs to.
_ARR_CLIENTS = ("RadarrClient", "SonarrClient")

#: Reconciled by hand against the tree, so a site that leaves the walk is noticed rather
#: than silently dropping out of the assertion below. Six, which is three functions building
#: two classes each: ``scan_runner.build_sources``, ``scan_runner.build_reap_gateway``, and
#: ``instances._client``.
_EXPECTED_ARR_CONSTRUCTIONS = 6


def _client_construction_sites(root: Path, names: tuple[str, ...]) -> dict[str, set[str]]:
    """Every ``<name>(...)`` call under ``src/`` for the given client classes, by address.

    Two gates read this, the *arr one below and a TLS one elsewhere. Reads the call node and
    inspects its keywords, rather than anchoring on the text after the paren, since most
    sites wrap across several lines and some are a single line, so a line-oriented matcher
    would read one spelling and miss the rest. A ``**kwargs`` splat would defeat this, and
    none exists today; if one arrives it is recorded as passing nothing, and the caller's
    membership assertion names it.
    """
    found: dict[str, set[str]] = {}
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id not in names:
                continue
            rel = path.relative_to(REPO).as_posix()
            found[f"{rel}:{node.lineno} {node.func.id}"] = {
                kw.arg for kw in node.keywords if kw.arg is not None
            }
    return found


def test_every_arr_client_is_built_with_the_same_arguments() -> None:
    """The scan, the reap gateway and Test Connection each build these three ways.

    If ``api_path_prefix`` reached only two of the three, a green connection test would
    vouch for a path the scan does not actually use. ``instances._client`` carries a note
    about this. Nothing binds a fourth site written by someone who never read that note,
    which is what this test does instead: a shared constructor would only bind the sites
    that call it.
    """
    sites = _client_construction_sites(SRC, _ARR_CLIENTS)
    assert len(sites) == _EXPECTED_ARR_CONSTRUCTIONS, (
        f"expected {_EXPECTED_ARR_CONSTRUCTIONS} *arr client constructions under src/, walked "
        f"{len(sites)}: {sorted(sites)}. A new one is fine and must pass "
        f"{sorted(_ARR_CONSTRUCTION_ARGS)}; bump the number here. The archived simplification "
        "plan states this population too, and its copy stays at what it measured."
    )
    missing = {
        site: sorted(_ARR_CONSTRUCTION_ARGS - args)
        for site, args in sites.items()
        if not args.issuperset(_ARR_CONSTRUCTION_ARGS)
    }
    assert not missing, (
        f"these *arr clients are built without every argument the others pass: {missing}. "
        "An omitted one falls back to the client's default rather than the operator's stored "
        "value, so the scan and the connection test stop agreeing about what they reached."
    )


def test_the_arr_construction_walk_reads_every_spelling_the_tree_uses(tmp_path: Path) -> None:
    """A guard that scans source is bounded by the syntax it parses.

    The tree spells these two ways: one call per line, and one wrapped across five, and a
    matcher anchored on the text after the paren would read the first and miss the second.
    This drives both, plus the form that must not be collected under any name set: a
    same-named method call, ``self.RadarrClient(...)`` being an Attribute rather than a Name.
    The ``**kwargs`` splat is the one shape that defeats the argument check rather than the
    walk, so it is collected as passing nothing and the membership assertion is what names it.

    The ``TautulliClient`` call is collected by the TLS name set and not by the *arr one, off
    one scratch file read twice. A matcher serving two populations is proven in both.
    """
    scratch = tmp_path / "src" / "reaper"
    scratch.mkdir(parents=True)
    (scratch / "m.py").write_text(
        "def flat():\n"
        "    return RadarrClient(u, k, safety=s, verify=v, api_path_prefix=p)\n"
        "def wrapped():\n"
        "    return SonarrClient(\n"
        "        u,\n"
        "        k,\n"
        "        safety=s,\n"
        "        api_path_prefix=p,\n"
        "        verify=v,\n"
        "    )\n"
        "def splatted():\n"
        "    return RadarrClient(u, k, **kwargs)\n"
        "def not_a_construction(self):\n"
        "    return self.RadarrClient(u, k), TautulliClient(u, k, safety=s, verify=v)\n",
        encoding="utf-8",
    )
    global REPO
    real, REPO = REPO, tmp_path
    try:
        found = _client_construction_sites(scratch, _ARR_CLIENTS)
        wider = _client_construction_sites(scratch, _TLS_CLIENTS)
    finally:
        REPO = real

    assert set(found) == {
        "src/reaper/m.py:2 RadarrClient",
        "src/reaper/m.py:4 SonarrClient",
        "src/reaper/m.py:12 RadarrClient",
    }, found
    assert found["src/reaper/m.py:2 RadarrClient"].issuperset(_ARR_CONSTRUCTION_ARGS)
    assert found["src/reaper/m.py:4 SonarrClient"].issuperset(_ARR_CONSTRUCTION_ARGS)
    assert found["src/reaper/m.py:12 RadarrClient"] == set()

    # The same matcher under the wider name set. The Tautulli call the *arr walk must not
    # collect is one this one must, and the attribute form stays out of both.
    assert set(wider) == set(found) | {"src/reaper/m.py:14 TautulliClient"}, wider
    assert wider["src/reaper/m.py:14 TautulliClient"] == {"safety", "verify"}


#: What every client built from an address the operator typed must be handed. ``safety`` is
#: the transport guard's state, keyword-only and required (``BaseClient.__init__``,
#: ``PlexClient.__init__``), so omitting it raises ``TypeError`` and this gate never sees it.
#: ``verify`` is that instance's TLS switch and falls back to ``True``, so dropping it costs
#: agreement rather than safety. An operator whose server sits behind a self-signed
#: certificate gets one surface that cannot reach it while every other surface can, and
#: nothing announces the difference.
_TLS_CLIENT_ARGS = frozenset({"safety", "verify"})

#: Every class in ``clients/`` that is constructed against an address the operator stored.
#: This list is the walk's real bound and no count can cover it, since a class the matcher
#: never names contributes zero sites and the number below never moves. So the four classes
#: that also declare ``verify`` are excluded in writing rather than by omission:
#:
#: * ``PlexTvClient`` reaches plex.tv, an address nobody configured, and declares no
#:   ``verify`` at all.
#: * ``GuardedSession`` is the transport plexapi rides, built inside ``PlexClient`` from the
#:   ``verify`` that client was already handed.
#: * ``BaseClient`` and ``ArrClient`` are base classes with no direct construction anywhere.
#:
#: ``_ProbeClient`` IS in: it probes one advertised address of the operator's own server, and
#: both callers thread that server's stored switch into it.
_TLS_CLIENTS = (
    "PlexClient",
    "RadarrClient",
    "SeerrClient",
    "SonarrClient",
    "TautulliClient",
    "_ProbeClient",
)

#: Reconciled by hand against the tree, so a site that leaves the walk is noticed rather than
#: silently dropping out of the assertion. Twenty-one: six ``PlexClient``, five
#: ``TautulliClient``, three ``SeerrClient``, one ``_ProbeClient``, and the six ``*arr`` the
#: gate above counts separately.
_EXPECTED_TLS_CONSTRUCTIONS = 21


def test_every_client_carries_the_operators_own_tls_setting() -> None:
    """Every ``PlexClient`` construction, and every sibling built against a stored address.

    Every client built against an address the operator stored gets the same treatment,
    widened from the *arr-specific gate above: the *arr gate stays separate because it
    requires a third argument these do not have.

    Two spellings are out of reach rather than covered: the walk matches an ``ast.Name``, so
    ``some_module.PlexClient(...)`` and ``from … import PlexClient as PC`` are invisible to
    it. Neither is in the tree today, and the count above cannot see one arriving because a
    site the walk never collected is missing from both halves. Reading the whole call is
    what the shared walk already does; resolving a local alias per file is what
    ``_pending_pin_construction_sites`` does already.

    The ceiling on the check itself: it reads that ``verify`` was passed, not what was
    passed. ``verify=True`` written by hand would satisfy it and mean the opposite. Every
    site passes a stored value today, and a literal there is a code review's job.
    """
    sites = _client_construction_sites(SRC, _TLS_CLIENTS)
    assert len(sites) == _EXPECTED_TLS_CONSTRUCTIONS, (
        f"expected {_EXPECTED_TLS_CONSTRUCTIONS} client constructions under src/ for "
        f"{sorted(_TLS_CLIENTS)}, walked {len(sites)}: {sorted(sites)}. A new one is fine and "
        f"must pass {sorted(_TLS_CLIENT_ARGS)}; bump the number here. The archived "
        "simplification plan states this population too, and its copy stays at what it "
        "measured. "
        "A new client CLASS built against a stored address belongs in _TLS_CLIENTS, or the "
        "walk cannot see any of its sites and this count cannot tell you."
    )
    missing = {
        site: sorted(_TLS_CLIENT_ARGS - args)
        for site, args in sites.items()
        if not args.issuperset(_TLS_CLIENT_ARGS)
    }
    assert not missing, (
        f"these clients are built without passing the operator's stored TLS setting: {missing}. "
        "`verify` then falls back to True, so a server the operator excused from certificate "
        "checks becomes unreachable from this one surface and reachable from every other."
    )


#: The one place a pending plex.tv PIN is written, ``plex_link.start_pin``.
#:
#: Writing only through ``start_pin`` guarantees two things a hand-written row would skip:
#: the expiry sweep, which is the only thing bounding the table, and a ``purpose``, which is
#: the fence between an open sign-in route and an admin-only link route, so a row created
#: without one is a row either poller might spend. A docstring saying "go through
#: ``start_pin``" binds nobody who has not read it, which is what this counts instead.
#:
#: Spellings the walk reads, each one driven in
#: ``test_the_pending_pin_walk_reads_every_spelling``: the bare name; the
#: ``models.PendingPlexLogin(...)`` attribute form; a local alias, because
#: ``from … import X as Y`` is live idiom here and not a hypothetical
#: (``services/list_rules.py`` imports ``Policy as PolicyModel``); and the Core
#: ``insert(PendingPlexLogin)``, which is a write with no construction in it at all.
#: What it cannot read: a name reached through ``getattr``. Nothing in ``src/`` addresses a
#: model that way, and a walk that tried would be matching strings.
_PENDING_PIN_CONSTRUCTION_SITE = "src/reaper/services/plex_link.py"


def _names_the_pending_model(node: ast.expr, local_names: set[str]) -> bool:
    """Is this expression the model itself, bare, aliased, or attribute-qualified?"""
    if isinstance(node, ast.Name):
        return node.id in local_names
    if isinstance(node, ast.Attribute):
        return node.attr == "PendingPlexLogin"
    return False


def _pending_pin_construction_sites(root: Path) -> set[str]:
    """Every write of a ``PendingPlexLogin`` row under ``src/``, by address.

    Resolves the model's local names per file from that file's own ``ImportFrom`` nodes,
    rather than matching the class's own spelling: anchoring on the spelling would read the
    site that already complies and go blind to an aliased one, which is the form a second
    site is most likely to arrive in. The constant above lists every spelling this accepts
    and the one it does not.
    """
    found: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        local_names = {"PendingPlexLogin"}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                local_names.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name == "PendingPlexLogin"
                )
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            verb = node.func
            # Constructing the model, or naming it as the target of a Core insert.
            # `select(PendingPlexLogin)` is the same AST shape as the second and is a
            # read, so the verb is what separates them.
            writes_a_row = _names_the_pending_model(verb, local_names) or (
                isinstance(verb, ast.Name | ast.Attribute)
                and (verb.id if isinstance(verb, ast.Name) else verb.attr) == "insert"
                and bool(node.args)
                and _names_the_pending_model(node.args[0], local_names)
            )
            if writes_a_row:
                found.add(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    return found


def test_a_pending_plex_pin_is_written_in_exactly_one_place() -> None:
    sites = _pending_pin_construction_sites(SRC)
    assert len(sites) == 1 and next(iter(sites)).startswith(_PENDING_PIN_CONSTRUCTION_SITE), (
        f"expected one PendingPlexLogin write, in {_PENDING_PIN_CONSTRUCTION_SITE}, "
        f"walked {sorted(sites)}. A new plex.tv PIN flow calls plex_link.start_pin with its "
        "own purpose rather than inserting a row: start_pin is what sweeps expired pendings "
        "and what sets the TTL, and a hand-written row gets neither."
    )


def test_the_pending_pin_ttl_outlives_the_browsers_poll() -> None:
    """``PIN_TTL`` is a producer bound whose consumer is in the other language.

    The row `start_pin` writes has to outlive the window the browser polls for, or it
    expires under an operator who is still on plex.tv and the sign-in fails for a reason
    nothing reports. The two numbers are declared in two separate languages, and nothing but
    this test reads both. ``PlexTvClient.PIN_TIMEOUT`` is a different bound: it governs
    ``wait_for_pin``, whose only caller is the CLI ``link``, and that path writes no pending
    row.
    """
    source = (REPO / "frontend" / "src" / "components" / "PlexPin.tsx").read_text()
    match = re.search(r"^const DEADLINE_MS = (.+);$", source, re.MULTILINE)
    assert match, (
        "DEADLINE_MS is gone from frontend/src/components/PlexPin.tsx, or is no longer a "
        "top-level const. It is the window services/plex_link.py's PIN_TTL is sized "
        "against; re-point both this matcher and that comment at whatever replaced it."
    )
    # `5 * 60 * 1000`, an arithmetic literal rather than a number, so it is evaluated
    # rather than parsed: `int()` reads the current spelling and nothing else.
    deadline = timedelta(milliseconds=eval(match.group(1), {"__builtins__": {}}))  # noqa: S307

    assert deadline <= plex_link.PIN_TTL, (
        f"services/plex_link.py's PIN_TTL is {plex_link.PIN_TTL}, shorter than the "
        f"{deadline} PlexPin.tsx polls for, so a pending PIN expires while the browser is "
        "still asking about it. Raise PIN_TTL, or lower DEADLINE_MS."
    )


def test_the_pending_pin_walk_reads_every_spelling(tmp_path: Path) -> None:
    """Proven against the forms the tree does not use today, since those are the ones a
    second site arrives in, and against the reads it must not collect.

    The aliased form is the one that matters: matching only the class's own spelling would
    let `from reaper.db.models import PendingPlexLogin as Pending` walk straight past a
    write while the gate stayed green.
    """
    scratch = tmp_path / "src" / "reaper"
    scratch.mkdir(parents=True)
    (scratch / "m.py").write_text(
        "from reaper.db.models import AuthSession, PendingPlexLogin\n"
        "def bare():\n"
        "    session.add(PendingPlexLogin(pin_id=1, purpose='login'))\n"
        "def qualified():\n"
        "    session.add(\n"
        "        models.PendingPlexLogin(\n"
        "            pin_id=2,\n"
        "            purpose='link',\n"
        "        )\n"
        "    )\n"
        "def core_insert():\n"
        "    return insert(PendingPlexLogin).values(pin_id=3, purpose='login')\n"
        "def reads_are_not_writes():\n"
        "    return select(PendingPlexLogin), delete(PendingPlexLogin)\n"
        "def a_different_model_is_not_this_one():\n"
        "    return AuthSession(token_hash=h)\n",
        encoding="utf-8",
    )
    (scratch / "aliased.py").write_text(
        "from reaper.db.models import PendingPlexLogin as Pending\n"
        "def sneaks_one_in():\n"
        "    session.add(Pending(pin_id=4, purpose='login'))\n",
        encoding="utf-8",
    )
    # A local named `Pending` that is not this model: the alias set is per file, so the
    # name is only privileged in the file that imported the model under it.
    (scratch / "other.py").write_text(
        "from somewhere.other import Pending\ndef unrelated():\n    return Pending(whatever=1)\n",
        encoding="utf-8",
    )
    global REPO
    real, REPO = REPO, tmp_path
    try:
        found = _pending_pin_construction_sites(scratch)
    finally:
        REPO = real

    assert found == {
        "src/reaper/m.py:3",
        "src/reaper/m.py:6",
        "src/reaper/m.py:12",
        "src/reaper/aliased.py:3",
    }, found


#: The six configuration values ``snapshot.scan`` holds once per media type and hands to
#: ``_judge_item``. Movies are judged under the movie policy and seasons under the TV one:
#: separate keep rules, separate gates, separate condemn threshold, separate scoring window.
#: The scan holds all twelve as locals differing only by a ``movie_`` / ``tv_`` prefix. Four
#: are its own parameters (``movie_policy``, ``movie_gates``, and the TV pair); the other
#: eight it derives from those.
_LANE_ARGUMENTS = frozenset(
    {"gates", "signals", "custom_condemn", "keeps", "policy", "window_days"}
)

#: The prefix on each lane's locals, and the discriminator the walk below reads.
_LANES = frozenset({"movie", "tv"})

#: Reconciled by hand against the tree, so a call that leaves the walk is noticed rather than
#: dropping out of the assertions below. Two: the movie loop and the season loop, both in
#: ``services/snapshot.py``.
_EXPECTED_JUDGE_ITEM_CALLS = 2


def _judge_item_lane_arguments(root: Path) -> dict[str, dict[str, str]]:
    """Every ``_judge_item(...)`` call under ``src/``, and the lane locals it passes.

    Reads the call node's keywords rather than the text after the paren, since both sites
    wrap across many lines, so a line-oriented matcher would read one keyword per attempt. A
    bare ``_judge_item(...)`` and a qualified ``snapshot._judge_item(...)`` are both
    collected, since the count below is what notices a site leaving the walk, and a
    qualified call would otherwise take a third site out of both halves.

    Only a bare ``Name`` whose first segment is a lane counts as a lane local, so an
    attribute, a call result, or an unprefixed name is absent from the mapping and the
    keyword-set assertion below is what names it. A ``**kwargs`` splat passes nothing.
    """
    found: dict[str, dict[str, str]] = {}
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            called = node.func
            name = called.id if isinstance(called, ast.Name) else getattr(called, "attr", "")
            if name != "_judge_item":
                continue
            rel = path.relative_to(REPO).as_posix()
            found[f"{rel}:{node.lineno}:{node.col_offset}"] = {
                kw.arg: kw.value.id
                for kw in node.keywords
                if kw.arg is not None
                and isinstance(kw.value, ast.Name)
                and kw.value.id.split("_")[0] in _LANES
            }
    return found


def test_a_judged_item_is_never_handed_the_other_lanes_policy() -> None:
    """The movie loop cannot reach a TV local, and the season loop cannot reach a movie one.

    Crossing ``custom_condemn``, ``keeps``, or ``policy`` at the movie call site is caught by
    nothing else in the suite: the keep rules a movie is judged against, and the threshold it
    is condemned at, could both come from the TV policy with nothing else saying a word.
    ``gates``, ``signals``, and ``window_days`` are the three ``test_scan_pipeline.py``
    already catches.

    This is the gate rather than a lane carrier: a carrier binds the sites that adopt it, and
    ``services/snapshot.py`` is the deletion path.
    """
    sites = _judge_item_lane_arguments(SRC)
    assert len(sites) == _EXPECTED_JUDGE_ITEM_CALLS, (
        f"expected {_EXPECTED_JUDGE_ITEM_CALLS} `_judge_item` calls under src/, walked "
        f"{len(sites)}: {sorted(sites)}. A new one is fine and must pass every argument in "
        f"{sorted(_LANE_ARGUMENTS)} off one lane's locals; bump the number here. The archived "
        "simplification plan states this population too, and its copy stays at what it measured."
    )
    lanes: dict[str, str] = {}
    for site, args in sorted(sites.items()):
        assert set(args).issuperset(_LANE_ARGUMENTS), (
            f"{site} does not pass {sorted(_LANE_ARGUMENTS - set(args))} as a bare `movie_*` / "
            "`tv_*` local. Each lane argument reaches `_judge_item` that way so that crossing "
            "one is visible here; computing it inline at the call site hides which lane it came "
            "from. A seventh per-lane value is fine and is checked by the same walk."
        )
        prefixes = {local.split("_")[0] for local in args.values()}
        assert len(prefixes) == 1, (
            f"{site} judges an item against both lanes at once: {sorted(args.items())}. Movies "
            "are judged under the movie policy and seasons under the TV one, so a crossed "
            "argument applies the wrong keep rules, gates or condemn threshold to every item in "
            "that loop."
        )
        lanes[site] = prefixes.pop()
    assert set(lanes.values()) == _LANES, (
        f"the `_judge_item` calls do not cover both lanes: {lanes}. One loop judges movies and "
        "the other seasons, so pointing them at one lane silences the check above instead of "
        "fixing the cross it caught."
    )


def test_the_lane_walk_reads_every_spelling_the_tree_uses(tmp_path: Path) -> None:
    """A guard that scans source is bounded by the syntax it parses.

    Drives the wrapped form the tree actually spells, the flat one it does not, and the two
    qualified spellings a third site could arrive in. Plus the four shapes that must not be
    collected as a lane local: an attribute, a call result, an unprefixed name, and a
    ``**kwargs`` splat. Each of those leaves the keyword out of the mapping, which is what makes
    the keyword-set assertion the thing that names it rather than the walk quietly losing it.
    """
    scratch = tmp_path / "src" / "reaper"
    scratch.mkdir(parents=True)
    (scratch / "m.py").write_text(
        "def movie_lane():\n"
        "    return _judge_item(\n"
        "        session,\n"
        "        gates=movie_gates,\n"
        "        signals=movie_signals,\n"
        "        custom_condemn=movie_custom,\n"
        "        keeps=movie_keeps,\n"
        "        policy=movie_policy,\n"
        "        window_days=movie_window,\n"
        "    )\n"
        "def season_lane():\n"
        "    return _judge_item(session, gates=tv_gates, signals=tv_signals, "
        "custom_condemn=tv_custom, keeps=tv_keeps, policy=tv_policy, window_days=tv_window)\n"
        "def crossed():\n"
        "    return _judge_item(session, gates=movie_gates, keeps=tv_keeps)\n"
        "def indirect():\n"
        "    return _judge_item(\n"
        "        session,\n"
        "        gates=self.movie_gates,\n"
        "        signals=_signals(movie_policy),\n"
        "        keeps=keeps,\n"
        "        **rest,\n"
        "    )\n"
        "def qualified(self):\n"
        "    snapshot._judge_item(session, keeps=movie_keeps)\n"
        "    return self._judge_item(session, keeps=tv_keeps)\n",
        encoding="utf-8",
    )
    global REPO
    real, REPO = REPO, tmp_path
    try:
        found = _judge_item_lane_arguments(scratch)
    finally:
        REPO = real

    assert set(found) == {
        "src/reaper/m.py:2:11",
        "src/reaper/m.py:12:11",
        "src/reaper/m.py:14:11",
        "src/reaper/m.py:16:11",
        "src/reaper/m.py:24:4",
        "src/reaper/m.py:25:11",
    }, found
    assert set(found["src/reaper/m.py:2:11"]) == _LANE_ARGUMENTS
    assert set(found["src/reaper/m.py:12:11"]) == _LANE_ARGUMENTS
    assert {v.split("_")[0] for v in found["src/reaper/m.py:2:11"].values()} == {"movie"}
    assert {v.split("_")[0] for v in found["src/reaper/m.py:12:11"].values()} == {"tv"}
    # The cross the gate exists for: one call, both prefixes.
    assert {v.split("_")[0] for v in found["src/reaper/m.py:14:11"].values()} == {"movie", "tv"}
    # None of the four indirect spellings is read as a lane local.
    assert found["src/reaper/m.py:16:11"] == {}
    # A qualified call is a call site, whichever way it is qualified.
    assert found["src/reaper/m.py:24:4"] == {"keeps": "movie_keeps"}
    assert found["src/reaper/m.py:25:11"] == {"keeps": "tv_keeps"}


# --- every Display field the source record carries reaches its lane's pack ----------------

#: The record each hand-written ``Display(...)`` pack unpacks, which is also its lane: the
#: movie loop reads a ``RawItem`` and the season loop a ``SeasonJudgment``. Taken off the
#: call's own value expressions rather than off the enclosing function, so a third pack in
#: another function is read by the same walk.
_DISPLAY_PACK_SOURCES: dict[str, type] = {"item": RawItem, "judgment": SeasonJudgment}

#: The fields one pack leaves at the ``None`` default, and why. Hand-written rather than
#: derived: a derivation that allows a pack to skip any field its source record does not
#: declare by name would read the movie pack's missing ``ratings_json`` as permitted, because
#: the movie lane builds that value out of ``item.plex_ratings`` and the dataset rather than
#: copying a same-named field. Deleting it would go undetected while deleting the season's
#: would not, and it blanks the ratings row for the whole movie lane (``api/review.py``'s
#: ``_ratings_out``). A derivation that reads a name cannot see a value assembled from other
#: fields, so the classification is written out here, and adding a member is an author saying
#: in the diff why one lane cannot answer.
_DISPLAY_LANE_EXCEPTIONS: dict[str, str] = {
    "group_key": "a movie is not part of a show, so it joins no group",
    "group_title": "same, and the queue draws a movie under its own title",
    "title_slug": "Sonarr's series slug; Radarr's deep link keys on the tmdb id",
    "video_resolution": "a season spans episodes, so it has no single resolution",
}

#: Reconciled by hand against the tree. Three ``Display(...)`` calls under ``src/``: the two
#: packs, plus the ``_NO_DISPLAY`` singleton, which sets nothing and is the "no display
#: fields" default.
_EXPECTED_DISPLAY_CALLS = 3


def _display_pack_sites(root: Path) -> dict[str, tuple[frozenset[str], frozenset[str]]]:
    """Every ``Display(...)`` call under ``src/``: the fields it sets, and the source records
    its values read off.

    Reads the call node rather than the text after the paren, because both packs wrap across
    many lines. The source base comes from every ``Name`` anywhere inside a keyword's value,
    not just a bare ``item.year``: the movie pack reaches ``item`` through
    ``item.imdb_id or item.plex_imdb_id`` and through the arguments of
    ``build_ratings_json(...)``, and a base-of-the-attribute matcher would read neither. A
    keyword whose value names no source at all (``tvdb_id=None``) contributes no base and is
    still counted as set: an explicit ``None`` is an author saying the field does not apply.

    Two spellings this cannot see, written down rather than guessed at: a pack built by
    ``dataclasses.replace(_NO_DISPLAY, …)``, and one calling ``Display`` through an aliased
    import. Neither is in the tree, and the count below cannot cover either, because a site
    that never entered the walk was never in the number. A positional argument and a
    ``**splat`` are covered, both by leaving the field out of ``keywords``.
    """
    found: dict[str, tuple[frozenset[str], frozenset[str]]] = {}
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            called = node.func
            name = called.id if isinstance(called, ast.Name) else getattr(called, "attr", "")
            if name != "Display":
                continue
            keywords = frozenset(kw.arg for kw in node.keywords if kw.arg is not None)
            bases = frozenset(
                inner.id
                for kw in node.keywords
                for inner in ast.walk(kw.value)
                if isinstance(inner, ast.Name) and inner.id in _DISPLAY_PACK_SOURCES
            )
            rel = path.relative_to(REPO).as_posix()
            found[f"{rel}:{node.lineno}:{node.col_offset}"] = (keywords, bases)
    return found


def test_every_display_field_the_source_carries_reaches_its_lanes_pack() -> None:
    """A field added to ``Display`` and packed on one lane only is silent today.

    Every field defaults to ``None``, so an omission raises nothing and mypy sees nothing:
    the movie pack and the season pack are two hand-written mirrors of one dataclass. Some
    fields do more than draw a queue row: ``tmdb_id``, ``imdb_id``, and ``tvdb_id`` are what
    ``services/fairness.py`` joins a request to its candidate on, and ``title_slug`` builds
    the Sonarr link, so a field of that kind, forgotten on one lane, drops that join for that
    lane rather than just blanking a column.

    Every field is set at both packs unless ``_DISPLAY_LANE_EXCEPTIONS`` names it. That list
    is hand-written on purpose: see the constant for why a derivation cannot replace it.
    """
    declared = frozenset(f.name for f in dataclasses.fields(Display))
    stale = sorted(set(_DISPLAY_LANE_EXCEPTIONS) - declared)
    assert not stale, (
        f"_DISPLAY_LANE_EXCEPTIONS names {stale}, which `Display` no longer declares. An "
        "exception outliving its field excuses nothing and reads as a live classification."
    )

    sites = _display_pack_sites(SRC)
    assert len(sites) == _EXPECTED_DISPLAY_CALLS, (
        f"expected {_EXPECTED_DISPLAY_CALLS} `Display(...)` calls under src/, walked "
        f"{len(sites)}: {sorted(sites)}. A new pack is fine and must set every field not in "
        "_DISPLAY_LANE_EXCEPTIONS; bump the number here."
    )

    empty = sorted(site for site, (keywords, _) in sites.items() if not keywords)
    assert len(empty) == 1, (
        f"expected exactly one `Display()` setting nothing, the `_NO_DISPLAY` singleton, "
        f"found {empty}. A pack that lost all its keywords would otherwise read as that "
        "singleton and leave this gate green."
    )

    packs = {site: value for site, value in sites.items() if value[0]}
    for site, (keywords, bases) in sorted(packs.items()):
        assert len(bases) == 1, (
            f"{site} packs a Display off {sorted(bases) or 'no known record'}; expected "
            f"exactly one of {sorted(_DISPLAY_PACK_SOURCES)}. Which record a pack unpacks is "
            "its lane, and a pack reading two of them, or none, has no lane to check."
        )
        forgotten = declared - keywords - set(_DISPLAY_LANE_EXCEPTIONS)
        assert not forgotten, (
            f"{site} leaves {sorted(forgotten)} at the None default. Every field defaults to "
            "None, so the other lane's pack setting it is the only sign anything is missing. "
            "Set it, or add it to _DISPLAY_LANE_EXCEPTIONS with the reason its lane cannot."
        )

    unused = sorted(
        field
        for field in _DISPLAY_LANE_EXCEPTIONS
        if all(field in keywords for keywords, _ in packs.values())
    )
    assert not unused, (
        f"_DISPLAY_LANE_EXCEPTIONS excuses {unused}, which both packs now set. An excuse no "
        "pack uses is the next lane-specific field's free pass."
    )

    assert {next(iter(bases)) for _, bases in packs.values()} == set(_DISPLAY_PACK_SOURCES), (
        f"the Display packs do not cover both lanes: {sorted(packs)}. One packs a movie and "
        "the other a season, so pointing them at one record silences the check above."
    )


#: Where the built-in accent is spelled outside the Python declaration that owns it, and what
#: shape each copy takes. The stylesheet carries it once per theme block, the two operator
#: sentences carry it inside a sentence, and `accent.ts` carries it as an export the brand
#: modules import. `website/src/css/custom.css` is deliberately absent: its `--rp-accent` is
#: already compared against the app's token by `test_the_site_palette_matches_the_app_palette`,
#: and a second check of the same pair would fail twice for one edit.
_ACCENT_DEFAULT_COPIES: dict[str, int] = {
    # The Python-side refusal sentence lives in the catalog module:
    # `refusal.MESSAGES["error.settings.accent_color_invalid"]`, not inline in the route.
    "src/reaper/refusal.py": 1,
    "frontend/src/accent.ts": 1,
    # One client-side validation message (general.accent.error) names the color; the
    # savebar's own copy of it (general.savebar.accentBlocked) reads the same catalog key, so
    # it does not add a second count. The other copy is the same server refusal above
    # (`error.settings.accent_color_invalid`), also reachable from ui.json, so a client
    # bypassing the local check (an API client, a race) still names the color rather than
    # reading a raw code.
    "frontend/src/locales/en/ui.json": 2,
    "frontend/src/styles/00-tokens.css": 4,
}


def test_the_accent_default_and_its_hex_shape_agree_across_both_languages() -> None:
    """The accent is declared once in Python and mirrored eight times, twice of that in
    TypeScript and twice more inside a sentence an operator reads.

    Nothing here can be generated. A stylesheet needs a literal so the page paints before
    any script runs, `index.html` pre-paints from the same literal for the same reason, and
    the two refusal sentences are operator copy that has to name a real color. So every copy
    is hand-written, and the failure is quiet in the worst direction: the app refuses a
    color while telling the operator to type a different one, or Reset returns to a shade
    the backend does not store.

    The hex shape is the same duplication one layer down: `api/settings.py` refuses on one
    regex and `accent.ts` disables the save on another, so a widening on either side alone is
    a value one language accepts and the other rejects.

    The failure message names each file, because a comment asking the next author to remember
    the others does nothing.
    """
    expected = app_settings.DEFAULT_ACCENT_COLOR
    assert re.fullmatch(r"#[0-9a-f]{6}", expected), (
        f"the declaration itself is malformed: {expected!r}"
    )

    found = {
        path: (REPO / path).read_text(encoding="utf-8").count(expected)
        for path in _ACCENT_DEFAULT_COPIES
    }
    assert found == _ACCENT_DEFAULT_COPIES, (
        f"the built-in accent is {expected!r}, declared at "
        "src/reaper/services/app_settings.py's DEFAULT_ACCENT_COLOR. These files carry a copy "
        f"and no longer agree (found, expected): {found}, {_ACCENT_DEFAULT_COPIES}.\n"
        "Retuning the accent means editing every one of them, and a stale copy shows the "
        "operator a color the server will not store. If a copy was deliberately added or "
        "removed, move its count here."
    )

    ts = (FRONTEND_SRC / "accent.ts").read_text(encoding="utf-8")
    ts_default = re.search(r'export const DEFAULT_ACCENT = "([^"]+)";', ts)
    assert ts_default is not None, (
        "frontend/src/accent.ts no longer spells DEFAULT_ACCENT the way this check reads it "
        "(rule 147). Re-read the file and widen the matcher."
    )
    assert ts_default.group(1) == expected

    ts_shape = re.search(r"^const HEX = /(.+)/;$", ts, flags=re.MULTILINE)
    assert ts_shape is not None, (
        "frontend/src/accent.ts no longer spells its hex regex the way this check reads it "
        "(rule 147). Re-read the file and widen the matcher."
    )
    assert ts_shape.group(1) == settings_api._HEX_COLOR.pattern, (
        "the accent's hex shape is written twice, in two languages: "
        f"src/reaper/api/settings.py's _HEX_COLOR is {settings_api._HEX_COLOR.pattern!r} and "
        f"frontend/src/accent.ts's HEX is {ts_shape.group(1)!r}.\n"
        "The backend refuses a save on one and the panel disables it on the other, so a "
        "widening on one side alone is a color the operator can type, the panel accepts, and "
        "the server then refuses."
    )


# --- the mutation zones' function lists ------------------------------------------------


def _mutation_scope() -> Any:
    """``scripts/mutation_scope.py``, imported by path.

    `scripts/` is not a package and is not on the path, so the module is loaded from its file.
    Importing it runs only module-level definitions; nothing here starts a mutation run.
    """
    import importlib.util

    path = REPO / "scripts" / "mutation_scope.py"
    spec = importlib.util.spec_from_file_location("_mutation_scope", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Registered before execution: the module's dataclasses resolve their annotations through
    # `sys.modules[cls.__module__]`, which raises on a module that is not in there yet.
    sys.modules["_mutation_scope"] = module
    spec.loader.exec_module(module)
    return module


def test_every_mutation_zone_accounts_for_its_whole_module() -> None:
    """A zone's ``functions=`` is a hand-written mirror of its module's callables.

    A zone that declares only some of its module's callables still reports as a clean sweep
    of that layer, while the undeclared functions are never asked about at all.

    This lives here rather than only in the script because the script is not in CI, so a zone
    that has drifted is otherwise discovered by whoever next runs it. A callable belongs in
    ``functions=`` or in an ``Omission`` with a written reason; being in neither is the
    failure. Silence is what this forbids, not omission.
    """
    scope = _mutation_scope()

    complaints = [
        line for name, zone in scope.ZONES.items() for line in scope.zone_drift(name, zone)
    ]

    assert not complaints, (
        "a mutation zone's function list no longer matches its module:\n  "
        + "\n  ".join(complaints)
        + "\n\nDeclare the callable in that zone's `functions=` -- one with no mutable token "
        "reports zero, which is honest -- or add it to an `Omission` saying why the zone does "
        "not answer for it."
    )


def test_every_mutation_omission_carries_a_reason() -> None:
    """An ``Omission`` with an empty or throwaway reason is the silence this guards against.

    The reason is the whole mechanism: the check above passes for anything listed, so a list
    with no argument behind it would turn the guard into a way of recording that a function
    was seen once.
    """
    for name, zone in _mutation_scope().ZONES.items():
        for group in zone.omits:
            assert len(group.reason.split()) >= 8, (
                f"the {name} zone omits {list(group.functions)} with a reason too short to be "
                f"an argument: {group.reason!r}"
            )
            assert group.functions, f"the {name} zone has an Omission naming no functions"


# --- a rule file's paths: against AGENTS.md's Governs cell -----------------------------


def _expand_braces(pattern: str) -> list[str]:
    """``api/{settings,plex}.py`` into two patterns. Both copies spell scopes this way."""
    brace = re.search(r"\{([^}]*)\}", pattern)
    if brace is None:
        return [pattern]
    return [
        expanded
        for option in brace.group(1).split(",")
        for expanded in _expand_braces(pattern[: brace.start()] + option + pattern[brace.end() :])
    ]


def _glob_to_regex(glob: str) -> re.Pattern[str]:
    """``**`` crosses directory separators, ``*`` does not.

    Written out rather than taken from ``fnmatch``, whose ``*`` crosses ``/`` too: under it
    ``frontend/src/*.tsx`` would claim every component, so the two copies could disagree about
    a whole directory and still compare equal.
    """
    out: list[str] = []
    i = 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif glob.startswith("**", i):
            out.append(".*")
            i += 2
        elif glob[i] == "*":
            out.append("[^/]*")
            i += 1
        elif glob[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(glob[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def _files_matching(pattern: str, population: list[str]) -> set[str]:
    matchers = [_glob_to_regex(p) for p in _expand_braces(pattern)]
    return {f for f in population if any(m.match(f) for m in matchers)}


def _governs_rows() -> list[tuple[str, str]]:
    """Each rule file named in AGENTS.md's table, with its ``Governs`` cell."""
    table = (REPO / "AGENTS.md").read_text(encoding="utf-8")
    return [
        (path, governs)
        for path, governs, _rules in re.findall(
            r"^\| `(\.claude/rules/[^`]+)` \| (.*?) \| ([^|]*)\|$", table, re.MULTILINE
        )
    ]


def test_each_rule_files_paths_and_its_governs_cell_describe_the_same_files() -> None:
    """The scope of a rule set is written twice, by hand, and nothing compared the copies.

    The ``paths:`` frontmatter is what actually loads a rule set for a session. AGENTS.md's
    ``Governs`` cell is what a reader consults to find out which rules bind a file. When they
    disagree the prose says a file is covered while the loader skips it, and the session edits
    that file having read none of the rules scoped to it.

    The comparison is the set of repository files each side matches, not the glob strings,
    which are deliberately not written the same way: the cell abbreviates, and the
    review-queue row names components rather than paths. Two rules resolve a cell fragment,
    and they are the two the five rows actually use: a fragment is tried as written from the
    repo root, and then as ``**/<fragment>*``, which is what makes `secrets.py` and
    `ReviewQueue` resolve. A fragment that resolves to nothing fails rather than being
    skipped, since a fragment nobody can resolve is exactly the drift this reads for.
    """
    population = [str(path.relative_to(REPO)) for path, _ in _repo_text_files()]
    complaints: list[str] = []

    for rule_path, governs in _governs_rows():
        frontmatter = (REPO / rule_path).read_text(encoding="utf-8").split("---", 2)[1]
        declared = re.findall(r'-\s+"([^"]+)"', frontmatter)
        loads = set[str]().union(*(_files_matching(g, population) for g in declared))

        # The cell is `globs — prose`. The em dash ends the scope and starts the summary.
        claimed: set[str] = set()
        for fragment in re.findall(r"`([^`]+)`", governs.split("—")[0]):
            hit = _files_matching(fragment, population) or _files_matching(
                f"**/{fragment}*", population
            )
            if not hit:
                complaints.append(
                    f"AGENTS.md's Governs cell for {rule_path} names `{fragment}`, which "
                    "matches no file in the checkout. Spell it as a path."
                )
            claimed |= hit

        for only_claimed in sorted(claimed - loads):
            complaints.append(
                f"{only_claimed} is claimed by AGENTS.md's Governs cell for {rule_path} but "
                f"no paths: glob in {rule_path} matches it, so the rules never load for it."
            )
        for only_loaded in sorted(loads - claimed):
            complaints.append(
                f"{only_loaded} loads {rule_path} through its paths: frontmatter, and "
                "AGENTS.md's Governs cell does not say so."
            )

    assert not complaints, (
        "a rule set's scope disagrees with the Governs cell that describes it:\n  "
        + "\n  ".join(complaints)
        + "\n\nThe two copies are `.claude/rules/<file>.md`'s paths: frontmatter and the "
        "Governs column of AGENTS.md's table. Fix whichever is wrong; the frontmatter is the "
        "one that decides what a session actually reads."
    )


# --------------------------------------------------------------------------------------
# A destructive revision cannot forget to ask for its snapshot
# --------------------------------------------------------------------------------------

#: The Alembic operations that make a revision unrecoverable by its own ``downgrade()``, so a
#: revision performing one must carry ``needs_snapshot = True``
#: (:data:`reaper.db.schema_gate.SNAPSHOT_ATTR`).
#:
#: What this matcher accepts. It reads the AST of each revision and collects the attribute
#: name of every call inside ``upgrade()``, so it sees ``op.drop_column(...)``,
#: ``batch_op.drop_column(...)``, a call nested in an ``if``, and one reached through any
#: receiver name at all. It does not see a drop spelled as raw
#: ``op.execute(sa.text("ALTER TABLE ... DROP COLUMN ..."))``, which nothing in the tree does
#: and which the population count below is what would surface.
#:
#: Two operations are deliberately absent. ``batch_alter_table`` is the context manager, not
#: the change: many shipped revisions open one to ``add_column`` alone, so matching it would
#: flag every additive revision and produce exactly the growing exclusion list CLAUDE.md warns
#: about. ``drop_index`` and ``drop_constraint`` lose no rows and are recreated by their own
#: ``downgrade()``. The collation hazard a rebuild carries is held by a behavioral test rather
#: than by this list: ``test_migrations.TestAListNameIsUniqueWithoutRegardToCase`` migrates to
#: head and asserts the constraint still refuses a case collision, which catches any revision
#: that drops it, including one spelled in a form this matcher cannot read.
_UNRECOVERABLE_OPS = frozenset({"alter_column", "drop_column", "drop_table"})

#: The revision files walked, pinned because a flag-shaped assertion alone cannot tell a
#: revision that complies from one that dropped out of the walk. Bump the first with any new
#: revision, the second only with one performing an operation above.
_EXPECTED_REVISION_FILES = 34
_EXPECTED_UNRECOVERABLE_REVISIONS = 6


def _revision_modules() -> list[tuple[str, ast.Module]]:
    versions = REPO / "alembic" / "versions"
    return [
        (path.name, ast.parse(path.read_text(encoding="utf-8")))
        for path in sorted(versions.glob("*.py"))
    ]


def _asks_for_a_snapshot(tree: ast.Module) -> bool:
    """Whether the module assigns ``needs_snapshot = True`` at the top level.

    Read the way :func:`reaper.db.schema_gate.needs_snapshot` reads it, as a truthy module
    attribute, so this gate cannot pass a spelling the production walk would not see.
    """
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = {t.id for t in node.targets if isinstance(t, ast.Name)}
        if "needs_snapshot" in names:
            return bool(getattr(node.value, "value", False))
    return False


def _unrecoverable_ops(tree: ast.Module) -> set[str]:
    """The operations from :data:`_UNRECOVERABLE_OPS` this revision's ``upgrade()`` calls."""
    upgrade = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"), None
    )
    if upgrade is None:
        return set()
    called = {
        node.func.attr
        for node in ast.walk(upgrade)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    return called & _UNRECOVERABLE_OPS


def test_a_revision_that_cannot_be_undone_asks_for_a_snapshot() -> None:
    """The marker is the whole mechanism, and prose cannot bind the author who never read it.

    ``preflight`` copies the database aside before ``alembic upgrade head`` only for a pending
    revision carrying ``needs_snapshot = True``. Nothing about writing a ``drop_column``
    suggests the attribute exists, and a revision that omits it produces a green, silent,
    unprotected upgrade: "no snapshot needed" is exactly what an ordinary additive boot looks
    like, so no other test can tell the two apart.
    """
    missing = [
        f"  {name} calls {', '.join(sorted(ops))} and has no `needs_snapshot = True`"
        for name, tree in _revision_modules()
        if (ops := _unrecoverable_ops(tree)) and not _asks_for_a_snapshot(tree)
    ]
    assert not missing, (
        "a revision performs an operation its own downgrade() cannot undo and does not ask "
        "for a snapshot of the database first:\n" + "\n".join(missing) + "\n\n"
        "Add `needs_snapshot = True` beside `revision`, with a line saying what it loses. "
        "`reaper.db.schema_gate.needs_snapshot` reads it, and `reaper.services.backup."
        "snapshot_before_migration` writes the copy."
    )


def test_the_revision_walk_still_sees_every_revision() -> None:
    """The gate above would pass vacuously on a walk that collected nothing.

    Both populations are pinned, because they answer different questions. The first says the
    walk still reaches ``alembic/versions/``; the second says the matcher still selects the
    revisions it selected, so a rename in Alembic's API (or a drop spelled as raw SQL, which
    the matcher cannot read) shows up as a count that fell rather than as a quiet pass.
    """
    modules = _revision_modules()
    assert len(modules) == _EXPECTED_REVISION_FILES, (
        f"expected {_EXPECTED_REVISION_FILES} revision files under alembic/versions/, walked "
        f"{len(modules)}. Bump the constant if you added one."
    )
    selected = [name for name, tree in modules if _unrecoverable_ops(tree)]
    assert len(selected) == _EXPECTED_UNRECOVERABLE_REVISIONS, (
        f"expected {_EXPECTED_UNRECOVERABLE_REVISIONS} revisions performing an operation in "
        f"_UNRECOVERABLE_OPS, matched {len(selected)}: {selected}.\n\n"
        "A count that FELL means the matcher stopped reading a spelling the tree uses, which "
        "is worse than a red gate: it reads as every revision complying."
    )


# --- every coded refusal has a raiser, and no route composes English on the spot ---

#: Every shape in the tree that carries an `"error.*"` code as a literal: `refuse(status,
#: code, ...)` and `RefusalHTTPException(status, code, ...)` (the API layer's own raise),
#: `Refusal(code, ...)` (the engine/service layer's), `PydanticCustomError(code, ...)` (the
#: three wire-schema validators), `Reason(code, ...)` (`services.leaving_soon`'s stored skip
#: reasons, which ride the engine's typed-reason container rather than an HTTP-shaped
#: exception), and a `super().__init__(code, ...)` inside a `Refusal` subclass's own
#: `__init__` (the three `LeavingSoon*Error` classes, which take no constructor argument at
#: their call site). Every other service exception that composes a coded refusal
#: (`LoginError`, `PasswordError`, `PlexLinkError` and its retryable sibling, `RestoreError`,
#: the `Instance*` family, `ListConfigError`, `PlanError`, `ExecutionError`,
#: `ScanConfigError`) is a `Refusal` subclass too, each keeping `code` as its own raise-site
#: argument exactly like `Refusal` itself, so they read the same way and need no separate
#: shape here. Two shapes hold no call argument at all and are read separately below: a
#: `code=` keyword on any call (`require_admin_password(..., code=...)`), and a bare
#: `return code` / `return code, params` (`api.middleware.api_key_refusal`, whose two codes
#: never reach a call argument). Every site is filtered to a string constant starting with
#: `"error."`, which is the whole catalog's namespace and nothing else in the tree spells
#: that way.
_CODE_CALL_INDEX: dict[str, int] = {
    "refuse": 1,
    "Refusal": 0,
    "PydanticCustomError": 0,
    "RefusalHTTPException": 1,
    "_reject": 2,
    "Reason": 0,
    # Every service exception that composes a coded refusal is a `Refusal` subclass, and
    # each keeps `code` as its own first positional arg (some through a thin per-subclass
    # `__init__` that only fixes the default `status`), so every one of these reads exactly
    # like `Refusal` itself at its raise site.
    "LoginError": 0,
    "PasswordError": 0,
    "PlexLinkError": 0,
    "PlexLinkRetryableError": 0,
    "RestoreError": 0,
    "InstanceError": 0,
    "InstanceNotFoundError": 0,
    "InstanceConflictError": 0,
    "ListConfigError": 0,
    "PlanError": 0,
    "ExecutionError": 0,
    "ScanConfigError": 0,
    # Same shape, one layer further from the operator: the client layer's own exceptions
    # (`clients/base.py`, `clients/plex.py`) carry a code instead of composing a sentence, so
    # their raise sites read the same way too. `IntegrationError`'s code is its second
    # positional arg (`service` is first); `PlexError` and `SafetyViolationError` have no
    # service (Plex is singular; the transport guard is not a remote service at all), so
    # `code` is first, like `Refusal` itself.
    "IntegrationError": 1,
    "PlexError": 0,
    "SafetyViolationError": 0,
}


def _refusal_code_sites() -> dict[str, list[str]]:
    """Every `"error.*"` code raised anywhere under `src/reaper`, mapped to its sites.

    See `_CODE_CALL_INDEX`'s comment for the call shapes; a `code=` keyword and a bare
    `return` are read directly below since neither is one of those calls. Both directions are
    reconciled against `reaper.refusal.MESSAGES` by hand in the test below, and both
    populations, codes and sites, are pinned so a walk that stopped reading part of the tree
    cannot pass by agreeing with a catalog measured the same way.
    """
    sites: dict[str, list[str]] = {}
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            code_arg: ast.expr | None = None
            lineno = 0
            if isinstance(node, ast.Call):
                lineno = node.lineno
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in _CODE_CALL_INDEX:
                    idx = _CODE_CALL_INDEX[name]
                    if len(node.args) > idx:
                        code_arg = node.args[idx]
                elif (
                    isinstance(func, ast.Attribute)
                    and func.attr == "__init__"
                    and isinstance(func.value, ast.Call)
                    and isinstance(func.value.func, ast.Name)
                    and func.value.func.id == "super"
                    and node.args
                ):
                    code_arg = node.args[0]
                if code_arg is None:
                    for kw in node.keywords:
                        if kw.arg == "code" and isinstance(kw.value, ast.Constant):
                            code_arg = kw.value
                            break
            elif isinstance(node, ast.Return) and node.value is not None:
                lineno = node.lineno
                value = node.value
                if isinstance(value, ast.Constant):
                    code_arg = value
                elif (
                    isinstance(value, ast.Tuple)
                    and value.elts
                    and isinstance(value.elts[0], ast.Constant)
                ):
                    code_arg = value.elts[0]
            if (
                isinstance(code_arg, ast.Constant)
                and isinstance(code_arg.value, str)
                and code_arg.value.startswith("error.")
            ):
                sites.setdefault(code_arg.value, []).append(f"{path.relative_to(REPO)}:{lineno}")
    return sites


_EXPECTED_REFUSAL_CODES = 313
#: Multiple call sites can raise the same code, such as `config.RuntimeSafety.why_blocked`
#: reusing an `error.safety.*` code the executor's own backstop already raises, or
#: `update_check._incomplete()` building one `error.integration.update_check_incomplete`
#: for several callers. So the site count moves independently of the code count.
_EXPECTED_REFUSAL_SITES = 376


def test_every_refusal_code_has_a_raiser_and_a_catalog_entry() -> None:
    """Every code the engine, a service, or a route can raise is a key in
    ``reaper.refusal.MESSAGES``, and every key in that catalog has somewhere in
    ``src/reaper`` that actually raises it.

    A code with no template renders as itself (``Refusal.__str__``'s fallback) rather than
    failing loudly, so an orphan on either side is silent in production until someone reads
    the raw response. This is what catches it in review instead.

    Both populations are pinned: the count of codes and the count of raising sites, not just
    the two sets. A walk that quietly stopped reading half the tree would still agree on the
    set it found with a catalog built the same way, so the counts are the only thing that can
    say the walk regressed rather than the catalog having shrunk to match.

    The catalog side of this, every code above also being a key under ``ui.json``'s
    ``error.*`` namespace, which the browser composes, is
    ``test_every_refusal_code_is_a_catalog_entry_the_browser_can_compose`` below.
    """
    sites = _refusal_code_sites()
    total = sum(len(v) for v in sites.values())
    assert len(sites) == _EXPECTED_REFUSAL_CODES, (
        f"expected {_EXPECTED_REFUSAL_CODES} distinct refusal codes raised under src/reaper, "
        f"found {len(sites)}. If you added or removed one, bump the constant here."
    )
    assert total == _EXPECTED_REFUSAL_SITES, (
        f"expected {_EXPECTED_REFUSAL_SITES} raising sites across those codes, found {total}. "
        "A count that fell without the code count falling too means the walk stopped seeing "
        "a spelling the tree uses (rule 147)."
    )

    catalog = set(MESSAGES)
    walked = set(sites)
    assert walked <= catalog, (
        f"raised with no catalog entry: {sorted(walked - catalog)}. Add each to "
        "reaper.refusal.MESSAGES."
    )
    assert catalog <= walked, (
        f"in MESSAGES with no raising site this walk can see: {sorted(catalog - walked)}. "
        "Either the code is dead, or it is raised through a shape _refusal_code_sites does "
        "not recognize yet -- teach the walk the shape rather than deleting the entry."
    )


#: The codes `frontend/src/api.ts` sets itself, which nothing under `src/reaper` raises. The
#: three `error.transport.*` codes name a body that carried no coded reason at all (no reply,
#: a reply with no reason, a reply the browser could not parse).
#: `error.review.show_not_in_scan` names a show the batched `/api/groups` read left out of
#: its answer. They are the one deliberate exception to the two-way equality below, the same
#: shape `NARROWED`/`WIDENED`/`PENDING_PHASE_8B` hold their own deliberate exceptions in
#: `tests/test_api_type_mirror.py`.
_CLIENT_ONLY_CODES = frozenset(
    {
        "error.transport.server_unreachable",
        "error.transport.request_failed",
        "error.transport.bad_reply",
        "error.review.show_not_in_scan",
    }
)

#: `len(MESSAGES) + len(_CLIENT_ONLY_CODES)`, pinned so the population this test collects
#: cannot silently shrink to match a catalog that lost entries.
_EXPECTED_CATALOG_ERROR_KEYS = 317


def test_every_refusal_code_is_a_catalog_entry_the_browser_can_compose() -> None:
    """The browser-side twin of ``test_every_refusal_code_has_a_raiser_and_a_catalog_entry``.

    That test proves every raise site names a ``reaper.refusal.MESSAGES`` code and every code
    has a raise site. This proves the other hop: every ``MESSAGES`` code is also a leaf of
    ``ui.json``'s ``error.*`` namespace (which the browser composes via ``why.ts``'s
    ``composeIn("error", ...)``), and every ``error.*`` leaf is one of those codes or a
    declared client-only exception. Never an orphan a translator was handed for nothing,
    and never a code the browser has no words for.
    """
    catalog_error_keys = {key for key, _ in _ui_catalog_leaves() if key.startswith("error.")}
    assert len(catalog_error_keys) == _EXPECTED_CATALOG_ERROR_KEYS, (
        f"expected {_EXPECTED_CATALOG_ERROR_KEYS} error.* leaves in ui.json, found "
        f"{len(catalog_error_keys)}. If you added or removed one, bump the constant here."
    )

    backend = set(MESSAGES)
    missing = backend - catalog_error_keys
    assert missing == set(), (
        f"in reaper.refusal.MESSAGES with no matching ui.json error.* entry: {sorted(missing)}. "
        "Add each to the catalog's error section so the browser can compose it."
    )

    orphaned = catalog_error_keys - backend - _CLIENT_ONLY_CODES
    assert orphaned == set(), (
        f"ui.json error.* keys naming no reaper.refusal.MESSAGES code and not a declared "
        f"client-only code: {sorted(orphaned)}. Either the code is dead on the server "
        "side, or _CLIENT_ONLY_CODES needs it named."
    )

    missing_client = _CLIENT_ONLY_CODES - catalog_error_keys
    assert missing_client == set(), (
        f"client-only codes missing from ui.json: {sorted(missing_client)}. "
        "frontend/src/api.ts sets these itself; they still need a catalog entry to compose."
    )


#: The four admin-password prompts, mapped to the ``ui.json`` key that nests the refusal, or
#: ``None`` where the browser renders it bare. Two shapes, both stating the consequence once.
_PASSWORD_MISMATCH_WRAPPERS: dict[str, str | None] = {
    "error.auth.restore_password_mismatch": "backup.restore.restoreFailed",
    "error.auth.change_password_mismatch": "security.form.changeFailedError",
    "error.auth.arm_deletion_password_mismatch": None,
    "error.auth.forget_watch_password_mismatch": None,
}


def test_a_password_mismatch_states_its_consequence_exactly_once() -> None:
    """A refused password states its consequence exactly once, from the wrapper or from itself.

    Two of the four prompts render inside a lead-in that already carries the consequence
    (``RestoreCard.tsx``'s "The restore didn't start: {message}",
    ``SecurityPanel.tsx``'s "The password wasn't changed: {message}"), so their catalog
    string is the bare sentence. The other two render alone
    (``DeletionToggle.tsx``'s ``setError(describeError(e))``, ``PlexPanel.tsx``'s notice), so
    they carry the tail themselves. ``reaper.refusal.MESSAGES`` carries the tail on all four:
    its readers are API clients and log lines, which never see a wrapper.
    """
    catalog = dict(_ui_catalog_leaves())

    for code, wrapper in _PASSWORD_MISMATCH_WRAPPERS.items():
        rendered = catalog[code]
        if wrapper is None:
            assert rendered.count(".") == 2, (
                f"{code} renders bare in the browser, so it states the consequence itself: "
                f"got {rendered!r}, expected two sentences."
            )
        else:
            assert "{message}" in catalog[wrapper], (
                f"{wrapper} no longer nests a message, so {code} has nothing stating its "
                "consequence. Give the catalog string its own tail, or restore the wrapper."
            )
            assert rendered.count(".") == 1, (
                f"{code} renders inside {wrapper}, which already says what did not happen: "
                f"got {rendered!r}, expected one sentence. See #905."
            )
        assert MESSAGES[code].count(".") == 2, (
            f"reaper.refusal.MESSAGES[{code!r}] is read with no wrapper around it, so it "
            f"states the consequence: got {MESSAGES[code]!r}, expected two sentences."
        )


_EXPECTED_BARE_HTTPEXCEPTION_SITES = 2


def _http_exception_detail_sites() -> list[tuple[str, int, ast.expr]]:
    """Every bare ``HTTPException(...)`` call under ``src/reaper/api/``, with its ``detail`` arg.

    ``RefusalHTTPException``, a different name, is exempt by construction: it always formats
    its detail from ``reaper.refusal.MESSAGES``, which is the whole point of it existing, so
    this walk is only ever pointed at bare ``HTTPException``, the one spelling a route can
    still reach for instead of ``api.errors.refuse``.
    """
    found: list[tuple[str, int, ast.expr]] = []
    for path in sorted((SRC / "api").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name != "HTTPException":
                continue
            detail = node.args[1] if len(node.args) >= 2 else None
            if detail is None:
                detail = next((kw.value for kw in node.keywords if kw.arg == "detail"), None)
            if detail is not None:
                found.append((path.relative_to(REPO).as_posix(), node.lineno, detail))
    return found


def _is_composed_on_the_spot(node: ast.expr) -> bool:
    """Whether a ``detail`` argument is prose written at the raise site rather than a coded
    lookup: a string literal, an f-string, or a bare ``str(...)`` call.
    ``validation_error_items(...)``, the one shape a ``detail`` is still allowed to come
    from, is none of these; driven against both directions in
    ``test_the_bare_httpexception_matcher_reads_every_shape_it_claims``.
    """
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        return name == "str"
    return False


def test_no_route_raises_a_bare_httpexception_with_composed_english() -> None:
    """Every operator-facing refusal is a catalog code, never English composed at the raise
    site. ``api.errors.refuse`` and ``RefusalHTTPException`` are the only doors: this bans
    the one FastAPI itself still accepts, ``raise HTTPException(status, "some sentence")``,
    from ever coming back under ``src/reaper/api/``.

    Exempt nothing: the two sites this walk still finds (``api.policy._to_body``,
    ``api.runs.update_profile``) pass ``detail=validation_error_items(...)``, a list of
    per-field dicts, not a sentence, which is the one shape FastAPI's own
    ``RequestValidationError`` handler answers with too, so it is read here and left alone
    rather than carved out by name.
    """
    sites = _http_exception_detail_sites()
    assert len(sites) == _EXPECTED_BARE_HTTPEXCEPTION_SITES, (
        f"expected {_EXPECTED_BARE_HTTPEXCEPTION_SITES} bare HTTPException(...) call(s) under "
        f"src/reaper/api/, found {len(sites)}: {[(p, n) for p, n, _ in sites]}. If you added "
        "one: either it belongs in reaper.refusal (raise Refusal, or call api.errors.refuse), "
        "or it is a genuine detail=[...] list like the two already here, in which case bump "
        "this constant."
    )
    composed = [(p, n) for p, n, detail in sites if _is_composed_on_the_spot(detail)]
    assert not composed, (
        f"HTTPException raised with English composed at the call site: {composed}. Use "
        "api.errors.refuse(status, code, **params) instead, with the code's template declared "
        "in reaper.refusal.MESSAGES."
    )


def test_the_bare_httpexception_matcher_reads_every_shape_it_claims() -> None:
    """The ban's own matcher, driven against what it must catch and what it must leave alone,
    so a future call shape cannot silently fall out of the population it counts.
    """
    caught = (
        'raise HTTPException(422, "Pick one.")',
        'raise HTTPException(422, f"{value} is bad.")',
        "raise HTTPException(422, str(exc))",
        'raise HTTPException(status_code=422, detail="Pick one.")',
    )
    for source in caught:
        tree = ast.parse(source)
        call = next(
            n
            for n in ast.walk(tree)
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "HTTPException"
        )
        detail = (
            call.args[1]
            if len(call.args) >= 2
            else next(kw.value for kw in call.keywords if kw.arg == "detail")
        )
        assert _is_composed_on_the_spot(detail), f"should be caught: {source}"

    left_alone = (
        "raise HTTPException(422, detail=validation_error_items(exc.errors()))",
        "x = RefusalHTTPException(422, code, params)",
    )
    for source in left_alone:
        tree = ast.parse(source)
        maybe_call: ast.Call | None = next(
            (
                n
                for n in ast.walk(tree)
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "HTTPException"
            ),
            None,
        )
        if maybe_call is None:
            continue  # the RefusalHTTPException case: this ban does not look at it at all
        detail = (
            maybe_call.args[1]
            if len(maybe_call.args) >= 2
            else next(kw.value for kw in maybe_call.keywords if kw.arg == "detail")
        )
        assert not _is_composed_on_the_spot(detail), f"should be left alone: {source}"


# --- engineering rules a tree scan can enforce ---------------------------------------------


def _parents(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    """Every node in ``tree`` mapped to the node that holds it."""
    return {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}


def _enclosing_defs(
    parents: dict[ast.AST, ast.AST], node: ast.AST
) -> list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef]:
    """The functions and classes around ``node``, innermost first."""
    found: list[ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef] = []
    while node in parents:
        node = parents[node]
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            found.append(node)
    return found


def _called_name(call: ast.Call) -> str:
    """``create_task`` for ``asyncio.create_task(...)``, ``loop.create_task(...)`` or
    ``create_task(...)`` alike."""
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


#: Every shipped .ts and .tsx under ``frontend/src``: no tests, no test harness, no ambient
#: declarations. The frontend bans below read this walk, and a ban passes on an empty one.
_EXPECTED_SHIPPED_FRONTEND_FILES = 130


def _frontend_hits(pattern: re.Pattern[str], suffix: str = "") -> list[tuple[str, int]]:
    """``(frontend/src-relative path, line)`` for every match of ``pattern`` in shipped code.

    Comments are blanked first and line numbers kept, so a comment explaining a ban does not
    break it. The pattern runs over the whole file, so a spelling wrapped across lines is
    found. ``suffix`` narrows the walk to ``.tsx`` where a gate reads only components.
    """
    files = _shipped_frontend_source()
    assert len(files) >= _EXPECTED_SHIPPED_FRONTEND_FILES, (
        f"expected at least {_EXPECTED_SHIPPED_FRONTEND_FILES} shipped .ts/.tsx files under "
        f"frontend/src/, walked {len(files)}. If you deleted some, lower "
        "_EXPECTED_SHIPPED_FRONTEND_FILES. If you did not, the walk lost part of the tree."
    )
    hits: list[tuple[str, int]] = []
    for path in files:
        if not path.name.endswith(suffix):
            continue
        text = _without_comments_keeping_lines(path.read_text(encoding="utf-8"))
        rel = path.relative_to(FRONTEND_SRC).as_posix()
        hits.extend((rel, text.count("\n", 0, m.start()) + 1) for m in pattern.finditer(text))
    return hits


#: A ``FROM`` line: optional flags such as ``--platform``, the image, an optional stage name.
_DOCKERFILE_FROM = re.compile(
    r"^[ \t]*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", re.IGNORECASE | re.MULTILINE
)

#: The frontend build stage, the uv stage and the runtime stage.
_EXPECTED_DOCKERFILE_FROMS = 3


def test_every_dockerfile_base_image_is_pinned_by_digest() -> None:
    """Every ``FROM`` in the ``Dockerfile`` pins its image with ``@sha256:``.

    A tag alone resolves to whatever the registry serves on the day CI builds. A ``FROM``
    that names an earlier build stage pulls nothing and is exempt.
    """
    text = (REPO / "Dockerfile").read_text(encoding="utf-8")
    stages: set[str] = set()
    froms = 0
    unpinned: list[str] = []
    for m in _DOCKERFILE_FROM.finditer(text):
        froms += 1
        image, stage = m.group(1), m.group(2)
        if image.lower() not in stages and "@sha256:" not in image:
            lineno = text.count("\n", 0, m.start()) + 1
            unpinned.append(f"Dockerfile:{lineno}: {image}")
        if stage:
            stages.add(stage.lower())
    assert not unpinned, (
        "pin each base image by digest, as image:tag@sha256:<digest>:\n" + "\n".join(unpinned)
    )
    assert froms == _EXPECTED_DOCKERFILE_FROMS, (
        f"the Dockerfile has {froms} FROM lines, not {_EXPECTED_DOCKERFILE_FROMS}. If you added "
        "or removed a stage, bump the number. If you did not, the matcher stopped reading one."
    )


def _json_strings(value: object, key: str = "") -> list[tuple[str, str]]:
    """``(dotted key, text)`` for every string leaf of a parsed JSON value."""
    if isinstance(value, dict):
        return [
            leaf
            for k, v in value.items()
            for leaf in _json_strings(v, f"{key}.{k}" if key else str(k))
        ]
    if isinstance(value, list):
        return [leaf for i, v in enumerate(value) for leaf in _json_strings(v, f"{key}[{i}]")]
    return [(key, value)] if isinstance(value, str) else []


#: The English catalogs: the UI copy, and the notes Weblate shows translators beside it.
_EN_CATALOGS = ("ui.json", "ui.notes.json")


def test_no_english_catalog_string_holds_an_em_dash() -> None:
    """No string in ``frontend/src/locales/en/*.json`` holds an em dash.

    Operator copy separates two thoughts with a period, a comma or a colon. The translator
    notes are held to the same rule.
    """
    catalogs = sorted((FRONTEND_SRC / "locales" / "en").glob("*.json"))
    assert [p.name for p in catalogs] == sorted(_EN_CATALOGS), (
        f"frontend/src/locales/en/ holds {[p.name for p in catalogs]}, expected "
        f"{sorted(_EN_CATALOGS)}. Add a new catalog to _EN_CATALOGS."
    )
    offenders: list[str] = []
    for path in catalogs:
        leaves = _json_strings(json.loads(path.read_text(encoding="utf-8")))
        assert leaves, f"{path.name} parsed to no strings, so this check read nothing"
        offenders += [f"{path.relative_to(REPO)}: {k}" for k, text in leaves if "—" in text]
    assert not offenders, (
        "these strings hold an em dash. Reword each with a period, comma or colon:\n"
        + "\n".join(offenders)
    )


#: The calls that start a task.
_TASK_STARTERS = frozenset({"create_task", "ensure_future"})

#: Every task ``src/reaper`` starts, reconciled by hand. Five detached tasks carry
#: ``report_background_failure``: two in ``main.py``, one in ``api/scan.py``, two in
#: ``api/runs.py``. The function around the scan's fan-out in ``services/snapshot.py`` reaps
#: it. ``aio.py`` and the long delete in ``clients/arr.py`` await their own.
_EXPECTED_TASK_SITES = 8


def _observes(scope: ast.AST, names: set[str]) -> bool:
    """Whether ``scope`` awaits one of ``names`` or calls ``add_done_callback`` on one."""
    for node in ast.walk(scope):
        if isinstance(node, ast.Await) and any(
            isinstance(inner, ast.Name) and inner.id in names for inner in ast.walk(node)
        ):
            return True
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "add_done_callback"
            and isinstance(node.value, ast.Name)
            and node.value.id in names
        ):
            return True
    return False


def _task_sites(source: str) -> list[tuple[int, bool]]:
    """``(line, observed)`` for every task started in one module.

    A task is observed when ``add_done_callback`` is called on it, or when an ``await`` in a
    function around the call names the variable it is bound to or a list it is appended to.
    A task that is returned, passed on, or never bound reads as unobserved.
    """
    tree = ast.parse(source)
    parents = _parents(tree)
    sites: list[tuple[int, bool]] = []
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call) or _called_name(call) not in _TASK_STARTERS:
            continue
        holder = parents.get(call)
        if isinstance(holder, ast.Attribute) and holder.attr == "add_done_callback":
            sites.append((call.lineno, True))
            continue
        stmt: ast.AST = call
        while not isinstance(stmt, ast.stmt):
            stmt = parents[stmt]
        targets = stmt.targets if isinstance(stmt, ast.Assign) else [getattr(stmt, "target", None)]
        names = {t.id for t in targets if isinstance(t, ast.Name)}
        scopes: list[ast.AST] = [
            d for d in _enclosing_defs(parents, stmt) if not isinstance(d, ast.ClassDef)
        ] or [tree]
        for node in ast.walk(scopes[0]):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"append", "add"}
                and isinstance(node.func.value, ast.Name)
                and any(isinstance(a, ast.Name) and a.id in names for a in node.args)
            ):
                names.add(node.func.value.id)
        sites.append((call.lineno, any(_observes(scope, names) for scope in scopes)))
    return sites


def test_every_started_task_is_observed() -> None:
    """Every task ``src/reaper`` starts has a done-callback, or a function around it awaits it.

    A task nobody observes keeps its exception until garbage collection, and the log then
    says only "Task exception was never retrieved". Hand a detached task to
    ``add_done_callback(report_background_failure)``.
    """
    sites: list[tuple[str, bool]] = []
    for path in _src_python():
        rel = path.relative_to(REPO).as_posix()
        source = path.read_text(encoding="utf-8")
        sites += [(f"{rel}:{line}", ok) for line, ok in _task_sites(source)]
    unobserved = [site for site, ok in sites if not ok]
    assert not unobserved, (
        "these tasks are never awaited and carry no done-callback. Call "
        "task.add_done_callback(report_background_failure) from reaper.aio:\n"
        + "\n".join(unobserved)
    )
    assert len(sites) == _EXPECTED_TASK_SITES, (
        f"src/reaper starts {len(sites)} tasks, not {_EXPECTED_TASK_SITES}: "
        f"{[s for s, _ in sites]}. If you added or removed one, bump _EXPECTED_TASK_SITES. "
        "If you did not, the walk stopped seeing one."
    )


def test_the_task_walk_reads_every_spelling_it_claims() -> None:
    """The walk above, driven against each way the tree starts and observes a task.

    Observed: a callback on the bound name, a callback chained on the call, an await in the
    same function, a list comprehension gathered later, and a task appended to a list that an
    enclosing function awaits. Unobserved: a bare statement, a bound name nobody reads, an
    annotated ``loop.create_task`` nobody reads, and a bare ``create_task`` imported by name.
    """
    observed = [
        "async def f():\n    t = asyncio.create_task(g())\n    t.add_done_callback(cb)\n",
        "def f():\n    asyncio.create_task(g()).add_done_callback(cb)\n",
        "async def f():\n    t = asyncio.ensure_future(g())\n    await asyncio.wait({t})\n",
        "async def f(aws):\n"
        "    ts = [asyncio.ensure_future(a) for a in aws]\n"
        "    return await asyncio.gather(*ts)\n",
        "async def f():\n"
        "    out = []\n"
        "    def spawn(c):\n"
        "        t = asyncio.create_task(c)\n"
        "        out.append(t)\n"
        "        return t\n"
        "    spawn(g())\n"
        "    await reap(out)\n",
    ]
    unobserved = [
        "def f():\n    asyncio.create_task(g())\n",
        "def f():\n    t = asyncio.create_task(g())\n    return None\n",
        "def f(loop):\n    t: asyncio.Task[None] = loop.create_task(g())\n",
        "from asyncio import create_task\nasync def f():\n    create_task(g())\n    await h()\n",
    ]
    for source in observed:
        sites = _task_sites(source)
        assert len(sites) == 1, f"the walk saw {len(sites)} tasks in:\n{source}"
        assert sites[0][1], f"should read as observed:\n{source}"
    for source in unobserved:
        sites = _task_sites(source)
        assert len(sites) == 1, f"the walk saw {len(sites)} tasks in:\n{source}"
        assert not sites[0][1], f"should read as unobserved:\n{source}"


#: The two builders that turn evidence into a ``Facts``, one per lane.
_FACT_BUILDERS = (
    ("services/snapshot.py", "build_facts"),
    ("services/season_scan.py", "build_season_facts"),
)


def test_both_fact_builders_name_every_facts_field() -> None:
    """``snapshot.build_facts`` and ``season_scan.build_season_facts`` each build one ``Facts``
    and pass every one of its fields by keyword.

    A field set in one lane and left to its default in the other changes scores and coverage
    in one lane only. Pass a new field in both, as ``Absent`` with a comment where a lane has
    no source for it.
    """
    fields = {f.name for f in dataclasses.fields(Facts)}
    for rel, name in _FACT_BUILDERS:
        tree = ast.parse((SRC / rel).read_text(encoding="utf-8"))
        builder = next(
            (
                n
                for n in tree.body
                if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name == name
            ),
            None,
        )
        assert builder is not None, f"src/reaper/{rel} has no top-level {name}"
        calls = [
            n
            for n in ast.walk(builder)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "Facts"
        ]
        assert len(calls) == 1, f"{name} builds {len(calls)} Facts, expected exactly one"
        call = calls[0]
        passed = {kw.arg for kw in call.keywords if kw.arg is not None}
        assert not call.args and len(passed) == len(call.keywords), (
            f"{name} passes Facts a positional or ** argument, which this check cannot read. "
            "Pass every field by keyword."
        )
        assert passed == fields, (
            f"{name} in src/reaper/{rel} leaves out {sorted(fields - passed)} and passes "
            f"{sorted(passed - fields)}, which Facts does not have. Pass every field in both "
            "builders."
        )


#: A name that holds degradation reasons. ``ScanContext.degraded_reasons``, the stored
#: ``degraded_reason``, ``extra_degrade_reasons``, ``pre_scan_degradations``, every
#: ``*_degradations`` reader, and ``reasons``, which ``src/reaper`` binds only to lists of
#: degradation reasons.
_PY_DEGRADATION_NAME = re.compile(r"\w*degrad\w*_reasons?|\w*degradations|reasons")

#: String methods that test a part of the text they are called on.
_PY_PART_TESTS = frozenset({"startswith", "endswith", "find", "rfind", "index", "rindex", "count"})

#: Regex methods that test a part of the text they are handed.
_PY_REGEX_TESTS = frozenset({"search", "match", "fullmatch", "findall", "finditer"})

#: The browser reads a degradation reason from one field, ``degraded_reason``.
_TS_DEGRADATION_NAME = r"\bdegraded_?[Rr]easons?\b"
_TS_DEGRADATION_READ = re.compile(_TS_DEGRADATION_NAME)

#: A part test on that field: chained after it, through an optional ``?? ""`` fallback, a
#: closing paren and zero-argument calls such as ``.toLowerCase()``, or handed the field as
#: its argument, as ``/plex/.test(...)`` is.
_TS_DEGRADATION_TEST = re.compile(
    _TS_DEGRADATION_NAME
    + r"""(?:\s*\?\?\s*(?:"[^"]*"|'[^']*'))?\s*\)?(?:\s*\??\.\s*\w+\(\s*\))*"""
    + r"\s*\??\.\s*(?:includes|indexOf|lastIndexOf|startsWith|endsWith|search|match)\b"
    + r"|\.\s*(?:test|includes|indexOf|search|match)\s*\(\s*[\w$.?]*"
    + _TS_DEGRADATION_NAME
)

#: How many times ``src/reaper`` names a degradation reason, and how many times shipped
#: frontend code does. Reconciled by hand.
_EXPECTED_PY_DEGRADATION_READS = 40
_EXPECTED_TS_DEGRADATION_READS = 3


def _py_identifier(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else ""


def _py_degradation_tests(source: str) -> tuple[int, list[int]]:
    """How often one module names a degradation reason, and the lines that test one by part.

    A part test is ``in`` or ``not in`` with a reason on the right, a string method from
    ``_PY_PART_TESTS`` called on a reason, or a regex method from ``_PY_REGEX_TESTS`` handed
    one. A reason anywhere inside the expression counts, so ``" ".join(reasons)`` and
    ``reason.lower()`` both do. A loop variable bound from a reason list is not read.
    """

    def names_a_reason(node: ast.AST) -> bool:
        return any(_PY_DEGRADATION_NAME.fullmatch(_py_identifier(n)) for n in ast.walk(node))

    reads = 0
    tests: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if _PY_DEGRADATION_NAME.fullmatch(_py_identifier(node)):
            reads += 1
        if isinstance(node, ast.Compare):
            pairs = zip(node.ops, node.comparators, strict=True)
            if any(isinstance(op, ast.In | ast.NotIn) and names_a_reason(r) for op, r in pairs):
                tests.append(node.lineno)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            method = node.func.attr
            if (method in _PY_PART_TESTS and names_a_reason(node.func.value)) or (
                method in _PY_REGEX_TESTS and any(names_a_reason(a) for a in node.args)
            ):
                tests.append(node.lineno)
    return reads, tests


def test_no_code_detects_degradation_by_matching_the_reason_text() -> None:
    """Degradation is read from a typed flag, never by testing the reason text for a part.

    The reason is operator copy and gets reworded, so ``"plex" in " ".join(reasons)`` stops
    matching with no error. Carry a boolean on the scan context, as ``activity_degraded``
    is carried.
    """
    reads = 0
    offenders: list[str] = []
    for path in _src_python():
        found, lines = _py_degradation_tests(path.read_text(encoding="utf-8"))
        reads += found
        offenders += [f"{path.relative_to(REPO).as_posix()}:{n}" for n in lines]
    offenders += [f"frontend/src/{rel}:{n}" for rel, n in _frontend_hits(_TS_DEGRADATION_TEST)]
    assert not offenders, (
        "these test a degradation reason's text. Read a typed flag instead:\n"
        + "\n".join(offenders)
    )
    ts_reads = len(_frontend_hits(_TS_DEGRADATION_READ))
    assert (reads, ts_reads) == (
        _EXPECTED_PY_DEGRADATION_READS,
        _EXPECTED_TS_DEGRADATION_READS,
    ), (
        f"src/reaper names a degradation reason {reads} times and shipped frontend code "
        f"{ts_reads} times, expected {_EXPECTED_PY_DEGRADATION_READS} and "
        f"{_EXPECTED_TS_DEGRADATION_READS}. Re-count by hand and bump the numbers. A new name "
        "for a reason belongs in _PY_DEGRADATION_NAME or _TS_DEGRADATION_NAME."
    )


def test_the_degradation_matchers_read_every_spelling_they_claim() -> None:
    """Both matchers above, driven against the part tests they must catch and the plain reads
    they must leave alone.
    """
    caught_py = [
        'ok = "plex" in " ".join(context.degraded_reasons)',
        'ok = "plex" not in snapshot.degraded_reason',
        'ok = snapshot.degraded_reason.startswith("Plex")',
        'ok = (snapshot.degraded_reason or "").lower().find("plex") >= 0',
        'ok = _PLEX.search(" ".join(reasons))',
        'ok = "x" in pre_scan_degradations',
    ]
    left_py = [
        "ok = bool(context.degraded_reasons)",
        "for reason in extra_degrade_reasons:\n    out.append(reason)",
        'ok = "plex" in other_text',
        'reason = " ".join(context.degraded_reasons) or None',
    ]
    for source in caught_py:
        reads, tests = _py_degradation_tests(source)
        assert reads and tests, f"should be caught: {source}"
    for source in left_py:
        _reads, tests = _py_degradation_tests(source)
        assert not tests, f"should be left alone: {source}"

    caught_ts = [
        'snapshot.degraded_reason?.includes("Plex")',
        '(snapshot.data?.degraded_reason ?? "").startsWith("Plex")',
        'snapshot.degraded_reason\n  ?.toLowerCase()\n  .indexOf("plex")',
        '/plex/i.test(snapshot.degraded_reason ?? "")',
    ]
    left_ts = [
        "values={{ reason: snapshot.degraded_reason }}",
        'values={{ reason: snapshot.data?.degraded_reason ?? "" }}',
        "degraded_reason: string | null;",
    ]
    for source in caught_ts:
        assert _TS_DEGRADATION_TEST.search(source), f"should be caught: {source}"
    for source in left_ts:
        assert _TS_DEGRADATION_READ.search(source), f"the read matcher missed: {source}"
        assert not _TS_DEGRADATION_TEST.search(source), f"should be left alone: {source}"


def test_no_comment_in_src_cites_a_rule_number() -> None:
    """No comment or docstring in ``src/reaper`` cites a rule number.

    A comment states its constraint in plain words. The number lives in the rule file, which
    a reader of the code does not have open.
    """
    offenders = [
        f"{p.relative_to(REPO).as_posix()}:{n}: {m.group(0)}"
        for p in _src_python()
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
        for m in _RULE_CITE.finditer(line)
    ]
    assert not offenders, (
        "these cite a rule number. State the constraint in plain words instead:\n"
        + "\n".join(offenders)
    )


#: Every ``chmod`` in ``src/reaper``, keyed by the function around it, with the count and why
#: it opens no window where a secret is readable. A secret file or an owner-only directory is
#: created at its final mode, so a ``chmod`` may only narrow something already private or
#: something an earlier version left wider.
_CHMOD_SITES: dict[str, tuple[int, str]] = {
    "src/reaper/logbuffer.py::_OwnerOnlyRotatingFileHandler._open": (
        1,
        "narrows a log file an earlier version left wider. New files open under a 077 umask.",
    ),
    "src/reaper/logbuffer.py::configure_file_logging": (
        1,
        "narrows a log directory an earlier version left wider. mkdir creates it at 0700.",
    ),
    "src/reaper/secrets.py::_ensure_owner_only": (
        1,
        "narrows an existing key file. A new key is created by os.open with O_EXCL at 0600.",
    ),
    "src/reaper/services/backup.py::snapshot_before_migration": (
        1,
        "the archive was written inside a 0700 mkdtemp, so no other user ever reached it.",
    ),
}


def test_every_chmod_is_classified_in_writing() -> None:
    """Every ``chmod`` in ``src/reaper`` carries a written reason in ``_CHMOD_SITES``.

    A secret written first and narrowed after is readable by other users in between. Create
    it at its final mode with ``os.open(..., O_EXCL, 0o600)`` or ``mkdir(mode=0o700)``.
    """
    found: Counter[str] = Counter()
    for path in _src_python():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        parents = _parents(tree)
        rel = path.relative_to(REPO).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _called_name(node) in {"chmod", "fchmod", "lchmod"}:
                names = [d.name for d in reversed(_enclosing_defs(parents, node))]
                found[f"{rel}::{'.'.join(names) or '<module>'}"] += 1
    expected = {key: count for key, (count, _why) in _CHMOD_SITES.items()}
    assert dict(found) == expected, (
        f"the chmod calls in src/reaper moved. Found {dict(found)}, classified {expected}. "
        "Create a secret at its final mode instead of narrowing it after. A chmod that only "
        "narrows something already private gets a line in _CHMOD_SITES saying so."
    )


#: A forwarded header's name, in the spelling Starlette serves or an environ-style one.
_FORWARDED_HEADER = re.compile(r"x[-_]forwarded[-_]", re.IGNORECASE)

#: The modules that read a forwarded header, and how many reads each holds. Both decide
#: trust through ``auth.proxy.peer_is_trusted_proxy``.
_FORWARDED_HEADER_READS = {"src/reaper/auth/proxy.py": 1, "src/reaper/auth/cookie.py": 1}


def test_forwarded_headers_are_read_only_where_proxy_trust_is_checked() -> None:
    """A forwarded header is read only in ``auth/proxy.py`` and ``auth/cookie.py``.

    Any client can write ``X-Forwarded-For`` or ``X-Forwarded-Proto``, so a read must pass the
    trusted-proxy check those two modules make. Read the header through them.
    """
    sites: list[str] = []
    for path in _src_python():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docstrings = {
            id(node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or id(node) in docstrings:
                continue
            value = node.value
            text = value.decode("latin-1") if isinstance(value, bytes) else value
            if isinstance(text, str) and _FORWARDED_HEADER.search(text):
                sites.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    by_file = Counter(site.rsplit(":", 1)[0] for site in sites)
    assert dict(by_file) == _FORWARDED_HEADER_READS, (
        f"forwarded headers are read at {sites}, expected only "
        f"{_FORWARDED_HEADER_READS}. Read the header in auth/proxy.py or auth/cookie.py, "
        "behind peer_is_trusted_proxy."
    )


_ROLE_BUTTON = re.compile(r"""\brole\s*=\s*\{?\s*["'`]button["'`]""")


def test_no_shipped_component_gives_an_element_the_button_role() -> None:
    """No shipped ``.tsx`` gives an element ``role="button"``.

    The role makes every child presentational, and the container cannot hold real buttons.
    Put a real control on the card's title, as ``components/CardOpen.tsx`` does.
    """
    offenders = _frontend_hits(_ROLE_BUTTON, ".tsx")
    assert not offenders, "use a real <button> instead of role=button:\n" + "\n".join(
        f"frontend/src/{rel}:{n}" for rel, n in offenders
    )


_PROMISE_ALL = re.compile(r"\bPromise\s*\.\s*all\b")

#: Every ``Promise.all`` in shipped frontend code, by file, with the count and why it is not a
#: bulk operation over independent requests.
_PROMISE_ALL_SITES: dict[str, tuple[int, str]] = {
    "components/ListModal.tsx": (2, "cache refresh after a save and after a delete"),
    "components/ReapPlan.tsx": (1, "paging: one run's outcomes, useless with a page missing"),
    "components/ReviewQueue.tsx": (1, "cache refresh after a newer scan lands"),
}


def test_every_promise_all_is_classified_in_writing() -> None:
    """Every ``Promise.all`` in shipped frontend code carries a written reason.

    ``Promise.all`` rejects on the first failure and reports none of the other outcomes. A
    bulk operation over independent requests uses ``Promise.allSettled`` and reconciles the
    UI from every result.
    """
    found = Counter(rel for rel, _ in _frontend_hits(_PROMISE_ALL))
    expected = {rel: count for rel, (count, _why) in _PROMISE_ALL_SITES.items()}
    assert dict(found) == expected, (
        f"the Promise.all calls moved. Found {dict(found)}, classified {expected}. Use "
        "Promise.allSettled for independent requests. A cache refresh or a paged read gets a "
        "line in _PROMISE_ALL_SITES."
    )


_NATIVE_CONFIRM = re.compile(r"(?<![\w$.])(?:(?:window|globalThis|self)\s*\.\s*)?confirm\s*\(")


def test_no_shipped_code_calls_the_native_confirm_dialog() -> None:
    """No shipped frontend code calls the browser's ``confirm()``.

    The native dialog ignores the app's theme and typography. Use a two-step confirm in
    place, as ``components/DeletionToggle.tsx`` does.
    """
    offenders = _frontend_hits(_NATIVE_CONFIRM)
    assert not offenders, "use the app's two-step confirm instead:\n" + "\n".join(
        f"frontend/src/{rel}:{n}" for rel, n in offenders
    )


_NUMBER_INPUT = re.compile(r"""\btype\s*=\s*\{?\s*["'`]number["'`]""")

#: Every ``type="number"`` in a shipped ``.tsx``, by file, with the count and why.
_NUMBER_INPUT_SITES: dict[str, tuple[int, str]] = {
    "components/QuantityInput.tsx": (2, "QuantityInput and FixedQuantity themselves"),
    "components/PolicyRuleEditors.tsx": (4, "the branch for a field with no unit"),
}


def test_every_number_input_is_classified_in_writing() -> None:
    """Every ``type="number"`` in a shipped ``.tsx`` carries a written reason.

    A number with a unit goes through ``QuantityInput`` or ``FixedQuantity``, which put the
    unit in the box. A bare number input sits beside loose unit text.
    """
    found = Counter(rel for rel, _ in _frontend_hits(_NUMBER_INPUT, ".tsx"))
    expected = {rel: count for rel, (count, _why) in _NUMBER_INPUT_SITES.items()}
    assert dict(found) == expected, (
        f"the number inputs moved. Found {dict(found)}, classified {expected}. Use "
        "QuantityInput or FixedQuantity from components/QuantityInput.tsx for a number with a "
        "unit. A number with no unit gets a line in _NUMBER_INPUT_SITES."
    )


_CAN_CLOSE_PROP = re.compile(r"\bcanClose\s*=\s*\{")
_BACK_CLOSE_MIRROR = re.compile(r"\buseBackCloseMirror\s*\(")

#: Mounted only by the setup wizard, which ``App.tsx`` renders outside ``BackNavProvider``.
_NO_BACK_LAYER = frozenset({"components/DiscordModal.tsx"})

#: Every shipped ``.tsx`` that passes ``canClose``.
_EXPECTED_GUARDED_MODALS = 4


def test_every_modal_close_guard_also_binds_browser_back() -> None:
    """A shipped ``.tsx`` that passes ``canClose`` also calls ``useBackCloseMirror``.

    Browser Back closes the top modal. Without the mirror it closes one whose close button
    and Escape are refusing.
    """
    guarded = sorted({rel for rel, _ in _frontend_hits(_CAN_CLOSE_PROP, ".tsx")})
    mirrored = {rel for rel, _ in _frontend_hits(_BACK_CLOSE_MIRROR, ".tsx")}
    assert len(guarded) == _EXPECTED_GUARDED_MODALS, (
        f"{len(guarded)} shipped .tsx files pass canClose, not {_EXPECTED_GUARDED_MODALS}: "
        f"{guarded}. If you added or removed one, bump _EXPECTED_GUARDED_MODALS."
    )
    assert _NO_BACK_LAYER.issubset(guarded), (
        f"{sorted(_NO_BACK_LAYER - set(guarded))} no longer pass canClose. Drop them from "
        "_NO_BACK_LAYER."
    )
    missing = [rel for rel in guarded if rel not in mirrored and rel not in _NO_BACK_LAYER]
    assert not missing, (
        "these pass canClose but never call useBackCloseMirror, so Browser Back skips the "
        "guard. Call useBackCloseMirror(blockCloseRef, canClose) from backnav.tsx:\n"
        + "\n".join(f"frontend/src/{rel}" for rel in missing)
    )
