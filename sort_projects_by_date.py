"""Reorder project entries by start_date (desc), then end_date (desc)."""
import re
from pathlib import Path

BASE = Path(__file__).resolve().parent

YAML_GLOBS = [
    "Candidate*.yaml",
    "K_Candidate_S_CV.yaml",
    "Candidate_Apple.yaml",
    "Candidate_Name_Apple_AIML_CV.yaml",
    "Candidate_Name_Apple_Maps_CV.yaml",
    "Candidate_Name_Apple_HumanPerception_CV.yaml",
    "Candidate_Name_Apple_MLIA_CV.yaml",
    "Candidate_Name_Apple_GPU_CV.yaml",
    "Candidate_Name_OpenAI_CV.yaml",
    "resumes/Candidate*.yaml",
]

BLOCK_START = re.compile(r"^      - name:", re.MULTILINE)
ENTRY_START = re.compile(r"^- name:", re.MULTILINE)


def parse_date(ym: str) -> tuple[int, int]:
    y, m = ym.strip().split("-")
    return int(y), int(m)


def normalize_block(block: str) -> str:
    lines = block.strip().splitlines()
    if not lines:
        return block
    first = lines[0].lstrip()
    if first.startswith("- name:"):
        lines[0] = "      " + first
    return "\n".join(lines)


def split_project_blocks(projects_body: str) -> list[str]:
    body = projects_body.strip()
    if not body:
        return []
    starts = [m.start() for m in BLOCK_START.finditer(body)]
    starts += [m.start() for m in ENTRY_START.finditer(body) if m.start() not in starts]
    starts = sorted(set(starts))
    if not starts:
        return []
    blocks = []
    for i, pos in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(body)
        blocks.append(normalize_block(body[pos:end]))
    return blocks


def project_sort_key(block: str) -> tuple[int, int, int, int]:
    end_m = re.search(r"end_date:\s*(\d{4}-\d{2})", block)
    start_m = re.search(r"start_date:\s*(\d{4}-\d{2})", block)
    end = parse_date(end_m.group(1)) if end_m else (0, 0)
    start = parse_date(start_m.group(1)) if start_m else (0, 0)
    return (*start, *end)


def reorder_file(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    m = re.search(
        r"(    projects:\n)([\s\S]*?)(\n    skills:|\n    achievements:)",
        text,
    )
    if not m:
        return False
    prefix, body, suffix = m.group(1), m.group(2), m.group(3)
    blocks = split_project_blocks(body)
    if len(blocks) < 2:
        return False
    sorted_blocks = sorted(blocks, key=project_sort_key, reverse=True)
    new_body = "\n\n".join(sorted_blocks) + "\n"
    new_text = text[: m.start()] + prefix + new_body + suffix + text[m.end() :]
    if new_text == text:
        return False
    path.write_text(new_text, encoding="utf-8")
    return True


def main() -> None:
    seen: set[str] = set()
    changed = []
    for pattern in YAML_GLOBS:
        for path in sorted(BASE.glob(pattern)):
            if "BATTULA" in path.name or path.name in seen:
                continue
            seen.add(path.name)
            if reorder_file(path):
                changed.append(path.name)
    for name in changed:
        print(f"Sorted projects: {name}")
    if not changed:
        print("No files changed.")


if __name__ == "__main__":
    main()
