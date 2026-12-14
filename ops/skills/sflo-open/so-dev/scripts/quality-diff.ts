#!/usr/bin/env bun
/** Diff-scoped CRAP evidence. No global average; null means unknown, never zero. */
import {
  readFileSync,
  writeFileSync,
  realpathSync,
  lstatSync,
  existsSync,
} from "node:fs";
import { resolve, relative, isAbsolute } from "node:path";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
export type Measurement = {
  id: string;
  path: string;
  startLine: number;
  endLine: number;
  fileSha256: string;
  complexity: number | null;
  coverage: number | null;
  status?: string;
};
export type Snapshot = {
  schemaVersion: 1;
  method: string;
  inventory: "complete" | "partial";
  provenance: {
    coverage: string;
    complexity: string;
    sourceBinding: "verified" | "unverified";
    inputManifest?: Record<string, string>;
    inputScope?: InputScope;
    [key: string]: unknown;
  };
  functions: Measurement[];
};
export type InputScope = { kind: "git-files" | "swift-git"; prefix: string };
export type Hunk = {
  oldStart: number;
  oldCount: number;
  newStart: number;
  newCount: number;
};
export type Change = {
  status: string;
  oldPath: string | null;
  newPath: string | null;
  hunks: Hunk[];
};
export const sha256 = (s: string | Buffer) =>
  createHash("sha256").update(s).digest("hex");
const git = (root: string, args: string[]) =>
  execFileSync("git", ["-C", root, ...args], {
    encoding: "utf8",
    maxBuffer: 64 * 1024 * 1024,
  });
