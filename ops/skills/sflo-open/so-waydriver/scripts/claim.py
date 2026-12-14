"""Create one fresh local Waydriver claim. Existing records always require inspection."""

import argparse
import hashlib
from pathlib import Path
import re


def claim(root, effort, key, owner, acceptance):
    if root.resolve() != Path.cwd().resolve():
        raise ValueError("Run from the target root and supply its absolute path")
    if (
        not root.is_absolute()
        or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", effort)
        or not re.fullmatch(r"\d\d-[a-z0-9][a-z0-9-]*", key)
    ):
        raise ValueError("Expected absolute root, plain effort and NN-slug")
    if not owner.strip() or "\n" in owner or not acceptance.strip():
        raise ValueError("Provide owner and accepted requirements")
    unit = Path(".scratch") / effort / "delivery" / (key + ".md")
    folder = Path(".scratch/.sflo") / key
    run = folder / "run.md"
    snapshot = folder / "contract.md"
    for path in (unit, folder):
        for part in (path, *path.parents):
            if part.is_symlink():
                raise ValueError("Linked record path requires manual review")
        if path.exists():
            raise FileExistsError(f"Inspect existing binding at {path}")
    unit.parent.mkdir(parents=True, exist_ok=True)
    # Serialize same-number claims even if two conductors chose different slugs.
    lock = unit.parent / ("." + key[:2] + ".claim")
    lock.mkdir(exist_ok=False)
    try:
        return write_pair(unit, folder, run, snapshot, key, owner, acceptance)
    finally:
        lock.rmdir()


def write_pair(unit, folder, run, snapshot, key, owner, acceptance):
    if list(unit.parent.glob(key[:3] + "*.md")):
        raise FileExistsError("Unit number already exists in this effort")
    folder.mkdir(parents=True, exist_ok=False)

    def create(path, body):
        with path.open("x", encoding="utf-8") as f:
            f.write(body)

    create(snapshot, acceptance)
    digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    create(
        unit,
        f"# {key}\nStatus: active\nOwner: {owner}\nBlocked by: none\nAcceptance: {snapshot}\nRun: {run}\nCandidate: pending\nEvidence: pending\n",
    )
    create(
        run,
        f"""# {key}
Executor: markdown
Unit: {unit}
Contract: {digest} {snapshot}

## Execution
Status: active
Owner: {owner}
Candidate: not yet produced
Next: verify the binding and implement the accepted change
Resources: unknown

## Checks and repairs
Pending
""",
    )
    if (
        f"Run: {run}" not in unit.read_text().splitlines()
        or f"Unit: {unit}" not in run.read_text().splitlines()
        or f"Contract: {hashlib.sha256(snapshot.read_bytes()).hexdigest()} {snapshot}"
        not in run.read_text().splitlines()
    ):
        raise RuntimeError(
            "Binding verification failed. Inspect partial claim before proceeding."
        )
    return unit, run


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    for field in ("effort", "key", "owner", "acceptance"):
        parser.add_argument(field)
    for path in claim(**vars(parser.parse_args())):
        print(path)
