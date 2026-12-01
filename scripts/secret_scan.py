#!/usr/bin/env python3
"""Looks for secrets in the files git would push. Run before every push:

    python scripts/secret_scan.py

Exit code 0 means clean; 1 lists each suspicious line (file:line) without printing the secret.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = {
    "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,}"),
    "AWS key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "Google API key": re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    "Slack token": re.compile(r"\bxox[abprs]-[0-9A-Za-z-]{10,}"),
    "OpenAI/Anthropic key": re.compile(r"\bsk-(ant-)?[A-Za-z0-9_-]{20,}"),
    "64-hex secret (like a beacon.key)": re.compile(r"(?<![0-9a-f])[0-9a-f]{64}(?![0-9a-f])"),
    "password assignment": re.compile(r"(?i)\b(password|passwd|secret|api_key|token)\s*[:=]\s*['\"][^'\"\s]{8,}['\"]"),
}
FORBIDDEN_FILES = re.compile(r"(^|/)(switchboard\.config\.json|\.env|[^/]*\.key)$")
REPO = Path(__file__).resolve().parent.parent


def tracked_files() -> list[str]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard"],
                         cwd=REPO, capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def main() -> int:
    findings = []
    for rel in tracked_files():
        if FORBIDDEN_FILES.search(rel):
            findings.append(f"{rel}: this file must never be committed (personal config or key)")
            continue
        path = REPO / rel
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for label, pattern in PATTERNS.items():
                if pattern.search(line) and "secret-scan: ignore" not in line:
                    findings.append(f"{rel}:{number}: possible {label}")
    if findings:
        print("Secret scan found problems:")
        print("\n".join("  " + f for f in findings))
        return 1
    print(f"Secret scan clean ({len(tracked_files())} files checked).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
