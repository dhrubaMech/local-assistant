"""Deadline parsing shared by the dashboard and the to-do workflows.

Small local models invent deadlines (and cannot resolve "today"), so a task only gets a
deadline when the user actually wrote one in the text.
"""
import re
from datetime import date, timedelta
from typing import Optional

_MONTHS = {}
for _i, _name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"), start=1):
    _MONTHS[_name] = _i
    _MONTHS[_name[:3]] = _i
_MONTHS["sept"] = 9
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTH_WORD = "|".join(sorted(_MONTHS, key=len, reverse=True))


def _make_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_date_text(text: str, base: Optional[date] = None) -> Optional[date]:
    """Find a date in free text: today/tomorrow, 10 Dec 2026, 10Dec, Dec 10, 10-12-2026, 2026-12-10, Friday."""
    base = base or date.today()
    t = (text or "").lower()
    if re.search(r"\bday after tomorrow\b", t):
        return base + timedelta(days=2)
    if re.search(r"\btomorrow\b", t):
        return base + timedelta(days=1)
    if re.search(r"\b(?:today|tonight|eod|end of (?:the )?day)\b", t):
        return base

    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        found = _make_date(int(m[1]), int(m[2]), int(m[3]))
        if found:
            return found
    m = re.search(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2}|\d{4})\b", t)
    if m:
        year = int(m[3]) + (2000 if len(m[3]) == 2 else 0)
        found = _make_date(year, int(m[2]), int(m[1]))
        if found:
            return found
    # 10 Dec 2026, 10Dec 2026, 10th of December, 10 Dec
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:of\s+)?({_MONTH_WORD})\b\.?,?\s*(\d{{4}})?", t):
        found = _make_date(int(m[3] or base.year), _MONTHS[m[2]], int(m[1]))
        if found:
            return found
    # Dec 10, 2026 / December 10th
    for m in re.finditer(rf"\b({_MONTH_WORD})\b\.?\s*(\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s*(\d{{4}}))?", t):
        found = _make_date(int(m[3] or base.year), _MONTHS[m[1]], int(m[2]))
        if found:
            return found
    m = re.search(r"\b(?:next\s+|this\s+|on\s+)?(" + "|".join(_WEEKDAYS) + r")\b", t)
    if m:
        ahead = (_WEEKDAYS.index(m[1]) - base.weekday()) % 7
        if ahead == 0 and "next" in m[0]:
            ahead = 7
        return base + timedelta(days=ahead)
    return None


def extract_deadline(text: str, base: Optional[date] = None) -> Optional[date]:
    """The date that follows 'deadline', 'due', 'by', 'before' or 'until' in the text, if any."""
    for m in re.finditer(r"\b(?:deadline|due(?:\s+date)?|by|before|until|till)\b[\s:\-]*(.*)", text or "", re.IGNORECASE):
        found = parse_date_text(m[1], base)
        if found:
            return found
    # No keyword: accept a date word anywhere in the text, e.g. "Finish today" or "Send report Friday".
    return parse_date_text(text, base)


def store_due(day: Optional[date]) -> str:
    """Canonical stored form, e.g. '10 Dec 2026'; empty when there is no deadline."""
    return f"{day.day:02d} {day.strftime('%b')} {day.year}" if day else ""


def display_due(due: str, base: Optional[date] = None) -> str:
    """'Today' / 'Tomorrow' / '10 Dec 2026'; unparseable text is shown as it was written."""
    base = base or date.today()
    day = parse_date_text(due, base)
    if day is None:
        return due
    if day == base:
        return "Today"
    if day == base + timedelta(days=1):
        return "Tomorrow"
    return store_due(day)
