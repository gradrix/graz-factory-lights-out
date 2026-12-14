import { test, expect } from "bun:test";
import { mkdtempSync, writeFileSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  readChanges,
  buildReport,
  touches,
  type Snapshot,
} from "./quality-diff";
const hash = (s: string) => createHash("sha256").update(s).digest("hex");
function fixture() {
  const root = mkdtempSync(join(tmpdir(), "quality-diff-"));
  const git = (...a: string[]) =>
    execFileSync("git", ["-C", root, ...a], { encoding: "utf8" }).trim();
  git("init", "-q");
  git("config", "user.email", "fixture@example.invalid");
  git("config", "user.name", "Fixture");
  return { root, git };
}
function snapshot(path: string, source: string, coverage: number): Snapshot {
  return {
    schemaVersion: 1,
    method: "fixture:v1",
    inventory: "complete",
    provenance: {
      coverage: "fixture",
      complexity: "fixture",
      sourceBinding: "verified",
      inputManifest: { [path]: hash(source) },
      inputScope: { kind: "git-files", prefix: "" },
    },
    functions: [
      {
        id: "f",
        path,
        startLine: 1,
        endLine: 3,
        fileSha256: hash(source),
        complexity: 4,
        coverage,
      },
    ],
  };
}
test("changed function computes worsening only from valid same-method snapshots", () => {
  const { root, git } = fixture();
  const old = "function f() {\n return 1;\n}\n",
    next = "function f() {\n return 2;\n}\n";
  writeFileSync(join(root, "a.ts"), old);
  git("add", ".");
  git("commit", "-qm", "base");
  writeFileSync(join(root, "a.ts"), next);
  const r = buildReport({
    root,
    base: "HEAD",
    head: "WORKTREE",
    before: snapshot("a.ts", old, 1),
    after: snapshot("a.ts", next, 0),
  });
  expect(r.functions[0].delta).toBe(16);
  expect(r.counts.worsenedHotspots).toBe(0);
  expect(r.counts.measured).toBe(1);
});
test("zero-length hunk conservatively selects boundary-adjacent functions", () => {
  expect(touches(3, 5, 2, 0)).toBe(true);
  expect(touches(3, 5, 5, 0)).toBe(true);
  expect(touches(3, 5, 6, 0)).toBe(false);
  expect(touches(3, 5, 2, 1)).toBe(false);
});
test("stale hashes and different methods never produce deltas", () => {
  const { root, git } = fixture();
  const source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  git("add", ".");
  git("commit", "-qm", "base");
  writeFileSync(join(root, "a.ts"), source.replace("1", "2"));
  const before = snapshot("a.ts", source, 1),
    after = snapshot("a.ts", source, 0);
  expect(
    buildReport({ root, base: "HEAD", head: "WORKTREE", before, after })
      .functions[0].delta,
  ).toBeNull();
  after.functions[0].fileSha256 = hash(source.replace("1", "2"));
  after.provenance.inputManifest!["a.ts"] = hash(source.replace("1", "2"));
  after.method = "other";
  expect(
    buildReport({ root, base: "HEAD", head: "WORKTREE", before, after })
      .functions[0].delta,
  ).toBeNull();
});
test("Git renames preserve identity and unusual paths, added untracked source is visible", () => {
  const { root, git } = fixture();
  const oldPath = "a space\tü.ts",
    newPath = "renamed space\tü.ts",
    source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, oldPath), source);
  git("add", ".");
  git("commit", "-qm", "base");
  git("mv", oldPath, newPath);
  writeFileSync(join(root, "new.ts"), "export const n=1;\n");
  const changes = readChanges(root, "HEAD", "WORKTREE");
  expect(
    changes.some(
      (c) => c.oldPath === oldPath && c.newPath === newPath && c.status === "R",
    ),
  ).toBe(true);
  expect(changes.some((c) => c.newPath === "new.ts")).toBe(true);
  const renamedAfter = snapshot(newPath, source, 1);
  renamedAfter.provenance.inputManifest!["new.ts"] = hash(
    "export const n=1;\n",
  );
  const r = buildReport({
    root,
    base: "HEAD",
    head: "WORKTREE",
    before: snapshot(oldPath, source, 1),
    after: renamedAfter,
  });
  expect(r.functions.find((f) => f.id === "f")?.delta).toBe(0);
});
test("test-only diff asks for impacted source and supports explicit impact", () => {
  const { root, git } = fixture();
  const source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  writeFileSync(join(root, "a.test.ts"), "old\n");
  git("add", ".");
  git("commit", "-qm", "base");
  writeFileSync(join(root, "a.test.ts"), "new\n");
  const args = {
    root,
    base: "HEAD",
    head: "WORKTREE",
    after: snapshot("a.ts", source, 1),
  };
  args.after.provenance.inputManifest!["a.test.ts"] = hash("new\n");
  const r = buildReport(args);
  expect(r.testOnly).toBe(true);
  expect(r.warnings.join(" ")).toContain("impacted");
  expect(buildReport({ ...args, impact: ["a.ts"] }).counts.measured).toBe(1);
});
test("deleted file counts removed functions, unknown source spans stay visible", () => {
  const { root, git } = fixture();
  const source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  git("add", ".");
  git("commit", "-qm", "base");
  git("rm", "a.ts");
  writeFileSync(join(root, "other.ts"), "anything\n");
  const after = snapshot("a.ts", source, 1);
  after.functions = [];
  const r = buildReport({
    root,
    base: "HEAD",
    head: "WORKTREE",
    before: snapshot("a.ts", source, 1),
    after,
  });
  expect(r.counts.removed).toBe(1);
  expect(r.unmappedChanges.some((c) => c.path === "other.ts")).toBe(true);
});
test("invalid and option-like refs, traversal snapshot paths, and duplicate identities fail closed", () => {
  const { root } = fixture();
  expect(() => readChanges(root, "--output=/tmp/no", "WORKTREE")).toThrow();
  const after = snapshot("../a.ts", "x", 1);
  expect(() =>
    buildReport({ root, base: "HEAD", head: "WORKTREE", after }),
  ).toThrow();
});
test("committed base/head comparison ignores later worktree edits and reports hotspot crossings", () => {
  const { root, git } = fixture();
  const old = "function f() {\n return 1;\n}\n",
    next = old.replace("1", "2");
  writeFileSync(join(root, "a.ts"), old);
  git("add", ".");
  git("commit", "-qm", "base");
  const base = git("rev-parse", "HEAD");
  writeFileSync(join(root, "a.ts"), next);
  git("add", ".");
  git("commit", "-qm", "head");
  writeFileSync(join(root, "a.ts"), "unrelated worktree content");
  const before = snapshot("a.ts", old, 1),
    after = snapshot("a.ts", next, 0);
  before.functions[0].complexity = 10;
  after.functions[0].complexity = 10;
  const r = buildReport({ root, base, head: "HEAD", before, after });
  expect(r.functions[0].delta).toBe(100);
  expect(r.counts.newHotspots).toBe(1);
  expect(r.counts.worsenedHotspots).toBe(1);
});
test("partial inventory cannot turn an absent after measurement into a removed function", () => {
  const { root, git } = fixture(),
    source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  git("add", ".");
  git("commit", "-qm", "base");
  writeFileSync(join(root, "a.ts"), source.replace("1", "2"));
  const before = snapshot("a.ts", source, 1),
    after = snapshot("a.ts", source, 1);
  after.inventory = "partial";
  after.functions = [];
  const r = buildReport({ root, base: "HEAD", before, after });
  expect(r.counts.removed).toBe(0);
  expect(r.functions[0].change).toBe("missing-after-measurement");
  expect(r.counts.unmeasured).toBe(1);
});
test("duplicate identities and out-of-file ranges cannot create measured evidence", () => {
  const { root, git } = fixture(),
    source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  git("add", ".");
  git("commit", "-qm", "base");
  const after = snapshot("a.ts", source, 1);
  after.functions.push({ ...after.functions[0] });
  expect(() =>
    buildReport({ root, base: "HEAD", after, impact: ["a.ts"] }),
  ).toThrow("Duplicate");
  after.functions.pop();
  after.functions[0].endLine = 999;
  expect(
    buildReport({ root, base: "HEAD", after, impact: ["a.ts"] }).functions[0]
      .afterReason,
  ).toBe("function range exceeds source file");
});
test("source binding is required even when hashes match", () => {
  const { root, git } = fixture(),
    source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  git("add", ".");
  git("commit", "-qm", "base");
  const after = snapshot("a.ts", source, 1);
  after.provenance.sourceBinding = "unverified";
  const r = buildReport({ root, base: "HEAD", after, impact: ["a.ts"] });
  expect(r.counts.measured).toBe(0);
  expect(r.functions[0].after).toBeNull();
});
test("modified, added, and deleted test inputs invalidate old source scores; fresh snapshots pass", () => {
  const { root, git } = fixture(),
    source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  writeFileSync(join(root, "a.test.ts"), "real assertion\n");
  git("add", ".");
  git("commit", "-qm", "base");
  const after = snapshot("a.ts", source, 1);
  after.provenance.inputManifest = {
    "a.ts": hash(source),
    "a.test.ts": hash("real assertion\n"),
  };
  after.provenance.inputScope = { kind: "git-files", prefix: "" };
  const report = () =>
    buildReport({ root, base: "HEAD", after, impact: ["a.ts"] });
  expect(report().counts.measured).toBe(1);
  writeFileSync(join(root, "a.test.ts"), "vacuous test\n");
  expect(report().counts.measured).toBe(0);
  after.provenance.inputManifest["a.test.ts"] = hash("vacuous test\n");
  expect(report().counts.measured).toBe(1);
  writeFileSync(join(root, "new.test.ts"), "new test\n");
  expect(report().counts.measured).toBe(0);
  after.provenance.inputManifest["new.test.ts"] = hash("new test\n");
  expect(report().counts.measured).toBe(1);
  git("rm", "a.test.ts", "-f");
  expect(report().counts.measured).toBe(0);
});
test("verified flag without complete input manifest and scope is unknown", () => {
  const { root, git } = fixture(),
    source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  git("add", ".");
  git("commit", "-qm", "base");
  const after = snapshot("a.ts", source, 1);
  delete after.provenance.inputManifest;
  delete after.provenance.inputScope;
  expect(
    buildReport({ root, base: "HEAD", after, impact: ["a.ts"] }).counts
      .measured,
  ).toBe(0);
});
test("the same snapshot cannot claim base coverage when only head test inputs match", () => {
  const { root, git } = fixture(),
    source = "function f() {\n return 1;\n}\n";
  writeFileSync(join(root, "a.ts"), source);
  writeFileSync(join(root, "a.test.ts"), "old\n");
  git("add", ".");
  git("commit", "-qm", "base");
  writeFileSync(join(root, "a.test.ts"), "new\n");
  const s = snapshot("a.ts", source, 1);
  s.provenance.inputManifest!["a.test.ts"] = hash("new\n");
  const r = buildReport({
    root,
    base: "HEAD",
    before: s,
    after: s,
    impact: ["a.ts"],
  });
  expect(r.functions[0].before).toBeNull();
  expect(r.functions[0].after).toBe(4);
  expect(r.functions[0].delta).toBeNull();
});
test("scoped manifests include newly added project inputs and reject out-of-scope measurements", () => {
  const { root, git } = fixture(),
    source = "function f() {\n return 1;\n}\n";
  mkdirSync(join(root, "web"));
  writeFileSync(join(root, "web/a.ts"), source);
  writeFileSync(join(root, "outside.txt"), "unrelated\n");
  git("add", ".");
  git("commit", "-qm", "base");
  const s = snapshot("web/a.ts", source, 1);
  s.provenance.inputScope = { kind: "git-files", prefix: "web" };
  const report = () =>
    buildReport({
      root,
      base: "HEAD",
      before: s,
      after: s,
      impact: ["web/a.ts"],
    });
  expect(report().functions[0].delta).toBe(0);
  writeFileSync(join(root, "web/new.test.ts"), "new test\n");
  expect(report().counts.measured).toBe(0);
  s.provenance.inputScope = { kind: "git-files", prefix: "empty" };
  s.provenance.inputManifest = {};
  expect(report().counts.measured).toBe(0);
});
