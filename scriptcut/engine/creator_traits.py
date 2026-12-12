"""
Creator traits loader: the creator's editing preferences as data (design 2026-11-24, step 1).

Free core: only the built-in generic seed is used unless an explicit path is passed. Stdlib only.

A trait: {id, area, when{tag: value|[values]|"*"}, kind hard|suggest, rule, params, evidence,
support, status approved|proposed}. `when` is a set of context tags (channel, sentiment, topic,
beat, ...); the more tags a trait names, the more specific it is and the earlier it is returned.
"""

import json
from pathlib import Path
from typing import Any, Dict, List, Optional


AREAS = {"cut", "motion", "footage", "text", "colour", "sound", "process"}
STATUSES = {"approved", "proposed"}
KINDS = {"hard", "suggest"}

BUILTIN: Dict[str, Any] = {
    "version": "1.0.0",
    "traits": [
        {"id": "T01", "area": "cut", "when": {}, "kind": "hard", "status": "approved",
         "rule": "Between two sentences at most 0.30 s of air (target 0.15 s), every word fully audible.",
         "params": {"sentence_target": 0.15, "sentence_ceiling": 0.30}},
        {"id": "T02", "area": "cut", "when": {}, "kind": "hard", "status": "approved",
         "rule": "Between words inside a sentence at most 0.12 s unless it is a deliberate beat.",
         "params": {"word_ceiling": 0.12}},
        {"id": "T05", "area": "cut", "when": {}, "kind": "hard", "status": "approved",
         "rule": "No breather before the first word.", "params": {"start_breather": 0.0}},
        {"id": "T06", "area": "cut", "when": {}, "kind": "hard", "status": "approved",
         "rule": "Cut stray non-speech between sentences: murmurs, half-words, clicks, ums and ahs.", "params": {}},
        {"id": "T07", "area": "cut", "when": {}, "kind": "hard", "status": "approved",
         "rule": "Remove repeats and false starts, keep the best (last) take; an intentional stutter stays.", "params": {}},
        {"id": "T08", "area": "cut", "when": {}, "kind": "hard", "status": "approved",
         "rule": "Never eat a word's last consonant while tightening: audible first, tight second.", "params": {}},
    ],
}

_REQUIRED = ("id", "area", "rule", "status")


def validate_traits(data: Any) -> List[str]:
    """Return a list of error strings; empty means valid."""
    if not isinstance(data, dict) or not isinstance(data.get("traits"), list):
        return ["top level must be an object with a 'traits' list"]
    errs: List[str] = []
    seen = set()
    for i, t in enumerate(data["traits"]):
        if not isinstance(t, dict):
            errs.append(f"traits[{i}] is not an object")
            continue
        for k in _REQUIRED:
            if k not in t:
                errs.append(f"traits[{i}] ({t.get('id', '?')}) missing '{k}'")
        if t.get("id") in seen:
            errs.append(f"duplicate id {t.get('id')}")
        seen.add(t.get("id"))
        if "area" in t and t["area"] not in AREAS:
            errs.append(f"{t.get('id')}: unknown area {t['area']!r}")
        if "status" in t and t["status"] not in STATUSES:
            errs.append(f"{t.get('id')}: unknown status {t['status']!r}")
        if t.get("kind", "suggest") not in KINDS:
            errs.append(f"{t.get('id')}: unknown kind {t.get('kind')!r}")
        if not isinstance(t.get("when", {}), dict):
            errs.append(f"{t.get('id')}: 'when' must be an object")
    return errs


def _read(path: Path) -> Optional[Dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError):
        return None
    return data if not validate_traits(data) else None


def load_traits(path: Optional[Path] = None) -> Dict[str, Any]:
    """Traits document. An explicit path is used alone; otherwise state copy, framework copy, built-in.
    The returned dict carries `_source` (file path or 'builtin')."""
    candidates = [Path(path)] if path is not None else []
    for p in candidates:
        data = _read(p)
        if data is not None:
            return {**data, "_source": str(p)}
    return {**BUILTIN, "_source": "builtin"}


def _applies(when: Dict[str, Any], tags: Dict[str, Any]) -> bool:
    for key, want in (when or {}).items():
        have = tags.get(key)
        if want == "*":
            if have is None:
                return False
        elif isinstance(want, list):
            if have not in want:
                return False
        elif have != want:
            return False
    return True


def match(tags: Dict[str, Any], area: Optional[str] = None, include_proposed: bool = False,
          path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Traits whose `when` fits `tags`, most specific first. Proposed traits only if asked."""
    out = []
    for t in load_traits(path)["traits"]:
        if t["status"] != "approved" and not include_proposed:
            continue
        if area and t["area"] != area:
            continue
        if _applies(t.get("when", {}), tags):
            out.append(t)
    out.sort(key=lambda t: -len(t.get("when", {})))
    return out


def gap_limits(channel: Optional[str] = None, path: Optional[Path] = None) -> Dict[str, Any]:
    """Cut limits in seconds for a channel ('builds', 'life', None). General traits first, specific override."""
    limits: Dict[str, Any] = {"pivot_allowance": 0.0}
    tags = {"channel": channel} if channel else {}
    for t in reversed(match(tags, area="cut", path=path)):
        limits.update(t.get("params", {}))
    limits["source"] = load_traits(path)["_source"]
    return limits
