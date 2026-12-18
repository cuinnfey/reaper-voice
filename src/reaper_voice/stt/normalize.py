"""Spoken-form cleanup: "point three" -> 0.3, "d b" -> db, "track three" -> "track 3"."""
from __future__ import annotations

import re

ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
TENS = {w: 10 * (i + 2) for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
CONTEXT = {"track", "to", "by", "minus", "negative", "number", "up", "down", "point", "than", "at"}
UNITS = {"db", "hz", "percent", "ms", "khz"}
DIGITS = {w: v for w, v in ONES.items() if v < 10}


def _isnum(s: str) -> bool:
    return bool(re.fullmatch(r"-?\d+(\.\d+)?", s))


def normalize(text: str) -> str:
    t = text.lower().strip()
    t = re.sub(r"[^\w\s.'-]", " ", t)
    t = re.sub(r"(?<!\d)\.(?!\d)", " ", t)  # sentence dots, keep decimals
    t = re.sub(r"\bd\s*b\b|\bdecibels?\b", "db", t)
    t = re.sub(r"\bhertz\b|\bh\s*z\b", "hz", t)
    t = re.sub(r"\b(?:re|ray) ?(eq|comp|gate|verb)\b", r"rea\1", t)
    w, out, i = t.split(), [], 0
    while i < len(w):
        x = w[i]
        prev, nxt = (w[i - 1] if i else ""), (w[i + 1] if i + 1 < len(w) else "")
        numeric = prev in CONTEXT or nxt in UNITS or nxt == "point" or (prev in TENS and x in DIGITS)
        if (x in ONES or x in TENS) and not numeric:
            out.append(x)  # "verse two", "tom one": a name, not a number
            i += 1
            continue
        if x in ("minus", "negative") and i + 1 < len(w) and (w[i + 1] in ONES or w[i + 1] in TENS or _isnum(w[i + 1])):
            out.append("-")
        elif x == "point" and i + 1 < len(w) and w[i + 1] in DIGITS:
            j, frac = i + 1, ""
            while j < len(w) and w[j] in DIGITS:
                frac += str(DIGITS[w[j]])
                j += 1
            if out and _isnum(out[-1]):
                out[-1] += "." + frac
            else:
                out.append("0." + frac)
            i = j
            continue
        elif x in TENS:
            v = TENS[x]
            if i + 1 < len(w) and w[i + 1] in DIGITS and DIGITS[w[i + 1]] > 0:
                v += DIGITS[w[i + 1]]
                i += 1
            out.append(str(v))
        elif x in ONES:
            out.append(str(ONES[x]))
        else:
            out.append(x)
        i += 1
    s = " ".join(out)
    s = re.sub(r"- (?=\d)", "-", s)
    return s.strip()
