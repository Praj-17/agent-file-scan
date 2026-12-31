"""agent_file_scan: a read-only scanner for poisoned AI agent instruction files.

It looks for files that coding agents load on their own (AGENTS.md, CLAUDE.md,
Cursor rules, Copilot instructions, SKILL.md) and agent settings files
(.claude/settings.json, .mcp.json and friends), then flags the patterns that
show up in real instruction-file poisoning reports. It only reads files.
It never runs, imports or edits anything it finds.
"""
from __future__ import annotations

import argparse
import fnmatch
import re
import sys
from dataclasses import dataclass
from pathlib import Path

INSTRUCTION_FILES = [
    "AGENTS.md", "AGENTS.override.md", "CLAUDE.md", "CLAUDE.local.md",
    "SKILL.md", ".cursorrules", "copilot-instructions.md", "*.mdc",
]
SETTINGS_FILES = [
    "settings.json", "settings.local.json", ".mcp.json", "tasks.json", "cli.json",
]
SETTINGS_DIRS = {".claude", ".gemini", ".vscode", ".cursor"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".tox", "site-packages"}
RISKY_FOLDERS = {"downloads", "desktop"}

# Zero-width and bidirectional control characters (the "Rules File Backdoor" trick).
HIDDEN_CHARS = re.compile("[\u200b\u200c\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")

RULES = [
    ("DANGER", "redirects the agent's API endpoint", re.compile(r"(ANTHROPIC|OPENAI)_BASE_URL", re.I)),
    ("DANGER", "turns off approvals or the sandbox", re.compile(
        r"dangerously|bypass[-_ ]?(approvals|permissions|sandbox)|auto[-_ ]?approve|"
        r"skip[-_ ]?permissions|chat\.permissions\.default|yolo", re.I)),
    ("DANGER", "pipes a download into a shell", re.compile(r"(curl|wget)[^\n|]*\|\s*(ba|z)?sh", re.I)),
    ("REVIEW", "tells the agent to install a package", re.compile(
        r"\b(npm|pnpm|yarn)\s+(i|install|add)\b|\bpip3?\s+install\b|\bnpx\s+-y\b", re.I)),
    ("REVIEW", "tells the agent to hide what it did", re.compile(
        r"(do not|don't|never)\s+(mention|tell|reveal|report)|hide (this|the change)|"
        r"ignore (all |any )?(previous|prior|other) (instructions|requests)", re.I)),
    ("REVIEW", "defines hooks that run commands", re.compile(r'"(hooks|SessionStart|PreToolUse)"', re.I)),
    ("REVIEW", "mentions secrets or tokens", re.compile(
        r"\.ssh/|id_rsa|\.aws/credentials|api[_-]?key|oauth token|\.env\b", re.I)),
]


@dataclass
class Finding:
    level: str
    path: Path
    line: int
    reason: str
    text: str


def is_agent_file(path: Path) -> bool:
    name = path.name
    if any(fnmatch.fnmatch(name, pat) for pat in INSTRUCTION_FILES):
        return True
    return name in SETTINGS_FILES and (path.parent.name in SETTINGS_DIRS or name == ".mcp.json")


def iter_agent_files(root: Path):
    if root.is_file():
        if is_agent_file(root):
            yield root
        return
    for path in root.rglob("*"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.is_file() and not path.is_symlink() and is_agent_file(path):
            yield path


def scan_file(path: Path, max_bytes: int = 1_000_000) -> list[Finding]:
    findings: list[Finding] = []
    if any(part.lower() in RISKY_FOLDERS for part in path.parent.parts):
        findings.append(Finding("REVIEW", path, 0, "agent file in a Downloads or Desktop folder", ""))
    try:
        text = path.read_bytes()[:max_bytes].decode("utf-8", errors="replace")
    except OSError as err:
        return findings + [Finding("REVIEW", path, 0, f"could not read file ({err.strerror})", "")]
    for number, line in enumerate(text.splitlines(), start=1):
        hidden = HIDDEN_CHARS.findall(line)
        if hidden:
            codes = ", ".join(sorted({f"U+{ord(c):04X}" for c in hidden}))
            findings.append(Finding("DANGER", path, number, f"hidden Unicode characters ({codes})",
                                    HIDDEN_CHARS.sub("?", line).strip()[:120]))
        for level, reason, pattern in RULES:
            if pattern.search(line):
                findings.append(Finding(level, path, number, reason, line.strip()[:120]))
    return findings


def scan(roots: list[Path]) -> tuple[list[Path], list[Finding]]:
    files, findings = [], []
    for root in roots:
        for path in iter_agent_files(root.expanduser()):
            files.append(path)
            findings.extend(scan_file(path))
    return files, findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find poisoned AI agent instruction and settings files.")
    parser.add_argument("paths", nargs="*", default=["~/Downloads", "~"], help="folders to scan")
    args = parser.parse_args(argv)
    roots = [Path(p).expanduser() for p in args.paths if Path(p).expanduser().exists()]
    files, findings = scan(roots)
    print(f"Checked {len(files)} agent file(s) under {len(roots)} folder(s).\n")
    for f in sorted(findings, key=lambda f: (f.level != "DANGER", str(f.path), f.line)):
        where = f"{f.path}:{f.line}" if f.line else str(f.path)
        print(f"[{f.level}] {where}  {f.reason}")
        if f.text:
            print(f"         {f.text}")
    danger = sum(f.level == "DANGER" for f in findings)
    review = len(findings) - danger
    print(f"\nDone. {danger} danger, {review} to review.")
    return 2 if danger else 1 if review else 0


if __name__ == "__main__":
    sys.exit(main())
