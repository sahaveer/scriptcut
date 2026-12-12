"""
Algorithmic Retake & Stutter Detector for Drift AI Studio
Retake / false-start detector.

Eliminates:
1. Immediate single-word stutters ('and and' -> drop first)
2. Immediate N-gram repeats ('like we like we' -> drop first instance)
3. Abandoned sentence prefixes with later clean retries
4. Trailing filler words before thinking pauses
"""

import re
from typing import List, Dict, Any, Set, Tuple

CONTRACTION_STEMS = {
    "im": "i", "ive": "i", "id": "i", "ill": "i",
    "youre": "you", "youve": "you", "youd": "you", "youll": "you",
    "were": "we", "weve": "we",
    "theyre": "they", "theyve": "they",
    "hes": "he", "shes": "she",
    "its": "it", "thats": "that",
    "theres": "there", "whats": "what",
    "dont": "do", "doesnt": "does", "didnt": "did",
    "cant": "can", "couldnt": "could",
    "wont": "will", "wouldnt": "would",
    "havent": "have", "hasnt": "has", "hadnt": "had",
}

def normalize_word(text: str) -> str:
    """Strip punctuation and lowercase for robust phonetic comparison with contraction expansion."""
    if not text:
        return ""
    clean = re.sub(r"[^\w]", "", text).lower()
    return CONTRACTION_STEMS.get(clean, clean)

