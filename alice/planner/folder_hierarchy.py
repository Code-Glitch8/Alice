"""Normalize natural-language folder-tree requests for ALICE's deterministic planner.

This is deliberately a narrow parser: it handles explicit, named sibling folders
without asking the LLM to infer filesystem structure.
"""
from __future__ import annotations

import re
from typing import Optional


_COUNT_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
}


def normalize_folder_hierarchy_intent(intent: str) -> Optional[str]:
    """Convert an explicit 'inside it there should be N folders: ...' request
    into the canonical phrasing already understood by the legacy tree parser.

    Returns None when the request is not an unambiguous named folder tree.
    """
    if not isinstance(intent, str) or not intent.strip():
        return None

    # Users sometimes repeat the root folder's name:
    # "Create a folder named test on my desktop inside of the folder test
    # there should be three folders: main, resources, and documents."
    # The legacy parser understands "inside it", not the explicitly named
    # parent. Canonicalize that unambiguous equivalent before parsing.
    source = intent.strip()
    root_hint = re.search(
        r"\b(?:create|make)\s+(?:a\s+)?folder\s+(?:named|called)\s+"
        r"(?P<root>.+?)"
        r"(?=\s+(?:on|in)\s+(?:my\s+)?(?:desktop|documents|downloads)\b"
        r"|\s+(?:and\s+)?inside\b)",
        source,
        flags=re.IGNORECASE,
    )
    if root_hint:
        root_hint_name = root_hint.group("root").strip().strip("\"' ,;.")
        if root_hint_name:
            named_parent = re.compile(
                r"\binside(?:\s+of)?\s+(?:the\s+)?folder"
                r"(?:\s+(?:named|called))?\s+"
                + re.escape(root_hint_name)
                + r"(?=\s|[,;:.!?]|$)",
                flags=re.IGNORECASE,
            )
            source, _ = named_parent.subn("inside it", source, count=1)

    pattern = re.compile(
        r"\b(?:create|make)\s+(?:a\s+)?folder\s+(?:named|called)\s+"
        r"(?P<root>.+?)"
        r"(?P<location>\s+(?:on|in)\s+(?:my\s+)?(?:desktop|documents|downloads))?"
        r"\s+(?:and\s+)?inside(?:\s+of)?\s+"
        r"(?:it|that\s+folder|the\s+new\s+folder|the\s+folder)"
        r"\s*(?:,?\s*(?:there\s+(?:should|must|need(?:s)?\s+to|will)\s+be)\s*)?"
        r"(?:(?:exactly|a\s+total\s+of)\s+)?"
        r"(?P<count>\d+|one|two|three|four|five|six|seven|eight|nine|ten)?\s*"
        r"(?:new\s+)?(?:sub)?folders?\s*(?:named|called)?\s*[:\-]\s*"
        r"(?P<names>.+?)\s*[.!?]*$",
        re.IGNORECASE | re.DOTALL,
    )
    match = pattern.search(source)
    if not match:
        return None

    root_name = match.group("root").strip().strip("\"' ,;.")
    location = (match.group("location") or "").strip()
    # Some regex engines/inputs let the optional location suffix remain in
    # the lazy root capture. Recover it before passing the request to the
    # legacy parser, which uses that suffix to resolve Desktop/Documents/etc.
    if not location:
        suffix = re.search(
            r"\s+(?:on|in)\s+(?:my\s+)?(desktop|documents|downloads)\s*$",
            root_name, re.IGNORECASE,
        )
        if suffix:
            location = suffix.group(0).strip()
            root_name = root_name[:suffix.start()].strip()
    names_text = match.group("names").strip().strip(" ,;.")
    if not root_name or not names_text:
        return None

    names = []
    for item in re.split(r"\s*,\s*|\s+(?:and|or)\s+|\s*&\s*", names_text, flags=re.IGNORECASE):
        name = re.sub(r"^\s*(?:and|or)\s+", "", item, flags=re.IGNORECASE)
        name = name.strip().strip("\"' ")
        if name:
            names.append(name)

    if not names or len({name.casefold() for name in names}) != len(names):
        return None

    count_token = (match.group("count") or "").casefold()
    expected_count = int(count_token) if count_token.isdigit() else _COUNT_WORDS.get(count_token)
    if expected_count is not None and expected_count != len(names):
        return None

    # The legacy parser recognizes this canonical "with folders named ... inside it"
    # form and already resolves Desktop/Documents/Downloads correctly.
    location_suffix = f" {location}" if location else ""
    return (
        f"Create a folder named {root_name}{location_suffix} "
        f"with folders named {', '.join(names)} inside it"
    )