export function safePath(path: string) {
  if (
    !path ||
    isAbsolute(path) ||
    path.split("/").some((p) => p === ".." || p === "." || !p) ||
    path.includes("\0")
  )
    throw new Error(`Expected repository-relative path: ${path}`);
  return path;
}
function revision(root: string, ref: string) {
  if (!ref || ref.startsWith("-") || ref.includes("\0"))
    throw new Error("Invalid Git reference");
  return git(root, [
    "rev-parse",
    "--verify",
    "--end-of-options",
    `${ref}^{commit}`,
  ]).trim();
}
function localContent(root: string, path: string) {
  safePath(path);
  const location = resolve(root, path);
  if (lstatSync(location).isSymbolicLink())
    throw new Error(`Symlink source is unsupported: ${path}`);
  const actual = realpathSync(location),
    rel = relative(realpathSync(root), actual);
  if (rel === ".." || rel.startsWith("../") || isAbsolute(rel))
    throw new Error("Source escapes repository");
  return readFileSync(actual);
}
export function sourceAt(root: string, ref: string, path: string): Buffer {
  safePath(path);
  if (!ref || ref.startsWith("-") || ref.includes("\0"))
    throw new Error("Invalid source reference");
  return ref === "WORKTREE"
    ? localContent(root, path)
    : execFileSync("git", ["-C", root, "show", `${ref}:${path}`], {
        maxBuffer: 64 * 1024 * 1024,
      });
}
function inInputScope(path: string, scope: InputScope) {
  safePath(path);
  if (scope.prefix && !path.startsWith(scope.prefix + "/")) return false;
  if (scope.kind === "swift-git")
    return path.endsWith(".swift") || /(^|\/)Package\.resolved$/.test(path);
  return !path
    .split("/")
    .some(
      (segment) =>
        [
          ".git",
          "node_modules",
          ".metrics",
          "coverage",
          "target",
          ".build",
          ".env",
        ].includes(segment) || segment.startsWith(".env."),
    );
}
/** Complete input inventory, including untracked files; committed blobs are read in one batch. */
export function captureInputManifest(
  root: string,
  ref: string,
  scope: InputScope,
): Record<string, string> {
  if (
    !scope ||
    !["git-files", "swift-git"].includes(scope.kind) ||
    typeof scope.prefix !== "string"
  )
    throw new Error("Invalid input scope");
  if (scope.prefix) safePath(scope.prefix);
  if (
    realpathSync(git(root, ["rev-parse", "--show-toplevel"]).trim()) !==
    realpathSync(root)
  )
    throw new Error("Input manifest root must be the Git repository root");
  if (ref === "WORKTREE") {
    const paths = [
      ...new Set(
        git(root, [
          "ls-files",
          "--cached",
          "--others",
          "--exclude-standard",
          "-z",
        ])
          .split("\0")
          .filter(Boolean),
      ),
    ]
      .filter(
        (path) =>
          inInputScope(path, scope) &&
          existsSync(resolve(root, path)) &&
          lstatSync(resolve(root, path)).isFile(),
      )
      .sort();
    return Object.fromEntries(
      paths.map((path) => [path, sha256(localContent(root, path))]),
    );
  }
  const commit = revision(root, ref);
  const entries = git(root, ["ls-tree", "-r", "-z", "--full-tree", commit])
    .split("\0")
    .filter(Boolean)
    .flatMap((record) => {
      const tab = record.indexOf("\t"),
        [mode, type, oid] = record.slice(0, tab).split(" "),
        path = record.slice(tab + 1);
      return ["100644", "100755"].includes(mode) &&
        type === "blob" &&
        inInputScope(path, scope)
        ? [{ path, oid }]
        : [];
    })
    .sort((a, b) => (a.path < b.path ? -1 : a.path > b.path ? 1 : 0));
  const ids = [...new Set(entries.map((entry) => entry.oid))];
  if (!ids.length) return {};
  const bytes = execFileSync("git", ["-C", root, "cat-file", "--batch"], {
    input: ids.join("\n") + "\n",
    maxBuffer: 512 * 1024 * 1024,
  });
  const hashes = new Map<string, string>();
  let offset = 0;
  for (const expected of ids) {
    const end = bytes.indexOf(10, offset);
    if (end < 0) throw new Error("Truncated Git batch output");
    const [oid, type, sizeText] = bytes
        .subarray(offset, end)
        .toString()
        .split(" "),
      size = Number(sizeText);
    if (
      oid !== expected ||
      type !== "blob" ||
      !Number.isSafeInteger(size) ||
      size < 0 ||
      end + 1 + size >= bytes.length
    )
      throw new Error("Invalid Git blob output");
    hashes.set(oid, sha256(bytes.subarray(end + 1, end + 1 + size)));
    offset = end + size + 2;
  }
  return Object.fromEntries(
    entries.map((entry) => [entry.path, hashes.get(entry.oid)!]),
  );
}
function inputValidity(
  root: string,
  ref: string,
  snapshot: Snapshot | undefined,
) {
  if (!snapshot) return "missing snapshot";
  const { inputManifest: expected, inputScope: scope } = snapshot.provenance;
  if (
    !expected ||
    !scope ||
    typeof expected !== "object" ||
    Array.isArray(expected)
  )
    return "missing complete input manifest or input scope";
  try {
    for (const [path, hash] of Object.entries(expected)) {
      safePath(path);
      if (typeof hash !== "string" || !/^[a-f0-9]{64}$/.test(hash))
        return "invalid input manifest hash";
    }
    const actual = captureInputManifest(root, ref, scope),
      keys = Object.keys(expected).sort(),
      actualKeys = Object.keys(actual).sort();
    if (JSON.stringify(keys) !== JSON.stringify(actualKeys))
      return "input inventory changed (added, removed, or excluded input)";
    const changed = keys.find((path) => actual[path] !== expected[path]);
    return changed ? `input hash mismatch: ${changed}` : null;
  } catch (error) {
    return `input validation failed: ${error instanceof Error ? error.message : String(error)}`;
  }
}
/** Uses NUL-delimited names, so quotes, tabs, unicode, and newlines in filenames survive. */
export function readChanges(
  root: string,
  base: string,
  head = "WORKTREE",
): Change[] {
  const before = revision(root, base),
    after = head === "WORKTREE" ? null : revision(root, head),
    refs = after ? [before, after] : [before];
  const names = git(root, [
    "diff",
    "--no-ext-diff",
    "--no-textconv",
    "--find-renames",
    "--name-status",
    "-z",
    ...refs,
    "--",
  ]).split("\0");
  const changes: Change[] = [];
  for (let i = 0; i < names.length && names[i]; ) {
    const status = names[i++][0],
      a = names[i++];
    const b = status === "R" || status === "C" ? names[i++] : a;
    if (!a || !b) throw new Error("Malformed Git name status");
    safePath(a);
    safePath(b);
    const patch = git(root, [
      "diff",
      "--no-ext-diff",
      "--no-textconv",
      "--find-renames",
      "--unified=0",
      ...refs,
      "--",
      a,
      ...(a === b ? [] : [b]),
    ]);
    const hunks = [
      ...patch.matchAll(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/gm),
    ].map((m) => ({
      oldStart: +m[1],
      oldCount: m[2] === undefined ? 1 : +m[2],
      newStart: +m[3],
      newCount: m[4] === undefined ? 1 : +m[4],
    }));
    changes.push({
      status,
      oldPath: status === "A" ? null : a,
      newPath: status === "D" ? null : b,
      hunks,
    });
  }
  if (!after) {
    for (const path of git(root, [
      "ls-files",
      "--others",
      "--exclude-standard",
      "-z",
    ])
      .split("\0")
      .filter(Boolean)) {
      let count = 0;
      try {
        const content = localContent(root, path).toString("utf8");
        count = content
          ? content.split("\n").length - (content.endsWith("\n") ? 1 : 0)
          : 0;
      } catch {}
      changes.push({
        status: "A",
        oldPath: null,
        newPath: path,
        hunks: [{ oldStart: 0, oldCount: 0, newStart: 1, newCount: count }],
      });
    }
  }
  return changes;
}
/** Zero-length edits touch either neighbor; over-selection is safer at boundaries. */
export function touches(
  start: number,
  end: number,
  hunkStart: number,
  count: number,
) {
  return count === 0
    ? start <= hunkStart + 1 && end >= hunkStart
    : start <= hunkStart + count - 1 && end >= hunkStart;
}
const testPath = (p: string) =>
  /(?:^|\/)(?:__tests__|tests?|specs?)(?:\/|$)|(?:\.test|\.spec)\.[^/]+$|Tests?\.[^/]+$|(?:^|\/)[^/]*Tests\//i.test(
    p,
  );
