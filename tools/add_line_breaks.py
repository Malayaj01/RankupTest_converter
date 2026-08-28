# -*- coding: utf-8 -*-
"""
Propose line breaks for statement-list questions that were typed as one run.

The PDF generator lays questions out using the line breaks in the Excel cell,
so a question typed as continuous prose prints as a paragraph. This walks a
workbook, inserts a break before each list marker it is confident about, and
writes a *copy* for you to review in Excel before using it.

It never edits the original, and it never changes any character of the text -
it only inserts newlines.

    python tools/add_line_breaks.py "My Paper.xlsx"
        -> writes "My Paper (line-breaks).xlsx" and prints what it changed
"""
import re
import sys
import os

import pandas as pd

# Windows consoles default to a legacy codepage that cannot print Devanagari.
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
except AttributeError:      # Python < 3.7
    pass

# A marker must not be glued to a word, a longer number or a range, so years
# ("-1985"), amounts ("62,000"), decimals ("10.41"), ranges ("(1-5)") and
# statutory references ("163(1)", "धारा 15 (4)") are left alone.
MARKER_RE = re.compile(u'(?<![0-9A-Za-z\u0900-\u097F,./(-])'
                       u'\(?(?P<n>\d{1,2}|[A-H])(?P<close>[).])(?!\d)')

MIN_POINT_CHARS = 12


def _accepted(marks):
    """Greedily keep only markers that continue the run 1,2,3.. or A,B,C.."""
    for first, step in ((u'1', lambda s: str(int(s) + 1)),
                        (u'A', lambda s: chr(ord(s) + 1))):
        expected, kept = first, []
        for m in marks:
            if m.group('n') == expected:
                kept.append(m)
                expected = step(expected)
        if len(kept) >= 2:
            return kept
    return []


def propose(text):
    """Return text with newlines inserted, or None if nothing confident found."""
    if not isinstance(text, str) or '\n' in text:
        return None                      # already formatted, or not text
    flat = re.sub(u'\s+', ' ', text).strip()
    kept = _accepted(list(MARKER_RE.finditer(flat)))
    if not kept:
        return None
    # every resulting statement must be substantial, else this is not a list
    bounds = [m.start() for m in kept] + [len(flat)]
    if any(bounds[i + 1] - bounds[i] < MIN_POINT_CHARS for i in range(len(kept))):
        return None
    out, prev = [], 0
    for m in kept:
        out.append(flat[prev:m.start()].rstrip())
        prev = m.start()
    out.append(flat[prev:].rstrip())
    return '\n'.join(p for p in out if p)


def main(path):
    df = pd.read_excel(path)
    if 'question' not in df.columns:
        sys.exit('no "question" column in %s' % path)

    changed = []
    for i, raw in df['question'].items():
        new = propose(raw)
        if new:
            df.at[i, 'question'] = new
            changed.append(i)

    base, ext = os.path.splitext(path)
    out = base + ' (line-breaks)' + ext
    df.to_excel(out, index=False)

    print('rows changed : %d of %d' % (len(changed), len(df)))
    print('written      : %s' % out)
    print()
    print('Review these in Excel before using the file:')
    for i in changed:
        print('  row %d:' % (i + 2))          # +2 = header row + 1-based
        for line in str(df['question'][i]).splitlines():
            print('      %s' % line[:88])
    if not changed:
        print('  (nothing to change - every question is already formatted)')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit('usage: python tools/add_line_breaks.py <workbook.xlsx>')
    main(sys.argv[1])
