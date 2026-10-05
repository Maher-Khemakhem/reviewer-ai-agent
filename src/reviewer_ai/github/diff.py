import re
from collections import OrderedDict

from reviewer_ai.domain.models import ChangedFile, ChangedLine

_HUNK = re.compile(r"^@@ -(?:\d+)(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_changed_files(diff: str) -> list[ChangedFile]:
    """Extract new-side added lines from a unified Git diff."""

    files: OrderedDict[str, list[ChangedLine]] = OrderedDict()
    current_file: str | None = None
    new_line: int | None = None

    for raw_line in diff.splitlines():
        if raw_line.startswith("diff --git "):
            current_file = None
            new_line = None
            continue
        if raw_line.startswith("+++ "):
            candidate = raw_line[4:].strip()
            if candidate == "/dev/null":
                current_file = None
            else:
                current_file = candidate.removeprefix("b/")
                files.setdefault(current_file, [])
            continue
        hunk = _HUNK.match(raw_line)
        if hunk:
            new_line = int(hunk.group(1))
            continue
        if current_file is None or new_line is None:
            continue
        if raw_line.startswith("+") and not raw_line.startswith("+++"):
            files[current_file].append(
                ChangedLine(file=current_file, line=new_line, content=raw_line[1:])
            )
            new_line += 1
        elif raw_line.startswith("-") and not raw_line.startswith("---"):
            continue
        elif raw_line.startswith("\\ No newline at end of file"):
            continue
        else:
            new_line += 1

    return [ChangedFile(path=path, added_lines=tuple(lines)) for path, lines in files.items()]


def is_changed_line(changed_files: list[ChangedFile], path: str, line: int) -> bool:
    normalized = path.replace("\\", "/").removeprefix("./")
    return any(
        changed.path == normalized and any(item.line == line for item in changed.added_lines)
        for changed in changed_files
    )