function validate(s: Snapshot) {
  if (
    s?.schemaVersion !== 1 ||
    !s.method ||
    !["complete", "partial"].includes(s.inventory) ||
    !s.provenance?.coverage ||
    !s.provenance?.complexity ||
    !["verified", "unverified"].includes(s.provenance?.sourceBinding) ||
    !Array.isArray(s.functions)
  )
    throw new Error("Invalid snapshot schema/provenance");
  const seen = new Set<string>();
  for (const f of s.functions) {
    safePath(f.path);
    const key = JSON.stringify([f.path, f.id]);
    if (!f.id || seen.has(key))
      throw new Error(`Duplicate or empty function identity: ${key}`);
    seen.add(key);
    if (
      !Number.isInteger(f.startLine) ||
      !Number.isInteger(f.endLine) ||
      f.startLine < 1 ||
      f.endLine < f.startLine ||
      !/^[a-f0-9]{64}$/.test(f.fileSha256) ||
      !(
        f.complexity === null ||
        (Number.isFinite(f.complexity) && f.complexity >= 1)
      ) ||
      !(
        f.coverage === null ||
        (Number.isFinite(f.coverage) && f.coverage >= 0 && f.coverage <= 1)
      )
    )
      throw new Error(`Invalid function measurement: ${key}`);
  }
}
export const crap = (complexity: number, coverage: number) =>
  complexity ** 2 * (1 - coverage) ** 3 + complexity;
