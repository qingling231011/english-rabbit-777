#!/usr/bin/env python3
"""Inject data/words.json into index.html's VOCAB_DATA array.

data/words.json is the maintainable source of truth for the word list.
index.html stays a single self-contained page: this script replaces only
the ``const VOCAB_DATA = [...];`` array literal and preserves every other
byte of index.html exactly.

Usage:
    python3 tools/build.py           # validate + inject (no-op if in sync)
    python3 tools/build.py --check   # validate + verify only, write nothing

Expansion rules enforced here (see data/words.json "rules"):
  * IDs are stable and sequential by position: R-1, R-2, ...  Existing
    entries are never renumbered, reordered, deleted or reused; new words
    append from the next number (R-778 after the original 777).
  * Day 2 and Day 13 hold 31 words, Day 3 and Day 12 hold 29, Day 26
    holds 27 and every other day holds 30 (v1.7 boundary move only:
    into joins Day 2 with out, die joins Day 13 with death; the word
    order itself never changes); those published days are frozen.  New words start at Day 27, at most 30
    words per day, days contiguous and non-decreasing along the list.
  * Entries after "publishedTotal" must sit in days after
    "closedThroughDay" (never add words to an already published day,
    including a partial last day).  When publishing an expansion, bump
    total / publishedTotal / closedThroughDay in words.json together.
  * A new entry whose word duplicates an earlier word (case-insensitive)
    is rejected unless --allow-duplicate-words is passed.  The original
    list's ok (R-713) / OK (R-714) pair is grandfathered.

Exit codes: 0 = ok (built, already in sync, or --check passed),
1 = --check found index.html out of sync, 2 = validation / IO error.
On any error nothing is written.
"""

import argparse
import collections
import hashlib
import json
import os
import pathlib
import stat
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEFAULT_WORDS = ROOT / "data" / "words.json"
DEFAULT_INDEX = ROOT / "index.html"
MARKER = "const VOCAB_DATA = "

# Frozen shape of the original published plan.  Days after 26 are the
# expansion area and are only bounded by MAX_WORDS_PER_NEW_DAY.
BASELINE_DAY_COUNTS = {**{day: 30 for day in range(1, 26)}, 2: 31, 3: 29, 12: 29, 13: 31, 26: 27}
BASELINE_TOTAL = sum(BASELINE_DAY_COUNTS.values())  # 777
MAX_WORDS_PER_NEW_DAY = 30

REQUIRED_STR_FIELDS = ("id", "num", "word", "phonetic", "pos", "meaning",
                       "phrase", "derivatives")
NONEMPTY_STR_FIELDS = ("id", "num", "word", "phonetic", "pos", "meaning")
RELATED_STR_FIELDS = ("word", "phonetic", "pos", "meaning")


class BuildError(Exception):
    pass


def load_words(path):
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise BuildError(f"cannot read {path}: {exc}") from exc
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise BuildError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("words"), list):
        raise BuildError(f"{path}: top level must be an object with a 'words' array")
    return doc


