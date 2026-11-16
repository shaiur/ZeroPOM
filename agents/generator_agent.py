"""Generator agent: PRD -> STD -> JSON plan candidates.

    python -m agents.generator_agent --prd prd/zeropom_demo_prd.md [--req REQ-ID ...]

Context budget (hard caps, enforced in code): a PRD chunk is at most MAX_REQUIREMENT_CHARS,
a generated STD at most MAX_STD_CHARS, the list of existing test ids at most MAX_EXISTING_IDS
names and MAX_EXISTING_IDS_CHARS characters, a plan sent back for a retry at most MAX_PLAN_CHARS
and its error lines at most MAX_ERROR_CHARS. llm.complete() adds the overall 16,000 character cap.
"""

import re
from pathlib import Path

MAX_REQUIREMENT_CHARS = 4_000

_REQ_HEADING = re.compile(r"^### (REQ-[A-Z0-9-]+): (.+?)\s*$")
_ANY_REQ_HEADING = re.compile(r"^### REQ")
_ANY_HEADING = re.compile(r"^#{1,3} ")


def split_prd(text: str) -> list[dict]:
    """One dict per requirement: {"id", "title", "text"}, parsed from '### REQ-...: title' headings.

    A requirement's text runs to the next heading of level 1-3. Raises ValueError for a malformed
    or duplicate requirement heading, for no requirements at all, or for a chunk over the cap.
    """
    chunks: list[dict] = []
    current: list[str] | None = None
    for number, line in enumerate(text.splitlines(), start=1):
        if _ANY_REQ_HEADING.match(line):
            heading = _REQ_HEADING.match(line)
            if heading is None:
                raise ValueError(f"PRD line {number}: malformed requirement heading {line!r}; use '### REQ-<AREA>-<NN>: <title>'")
            if any(chunk["id"] == heading[1] for chunk in chunks):
                raise ValueError(f"PRD line {number}: requirement {heading[1]} appears twice")
            current = [line]
            chunks.append({"id": heading[1], "title": heading[2], "lines": current})
        elif _ANY_HEADING.match(line):
            current = None
        elif current is not None:
            current.append(line)

    if not chunks:
        raise ValueError("the PRD has no requirements; expected headings like '### REQ-AUTH-01: <title>'")
    requirements = []
    for chunk in chunks:
        body = "\n".join(chunk["lines"]).strip()
        if len(body) > MAX_REQUIREMENT_CHARS:
            raise ValueError(
                f"{chunk['id']} is {len(body)} characters; the limit is {MAX_REQUIREMENT_CHARS}. Split the requirement"
            )
        requirements.append({"id": chunk["id"], "title": chunk["title"], "text": body})
    return requirements


def read_prd(path) -> list[dict]:
    """split_prd on a PRD file."""
    return split_prd(Path(path).read_text(encoding="utf-8"))