export type ReportOptions = {
  root: string;
  base: string;
  head?: string;
  before?: Snapshot;
  after: Snapshot;
  impact?: string[];
  threshold?: number;
};
export function buildReport(o: ReportOptions) {
  const start = performance.now();
  validate(o.after);
  if (o.before) validate(o.before);
  const head = o.head ?? "WORKTREE",
    base = revision(o.root, o.base),
    resolvedHead = head === "WORKTREE" ? head : revision(o.root, head),
    threshold = o.threshold ?? 30;
  if (!Number.isFinite(threshold) || threshold < 0)
    throw new Error("Invalid hotspot threshold");
  const changes = readChanges(o.root, base, resolvedHead),
    impact = new Set((o.impact ?? []).map(safePath));
  const warnings: string[] = [];
  const testOnly =
    changes.length > 0 &&
    changes.every((c) => testPath(c.newPath ?? c.oldPath!));
  if (testOnly)
    warnings.push(
      "Test-only diff: source risk is not established by empty source hunks. Select impacted source with --impact and collect its coverage.",
    );
  if (!o.before)
    warnings.push(
      "No before snapshot: change deltas and newly crossed hotspots are unknown.",
    );
  if (o.after.inventory === "partial" || o.before?.inventory === "partial")
    warnings.push(
      "Partial function inventory: unlisted functions are unknown; unmatched deletions are not inferred.",
    );
  if (o.before && o.before.method !== o.after.method)
    warnings.push("Measurement methods differ; score deltas are unavailable.");
  const beforeInputReason = inputValidity(o.root, base, o.before),
    afterInputReason = inputValidity(o.root, resolvedHead, o.after);
  if (o.before && beforeInputReason)
    warnings.push(`Before measurements unavailable: ${beforeInputReason}`);
  if (afterInputReason)
    warnings.push(`After measurements unavailable: ${afterInputReason}`);
  const hashCache = new Map<string, { hash: string; lines: number } | null>();
  function measured(
    f: Measurement | undefined,
    s: Snapshot | undefined,
    ref: string,
    inputReason: string | null,
  ) {
    if (!f || !s)
      return {
        score: null as number | null,
        valid: false,
        reason: "missing measurement",
      };
    let content = hashCache.get(`${ref}:${f.path}`);
    if (content === undefined) {
      try {
        const bytes = sourceAt(o.root, ref, f.path);
        content = {
          hash: sha256(bytes),
          lines: bytes.toString("utf8").split("\n").length,
        };
      } catch {
        content = null;
      }
      hashCache.set(`${ref}:${f.path}`, content);
    }
    const reason =
      content?.hash !== f.fileSha256
        ? "source hash mismatch"
        : f.endLine > content.lines
          ? "function range exceeds source file"
          : s.provenance.sourceBinding !== "verified"
            ? "unverified measurement source binding"
            : inputReason
              ? inputReason
              : s.provenance.inputManifest?.[f.path] !== f.fileSha256
                ? "measured source is not bound to the input manifest"
                : f.coverage === null || f.complexity === null
                  ? (f.status ?? "missing complexity or coverage")
                  : null;
    return {
      score: reason ? null : crap(f.complexity!, f.coverage!),
      valid: reason === null,
      reason,
    };
  }
  const oldByKey = new Map(
    (o.before?.functions ?? []).map((f) => [JSON.stringify([f.path, f.id]), f]),
  );
  const consumed = new Set<Measurement>();
  const rows: Array<{
    id: string;
    path: string;
    oldPath: string | null;
    startLine: number;
    endLine: number;
    selection: string;
    change: string;
    before: number | null;
    after: number | null;
    delta: number | null;
    hotspot: boolean;
    newHotspot: boolean;
    worsenedHotspot: boolean;
    beforeReason: string | null;
    afterReason: string | null;
  }> = [];
  function selected(f: Measurement, side: "old" | "new") {
    return (
      impact.has(f.path) ||
      changes.some(
        (c) =>
          c[side === "old" ? "oldPath" : "newPath"] === f.path &&
          (c.status === "A" ||
            c.status === "D" ||
            c.status === "R" ||
            c.hunks.length === 0 ||
            c.hunks.some((h) =>
              touches(
                f.startLine,
                f.endLine,
                h[side === "old" ? "oldStart" : "newStart"],
                h[side === "old" ? "oldCount" : "newCount"],
              ),
            )),
      )
    );
  }
  for (const f of o.after.functions) {
    const change = changes.find((c) => c.newPath === f.path),
      oldPath = change?.oldPath ?? f.path,
      previous = oldByKey.get(JSON.stringify([oldPath, f.id]));
    if (!selected(f, "new") && !(previous && selected(previous, "old")))
      continue;
    if (previous) consumed.add(previous);
    const b = measured(previous, o.before, base, beforeInputReason),
      a = measured(f, o.after, resolvedHead, afterInputReason);
    const comparable =
      b.valid && a.valid && o.before?.method === o.after.method;
    const delta = comparable ? a.score! - b.score! : null;
    const knownNew =
      !previous &&
      (change?.status === "A" ||
        (o.before?.inventory === "complete" && beforeInputReason === null));
    const hotspot = a.score !== null && a.score >= threshold;
    rows.push({
      id: f.id,
      path: f.path,
      oldPath: previous?.path ?? null,
      startLine: f.startLine,
      endLine: f.endLine,
      selection: impact.has(f.path) ? "explicit-impact" : "diff",
      change: previous
        ? "modified-or-impacted"
        : knownNew
          ? "added"
          : "unknown-baseline",
      before: b.score,
      after: a.score,
      delta,
      hotspot,
      newHotspot: hotspot && (knownNew || (comparable && b.score! < threshold)),
      worsenedHotspot: hotspot && delta !== null && delta > 0,
      beforeReason: b.reason,
      afterReason: a.reason,
    });
  }
  for (const f of o.before?.functions ?? []) {
    if (consumed.has(f) || !selected(f, "old")) continue;
    const change = changes.find((c) => c.oldPath === f.path);
    const stillPresent = o.after.functions.some(
      (n) => n.path === (change?.newPath ?? f.path) && n.id === f.id,
    );
    if (stillPresent) continue;
    const removed =
      change?.status === "D" ||
      (o.after.inventory === "complete" && afterInputReason === null);
    const b = measured(f, o.before, base, beforeInputReason);
    rows.push({
      id: f.id,
      path: f.path,
      oldPath: f.path,
      startLine: f.startLine,
      endLine: f.endLine,
      selection: "diff",
      change: removed ? "removed" : "missing-after-measurement",
      before: b.score,
      after: null,
      delta: null,
      hotspot: false,
      newHotspot: false,
      worsenedHotspot: false,
      beforeReason: b.reason,
      afterReason: removed ? "removed" : "partial after inventory",
    });
  }
  const unmappedChanges = changes
    .filter((c) => !testPath(c.newPath ?? c.oldPath!))
    .flatMap((c) => {
      const ranges = c.hunks.filter(
        (h) =>
          !o.after.functions.some(
            (f) =>
              f.path === c.newPath &&
              touches(f.startLine, f.endLine, h.newStart, h.newCount),
          ) &&
          !(o.before?.functions ?? []).some(
            (f) =>
              f.path === c.oldPath &&
              touches(f.startLine, f.endLine, h.oldStart, h.oldCount),
          ),
      );
      return ranges.length ||
        (!c.hunks.length &&
          !rows.some((r) => r.path === c.newPath || r.oldPath === c.oldPath))
        ? [
            {
              path: c.newPath ?? c.oldPath!,
              hunks: ranges,
              reason:
                "Changed code outside supplied function ranges (may include declarations, imports or missing inventory).",
            },
          ]
        : [];
    });
  for (const path of impact)
    if (!o.after.functions.some((f) => f.path === path))
      warnings.push(`Explicit impact has no measured functions: ${path}`);
  const measuredCount = rows.filter(
      (r) => r.change !== "removed" && r.after !== null,
    ).length,
    removed = rows.filter((r) => r.change === "removed").length;
  return {
    schemaVersion: 1,
    comparison: {
      root: resolve(o.root),
      base,
      head: resolvedHead,
      requestedBase: o.base,
      requestedHead: head,
    },
    methods: { before: o.before?.method ?? null, after: o.after.method },
    provenance: {
      before: o.before?.provenance ?? null,
      after: o.after.provenance,
    },
    testOnly,
    threshold,
    counts: {
      selected: rows.length,
      measured: measuredCount,
      unmeasured: rows.length - measuredCount - removed,
      removed,
      hotspots: rows.filter((r) => r.hotspot).length,
      newHotspots: rows.filter((r) => r.newHotspot).length,
      worsenedHotspots: rows.filter((r) => r.worsenedHotspot).length,
      unmappedChangeRanges: unmappedChanges.reduce(
        (n, c) => n + Math.max(1, c.hunks.length),
        0,
      ),
    },
    functions: rows.sort((a, b) => (b.after ?? -1) - (a.after ?? -1)),
    changes,
    unmappedChanges,
    warnings,
    elapsedMilliseconds: performance.now() - start,
  };
}
export function parseArgs(args: string[], allowed: string[]) {
  const values: Record<string, string[]> = {};
  for (let i = 0; i < args.length; i++) {
    const key = args[i];
    if (!allowed.includes(key) || !args[i + 1] || args[i + 1].startsWith("--"))
      throw new Error(`Unknown or incomplete argument ${key}`);
    (values[key] ??= []).push(args[++i]);
  }
  return values;
}
if (import.meta.main) {
  try {
    if (process.argv.includes("--help")) {
      console.log(
        "Usage: bun quality-diff.ts --root REPO --base REF --after SNAPSHOT [--head REF|WORKTREE] [--before SNAPSHOT] [--impact PATH] [--threshold 30] [--out JSON]\nCompares exact Git revisions or the current worktree, including untracked additions. Test-only diffs require explicit impacted source for source-risk evidence.",
      );
      process.exit(0);
    }
    const a = parseArgs(process.argv.slice(2), [
      "--root",
      "--base",
      "--head",
      "--before",
      "--after",
      "--impact",
      "--threshold",
      "--out",
    ]);
    if (!a["--root"] || !a["--base"] || !a["--after"])
      throw new Error(
        "Usage: bun quality-diff.ts --root REPO --base REF --after SNAPSHOT [--head REF|WORKTREE] [--before SNAPSHOT] [--impact PATH] [--threshold 30] [--out JSON]",
      );
    const load = (p: string) => JSON.parse(readFileSync(p, "utf8"));
    const r = buildReport({
      root: a["--root"][0],
      base: a["--base"][0],
      head: a["--head"]?.[0],
      before: a["--before"] ? load(a["--before"][0]) : undefined,
      after: load(a["--after"][0]),
      impact: a["--impact"],
      threshold: a["--threshold"] ? Number(a["--threshold"][0]) : undefined,
    });
    const json = JSON.stringify(r, null, 2) + "\n";
    if (a["--out"]) writeFileSync(a["--out"][0], json);
    else process.stdout.write(json);
  } catch (e) {
    console.error(e instanceof Error ? e.message : String(e));
    process.exitCode = 1;
  }
}