def validate(doc, allow_duplicate_words=False):
    """Return (words, warnings) or raise BuildError listing every problem."""
    words = doc["words"]
    errors = []
    warnings = []

    if not words:
        raise BuildError("words array is empty")
    total = doc.get("total")
    if total is not None and total != len(words):
        errors.append(f"total={total!r} but words has {len(words)} entries")
    published_total = doc.get("publishedTotal", len(words))
    closed_through = doc.get("closedThroughDay", 0)
    if not isinstance(published_total, int) or not 0 <= published_total <= len(words):
        errors.append(f"publishedTotal={published_total!r} must be an int in [0, {len(words)}]")
        published_total = len(words)
    if not isinstance(closed_through, int) or closed_through < 0:
        errors.append(f"closedThroughDay={closed_through!r} must be a non-negative int")
        closed_through = 0

    seen_lower = {}
    prev_day = 0
    day_counts = collections.Counter()
    for pos, entry in enumerate(words, start=1):
        where = f"words[{pos - 1}]"
        if not isinstance(entry, dict):
            errors.append(f"{where}: entry must be an object")
            continue
        for field in REQUIRED_STR_FIELDS:
            if not isinstance(entry.get(field), str):
                errors.append(f"{where}: field {field!r} must be a string")
        for field in NONEMPTY_STR_FIELDS:
            if isinstance(entry.get(field), str) and not entry[field].strip():
                errors.append(f"{where}: field {field!r} must not be empty")
        related = entry.get("related_words")
        if not isinstance(related, list):
            errors.append(f"{where}: field 'related_words' must be an array")
        else:
            for r_pos, rel in enumerate(related):
                if not isinstance(rel, dict) or any(
                        not isinstance(rel.get(f), str) for f in RELATED_STR_FIELDS):
                    errors.append(
                        f"{where}.related_words[{r_pos}]: must be an object with "
                        f"string fields {RELATED_STR_FIELDS}")
        # Stable numbering: the id is pinned to the position, so existing
        # entries can never be renumbered, reordered or deleted silently.
        expected_id = f"R-{pos}"
        if entry.get("id") != expected_id:
            errors.append(f"{where}: id={entry.get('id')!r}, expected {expected_id!r} "
                          "(ids are stable; append new words at the end)")
        expected_num = f"词频 · {pos}"
        if entry.get("num") != expected_num:
            errors.append(f"{where}: num={entry.get('num')!r}, expected {expected_num!r}")
        day = entry.get("day")
        if not isinstance(day, int) or isinstance(day, bool) or day < 1:
            errors.append(f"{where}: day={day!r} must be a positive int")
            continue
        day_counts[day] += 1
        if day < prev_day:
            errors.append(f"{where}: day goes backwards ({prev_day} -> {day}); "
                          "new words append in day order")
        prev_day = max(prev_day, day)
        if pos <= published_total and day > closed_through:
            errors.append(f"{where}: published entry in day {day} > "
                          f"closedThroughDay={closed_through}")
        if pos > published_total and day <= closed_through:
            errors.append(f"{where}: new entry added to already published "
                          f"day {day} (closedThroughDay={closed_through}); "
                          "start a new day instead")
        word = entry.get("word")
        if isinstance(word, str) and word.strip():
            lower = word.strip().lower()
            if lower in seen_lower:
                msg = (f"{where}: word {word!r} duplicates {seen_lower[lower]} "
                       "(case-insensitive)")
                # ok/OK inside the original 777 is grandfathered; a new
                # duplicate needs an explicit opt-in so dedup happens first.
                if pos <= BASELINE_TOTAL or allow_duplicate_words:
                    warnings.append(msg + " [allowed]")
                else:
                    errors.append(msg + "; dedup first or pass "
                                        "--allow-duplicate-words")
            else:
                seen_lower[lower] = expected_id

    if len(words) < BASELINE_TOTAL:
        errors.append(f"only {len(words)} words; the original {BASELINE_TOTAL} "
                      "must never be deleted")
    for day, expected in BASELINE_DAY_COUNTS.items():
        if day_counts.get(day, 0) != expected:
            errors.append(f"day {day} has {day_counts.get(day, 0)} words, "
                          f"frozen at {expected}")
    max_day = max(day_counts) if day_counts else 0
    for day in range(1, max_day + 1):
        if day not in day_counts:
            errors.append(f"day {day} is missing; days must be contiguous")
    for day in sorted(day_counts):
        if day > 26 and day_counts[day] > MAX_WORDS_PER_NEW_DAY:
            errors.append(f"day {day} has {day_counts[day]} words, "
                          f"max {MAX_WORDS_PER_NEW_DAY} per new day")
        if 26 < day < max_day and day_counts[day] < MAX_WORDS_PER_NEW_DAY:
            warnings.append(f"day {day} has only {day_counts[day]} words and is "
                            "not the last day (partial published days stay closed; "
                            "this is fine if that batch was published as-is)")

    if errors:
        raise BuildError("words.json validation failed:\n  - " + "\n  - ".join(errors))
    return words, warnings