def detect_retakes(words: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Analyze word tokens from Whisper transcript to identify stutters, false starts,
    and abandoned prefix retakes.
    
    words: List of word dicts containing:
      - 'id': int
      - 'word': str
      - 'start': float
      - 'end': float
      - 'is_deleted': bool
    """
    if not words:
        return {"flagged_word_ids": [], "retakes": [], "count": 0}

    # Filter to words that are currently kept
    active_tokens = [(i, w) for i, w in enumerate(words) if not w.get("is_deleted")]
    if not active_tokens:
        return {"flagged_word_ids": [], "retakes": [], "count": 0}

    n_tokens = len(active_tokens)
    norms = [normalize_word(w["word"]) for _, w in active_tokens]
    
    flagged_indices: Set[int] = set()
    retake_records: List[Dict[str, Any]] = []

    # -------------------------------------------------------------
    # Pass 1: Multi-word N-gram Prefix Retake Detection (N=8 down to 2)
    # Catches: full sentence retakes (e.g. '6.3 billion dollars...' across 33 words),
    # false starts ('I'm just really...' -> 'I've just received...'), and repeated takes.
    # -------------------------------------------------------------
    i = 0
    while i < n_tokens:
        if i in flagged_indices or not norms[i]:
            i += 1
            continue

        matched = False
        for N in range(min(8, n_tokens - i), 1, -1):
            prefix = tuple(norms[i:i + N])
            if any(not term for term in prefix):
                continue

            # Adaptive search window based on N-gram uniqueness:
            # N >= 4: look up to 55 tokens ahead (catches full 30-word sentence retakes!)
            # N == 3: look up to 30 tokens ahead
            # N == 2: look up to 14 tokens ahead
            if N >= 4:
                max_window = 55
            elif N == 3:
                max_window = 30
            else:
                max_window = 14

            search_limit = min(i + N + max_window, n_tokens - N + 1)
            for j in range(i + N, search_limit):
                candidate = tuple(norms[j:j + N])
                if candidate == prefix:
                    gap_before_retry = active_tokens[j][1]["start"] - active_tokens[j - 1][1]["end"]
                    retry_word_dur = active_tokens[j][1]["end"] - active_tokens[j][1]["start"]
                    words_between = j - i

                    # Plausible restart:
                    # 1. Immediate repeat (words_between == N)
                    # 2. Preceded by hesitation/pause (>= 0.20s)
                    # 3. Elongated retry word (>= 0.55s)
                    # 4. Long matching sequence (N >= 4 across up to 45 words)
                    # 5. Medium matching sequence (N >= 3 with pause)
                    is_plausible = (
                        (words_between <= 12 and words_between == N) or
                        (gap_before_retry >= 0.20) or
                        (retry_word_dur >= 0.55) or
                        (N >= 4 and words_between <= 45) or
                        (N >= 3 and words_between <= 25 and gap_before_retry >= 0.15)
                    )

                    if is_plausible:
                        dropped_ids = []
                        phrase_tokens = []
                        # Flag all words from i up to j (the false start / repeated take)
                        for k in range(i, j):
                            flagged_indices.add(k)
                            orig_idx, w_dict = active_tokens[k]
                            dropped_ids.append(w_dict["id"])
                            phrase_tokens.append(w_dict["word"])

                        retake_records.append({
                            "type": "abandoned_prefix" if (j - i) >= 3 else "ngram_repeat",
                            "text": " ".join(phrase_tokens),
                            "word_ids": dropped_ids,
                            "start": active_tokens[i][1]["start"],
                            "end": active_tokens[j - 1][1]["end"],
                            "clean_retry_start": active_tokens[j][1]["start"]
                        })
                        matched = True
                        i = j - 1
                        break
            if matched:
                break
        i += 1

    # -------------------------------------------------------------
    # Pass 2: Immediate Single-Word Adjacent Stutters
    # Catches: 'and and', 'the the', 'so so', 'I I'
    # Keep the second instance (closer to following words); drop the first.
    # -------------------------------------------------------------
    for i in range(n_tokens - 1):
        if i in flagged_indices or (i + 1) in flagged_indices:
            continue
        
        w1_norm = norms[i]
        w2_norm = norms[i + 1]
        
        if w1_norm and w1_norm == w2_norm:
            # Check gap between repetitions (< 0.6s is almost always a vocal stutter)
            gap = active_tokens[i + 1][1]["start"] - active_tokens[i][1]["end"]
            if gap < 0.6:
                flagged_indices.add(i)
                orig_idx, w_dict = active_tokens[i]
                retake_records.append({
                    "type": "stutter",
                    "text": w_dict["word"],
                    "word_ids": [w_dict["id"]],
                    "start": w_dict["start"],
                    "end": w_dict["end"]
                })

    # -------------------------------------------------------------
    # Pass 3: Pre-Pause Trailing Filler & Connector Words (INV-009)
    # Catches: isolated hesitations before thinking pauses
    # -------------------------------------------------------------
    FILLER_WORDS = {"um", "uh", "er", "ah", "like", "so"}
    CONNECTOR_WORDS = {"and", "but", "or", "so", "then", "because", "if"}
    for i in range(n_tokens - 1):
        if i in flagged_indices:
            continue
        w_norm = norms[i]
        gap_after = active_tokens[i + 1][1]["start"] - active_tokens[i][1]["end"]
        gap_before = (active_tokens[i][1]["start"] - active_tokens[i - 1][1]["end"]) if i > 0 else 0.0
        
        is_filler = (w_norm in FILLER_WORDS and gap_after > 0.40)
        # Abandoned connector false start (INV-009): orphan "and/but/so..." before a
        # thinking pause >= 0.65s, OR isolated between two >= 0.45s pauses on both sides.
        # Threshold matches AGENTS.md / MODEL_FEATURE_LOCKS.md so legitimate conjunctions
        # with a normal breath (~0.3s) are preserved and not over-pruned.
        is_abandoned_connector = (w_norm in CONNECTOR_WORDS and (gap_after >= 0.65 or (gap_before >= 0.45 and gap_after >= 0.45)))

        if is_filler or is_abandoned_connector:
            flagged_indices.add(i)
            orig_idx, w_dict = active_tokens[i]
            retake_records.append({
                "type": "abandoned_connector" if is_abandoned_connector else "trailing_filler",
                "text": w_dict["word"],
                "word_ids": [w_dict["id"]],
                "start": w_dict["start"],
                "end": w_dict["end"]
            })

    all_flagged_word_ids = [active_tokens[idx][1]["id"] for idx in sorted(flagged_indices)]

    return {
        "count": len(all_flagged_word_ids),
        "flagged_word_ids": all_flagged_word_ids,
        "retakes": retake_records
    }

def prune_retakes(project: Any, word_ids: List[int] = None) -> Dict[str, Any]:
    """
    Commit auto-deletion of flagged retakes into the project timeline.
    If word_ids is None, runs detect_retakes and drops all identified.
    """
    if word_ids is None:
        detection = detect_retakes(project.words)
        word_ids = detection["flagged_word_ids"]
    
    if not word_ids:
        return {"success": True, "pruned_count": 0, "message": "No retakes found"}

    id_set = set(word_ids)
    pruned_count = 0
    for w in project.words:
        if w["id"] in id_set and not w.get("is_deleted"):
            w["is_deleted"] = True
            w["delete_reason"] = "repeated_take"
            pruned_count += 1
            
    return {
        "success": True,
        "pruned_count": pruned_count,
        "word_ids": word_ids
    }
