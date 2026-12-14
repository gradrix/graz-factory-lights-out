import { test, expect } from "bun:test";
import { mkdtempSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { adaptSwift } from "./swift-crap";
import { sha256 } from "./quality-diff";
const source =
  "func f(_ n: Int) -> Int {\n  if n > 0 { return n }\n  return 0\n}\n";
function fixture() {
  const root = mkdtempSync(join(tmpdir(), "swift-crap-"));
  writeFileSync(join(root, "a.swift"), source);
  const lint = [
    {
      file: join(root, "a.swift"),
      line: 1,
      character: 1,
      rule_id: "cyclomatic_complexity",
      reason: "currently complexity is 1",
    },
  ];
  const outer = [1, 25, 4, 2, 1, 0, 0, 0];
  const fn = {
    name: "$f",
    filenames: [join(root, "a.swift")],
    regions: [outer, [2, 3, 2, 24, 0, 0, 0, 0]],
  };
  const coverage = {
    data: [{ files: [{ filename: join(root, "a.swift") }], functions: [fn] }],
  };
  return { root, lint, coverage, fn, manifest: { "a.swift": sha256(source) } };
}
test("unique Swift body maps decisions+1 and explicit region coverage", () => {
  const f = fixture();
  const r = adaptSwift({
    ...f,
    swiftlintVersion: "fixture",
    llvmVersion: "fixture",
  });
  expect(r.functions[0].complexity).toBe(2);
  expect(r.functions[0].coverage).toBe(0.5);
  expect(r.functions[0].endLine).toBe(4);
  expect(r.provenance.sourceBinding).toBe("verified");
});
test("unknown source binding stays unverified and missing mapping stays null", () => {
  const f = fixture();
  const r = adaptSwift({ ...f, manifest: undefined });
  expect(r.provenance.sourceBinding).toBe("unverified");
  f.coverage.data[0].functions = [];
  expect(adaptSwift(f).functions[0].coverage).toBeNull();
});
test("ambiguous body mapping and stale producer manifest are rejected", () => {
  const f = fixture();
  f.coverage.data[0].functions.push({ ...f.fn, name: "$other" });
  expect(adaptSwift(f).functions[0].status).toBe("ambiguous-llvm-body");
  const g = fixture();
  g.manifest["a.swift"] = "0".repeat(64);
  expect(adaptSwift(g).functions[0].status).toBe(
    "collector-source-hash-mismatch",
  );
  expect(adaptSwift(g).functions[0].coverage).toBeNull();
});
test("outside roots cannot map by basename", () => {
  const f = fixture();
  f.lint[0].file = "/unrelated/a.swift";
  expect(() => adaptSwift(f)).toThrow("outside");
});
test("duplicate lint inputs cannot silently overwrite function identities", () => {
  const f = fixture();
  f.lint.push({ ...f.lint[0] });
  expect(() => adaptSwift(f)).toThrow("Duplicate");
});
test("nested named declarations are explicitly excluded even without a lint violation", () => {
  const f = fixture();
  const nested = "func f(_ n: Int) -> Int {\n  func g() {}\n  return n\n}\n";
  writeFileSync(join(f.root, "a.swift"), nested);
  f.manifest["a.swift"] = sha256(nested);
  expect(adaptSwift(f).functions[0].status).toBe("nested-named-declaration");
});
test("initializer calls and braces inside comments or strings are not nested declarations", () => {
  const f = fixture();
  const s =
    'func f(_ n: Int) -> Int {\n let v = Box.init(); let t = "{ fake }" /* func g() {} */\n return n\n}\n';
  writeFileSync(join(f.root, "a.swift"), s);
  f.manifest["a.swift"] = sha256(s);
  expect(adaptSwift(f).functions[0].status).toBe("mapped");
});
import { requireUnchanged, sourceHashes, collectSwift } from "./swift-collect";
import { execFileSync } from "node:child_process";
test("producer includes untracked Swift tests and rejects changed or added candidate files", () => {
  const { root } = fixture();
  execFileSync("git", ["-C", root, "init", "-q"]);
  const before = sourceHashes(root);
  writeFileSync(join(root, "NewTests.swift"), "func test() {}");
  const after = sourceHashes(root);
  expect(after["NewTests.swift"]).toBeDefined();
  expect(() => requireUnchanged(before, after)).toThrow("stale");
  expect(() => requireUnchanged(before, { ...before })).not.toThrow();
});
test("producer refuses source-local or reused output before running tools", async () => {
  const { root } = fixture();
  await expect(
    collectSwift({ root, out: join(root, "evidence") }),
  ).rejects.toThrow("outside");
  await expect(collectSwift({ root, out: root })).rejects.toThrow("outside");
});