def serialize(words):
    # Matches the array formatting already in index.html byte for byte,
    # so building an in-sync tree is a true no-op.
    return json.dumps(words, ensure_ascii=False, separators=(", ", ": "))


def locate_vocab_array(html):
    """Return (start, end, current_words) for the VOCAB_DATA array literal."""
    count = html.count(MARKER)
    if count != 1:
        raise BuildError(f"index.html: expected exactly one {MARKER!r}, found {count}")
    start = html.index(MARKER) + len(MARKER)
    try:
        current, end = json.JSONDecoder().raw_decode(html[start:])
    except json.JSONDecodeError as exc:
        raise BuildError(f"index.html: VOCAB_DATA is not a JSON array literal: {exc}") from exc
    end += start
    if html[end:end + 1] != ";":
        raise BuildError("index.html: VOCAB_DATA array is not followed by ';'")
    if not isinstance(current, list):
        raise BuildError("index.html: VOCAB_DATA is not an array")
    return start, end, current


def first_difference(current, words):
    for pos, (old, new) in enumerate(zip(current, words), start=1):
        if old != new:
            return (f"first difference at position {pos}: "
                    f"index has {old.get('id') if isinstance(old, dict) else old!r}, "
                    f"words.json has {new.get('id')!r}")
    if len(current) != len(words):
        return f"length differs: index has {len(current)}, words.json has {len(words)}"
    return "entries equal but formatting differs"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Inject data/words.json into index.html VOCAB_DATA.")
    parser.add_argument("--check", action="store_true",
                        help="validate and verify index.html is in sync; write nothing")
    parser.add_argument("--words", type=pathlib.Path, default=DEFAULT_WORDS,
                        help=f"word source (default {DEFAULT_WORDS})")
    parser.add_argument("--index", type=pathlib.Path, default=DEFAULT_INDEX,
                        help=f"page to inject into (default {DEFAULT_INDEX})")
    parser.add_argument("--allow-duplicate-words", action="store_true",
                        help="allow a new entry duplicating an earlier word")
    args = parser.parse_args(argv)

    try:
        doc = load_words(args.words)
        words, warnings = validate(doc, args.allow_duplicate_words)
        for warning in warnings:
            print(f"warning: {warning}", file=sys.stderr)
        try:
            original_bytes = args.index.read_bytes()
        except OSError as exc:
            raise BuildError(f"cannot read {args.index}: {exc}") from exc
        try:
            html = original_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BuildError(f"{args.index} is not UTF-8: {exc}") from exc
        if html.encode("utf-8") != original_bytes:
            raise BuildError(f"{args.index}: UTF-8 round-trip mismatch; refusing to rewrite")
        start, end, current = locate_vocab_array(html)
        candidate = (html[:start] + serialize(words) + html[end:]).encode("utf-8")

        summary = (f"{len(words)} words, {words[0]['id']} {words[0]['word']} .. "
                   f"{words[-1]['id']} {words[-1]['word']}, "
                   f"max day {max(w['day'] for w in words)}")
        if candidate == original_bytes:
            print(f"in sync: {summary}")
            print(f"index.html sha256 {sha256(original_bytes)} (unchanged)")
            return 0
        if args.check:
            print(f"out of sync: {summary}", file=sys.stderr)
            print(first_difference(current, words), file=sys.stderr)
            print("run: python3 tools/build.py", file=sys.stderr)
            return 1
        # Atomic replace, preserving the original file mode.
        mode = stat.S_IMODE(args.index.stat().st_mode)
        fd, tmp_name = tempfile.mkstemp(dir=args.index.parent,
                                        prefix=args.index.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as tmp:
                tmp.write(candidate)
            os.chmod(tmp_name, mode)
            os.replace(tmp_name, args.index)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        print(f"built: {summary}")
        print(f"index.html sha256 {sha256(original_bytes)} -> {sha256(candidate)}")
        return 0
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
