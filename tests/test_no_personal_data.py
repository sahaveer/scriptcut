"""No personal names, brands, drive paths or key names in the public repo.

The forbidden strings are base64-encoded here so this file does not trip its own check.
"""
import base64
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_ENCODED = [
    "U2FoYXZlZXI=", "U2FoYQ==", "SG9ybW96aQ==", "Tml2ZWRhbg==", "RDpc", "QzpcVXNlcnM=",
    "Y2xvdWR2ZWVy", "T1BFTlJPVVRFUg==", "Q3VyaW91cyBNYXJpbmVy", "VHlwaW5nIFdpemFyZA==",
    "U2hhcGUgWW91ciBEcmVhbXM=", "VmlkZW9FZGl0b3JQcm9qZWN0cw==", "RHJpZnRBSVN0dWRpb1dvcms=",
    "UHljaGFybVByb2plY3Rz", "YXJhamVzcXVl", "a2FsbGF3YXk=", "bmF0ZWhlcms=",
]
FORBIDDEN = [base64.b64decode(s).decode() for s in _ENCODED]
# The public repo's own address (release mirror URLs) names its GitHub owner; that one prefix is allowed.
ALLOWED = ["github.com/" + FORBIDDEN[0].lower() + "/scriptcut/"]
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".woff", ".woff2", ".ttf", ".mp4",
          ".mp3", ".wav", ".m4a", ".zip", ".exe", ".dll", ".pyc", ".npy"}


def repo_files():
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
                         cwd=ROOT, capture_output=True, check=True).stdout
    for name in out.decode("utf-8").split("\0"):
        if name and Path(name).suffix.lower() not in BINARY and (ROOT / name).is_file():
            yield name


def test_forbidden_list_is_decoded():
    assert len(FORBIDDEN) == len(_ENCODED) and all(FORBIDDEN)


def test_no_personal_strings_in_repo():
    hits = []
    for name in repo_files():
        raw = (ROOT / name).read_text(encoding="utf-8", errors="replace")
        text = raw.lower()
        for allowed in ALLOWED:
            text = text.replace(allowed, "")
        for word in FORBIDDEN:
            # drive paths are matched exactly (so an ordinary "failed:" plus newline escape is not a drive);
            # everything else ignores case
            found = (word in raw) if chr(92) in word else (word.lower() in text)
            if found:
                hits.append(f"{name}: {word[:2]}…")
    assert not hits, "personal strings found -\n" + "\n".join(hits)
