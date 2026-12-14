"""Check an active local Markdown claim without writing files."""

from pathlib import Path
import argparse
import hashlib
import re


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def field(text, label):
    values = re.findall(
        r"^" + label + r":[ \t]*(.*)$", text, re.MULTILINE | re.IGNORECASE
    )
    require(len(values) == 1, f"Expected one {label} field")
    return values[0].strip().strip("`")


def check(unit, run, snapshot):
    root = Path.cwd().resolve()
    for path in (unit, run, snapshot):
        require(
            path.resolve().is_relative_to(root) and path.is_file(),
            "Expected project-local files",
        )

    def points(value, target, source):
        link = re.fullmatch(r"\[[^]]*\]\(([^)]+)\)", value)
        value = link.group(1) if link else value
        return any(
            (base / value).resolve() == target.resolve()
            for base in (root, source.parent)
        )

    u, r = unit.read_text(), run.read_text()
    require(
        points(field(u, "Run"), run, unit) and points(field(r, "Unit"), unit, run),
        "Broken reciprocal links",
    )
    for record in (u, r):
        require(
            field(record, "Status").lower() == "active", "Both records must be active"
        )
    owner = field(r, "Owner")
    require(owner.lower() not in ("", "none", "unassigned"), "Run is unowned")
    if re.search("^Owner:", u, re.M | re.I):
        require(field(u, "Owner") == owner, "Different owners")
    contract = field(r, "Contract")
    sha = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    require(
        sha in contract
        and any(
            str(path) in contract
            for path in (snapshot.resolve(), snapshot.resolve().relative_to(root))
        ),
        "Wrong contract path or digest",
    )
    return f"Active pair verified. Contract SHA-256 {sha}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("unit", "run", "snapshot"):
        parser.add_argument(name, type=Path)
    try:
        print(check(**vars(parser.parse_args())))
    except (OSError, ValueError) as error:
        parser.exit(1, f"{error}\n")
