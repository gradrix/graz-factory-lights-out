#!/usr/bin/env bun
/** Collect SwiftLint + LLVM evidence from one unchanged SwiftPM source/test candidate. */
import {
  readdirSync,
  readFileSync,
  writeFileSync,
  mkdirSync,
  existsSync,
  statSync,
  realpathSync,
} from "node:fs";
import {
  basename,
  dirname,
  join,
  resolve,
  relative,
  isAbsolute,
} from "node:path";
import { parseArgs, captureInputManifest, safePath } from "./quality-diff";
import { adaptSwift } from "./swift-crap";
type CollectOptions = {
  root: string;
  out: string;
  scopes?: string[];
  objects?: string[];
  jobs?: number;
};
export function sourceHashes(root: string) {
  return captureInputManifest(root, "WORKTREE", {
    kind: "swift-git",
    prefix: "",
  });
}
export function requireUnchanged(
  before: Record<string, string>,
  after: Record<string, string>,
) {
  if (JSON.stringify(before) !== JSON.stringify(after))
    throw new Error(
      "Source or test files changed during collection; artifacts are stale. Collect again for the new candidate.",
    );
}
function canonicalDestination(path: string): string {
  const absolute = resolve(path);
  if (existsSync(absolute)) return realpathSync(absolute);
  return join(canonicalDestination(dirname(absolute)), basename(absolute));
}
export async function collectSwift(o: CollectOptions) {
  const start = performance.now(),
    root = realpathSync(o.root),
    out = canonicalDestination(o.out),
    rel = relative(root, out);
  if (rel === "" || (!rel.startsWith("../") && !isAbsolute(rel)))
    throw new Error(
      "Output must be outside the source repository to keep evidence separate from the candidate.",
    );
  if (existsSync(out) && readdirSync(out).length)
    throw new Error(
      "Output directory must be new or empty; old evidence must not survive a failed collection.",
    );
  if (!Number.isInteger(o.jobs ?? 4) || (o.jobs ?? 4) < 1)
    throw new Error("--jobs must be a positive integer");
  mkdirSync(out, { recursive: true });
  const before = sourceHashes(root);
  if (!Object.keys(before).some((p) => p.endsWith(".swift")))
    throw new Error("No Git-visible Swift source files found");
  writeFileSync(
    join(out, "sources-before.json"),
    JSON.stringify(before, null, 2) + "\n",
  );
  const commands: Array<{
    argv: string[];
    milliseconds: number;
    exitCode: number;
  }> = [];
  const run = async (
    argv: string[],
    label: string,
    env: Record<string, string | undefined> = process.env,
  ) => {
    const started = performance.now();
    const p = Bun.spawn(argv, {
      cwd: root,
      env,
      stdout: Bun.file(join(out, label + ".stdout")),
      stderr: Bun.file(join(out, label + ".stderr")),
    });
    const exitCode = await p.exited;
    commands.push({
      argv,
      milliseconds: performance.now() - started,
      exitCode,
    });
    if (exitCode !== 0)
      throw new Error(
        `${argv[0]} exited ${exitCode}; see ${join(out, label + ".stderr")}`,
      );
    return readFileSync(join(out, label + ".stdout"), "utf8");
  };
  const llvm = (tool: string, ...args: string[]) =>
    process.platform === "darwin" ? ["xcrun", tool, ...args] : [tool, ...args];
  try {
    const cache = join(root, ".build", "module-cache"),
      epoch = Date.now();
    await run(
      [
        "swift",
        "test",
        "--disable-sandbox",
        "--skip-update",
        "--enable-code-coverage",
        "--jobs",
        String(o.jobs ?? 4),
      ],
      "tests",
      {
        ...process.env,
        CLANG_MODULE_CACHE_PATH: cache,
        SWIFTPM_MODULECACHE_OVERRIDE: cache,
      },
    );
    const codecovPath = (
      await run(
        ["swift", "test", "--enable-code-coverage", "--show-codecov-path"],
        "coverage-path",
      )
    )
      .trim()
      .split("\n")
      .at(-1)!;
    if (!isAbsolute(codecovPath))
      throw new Error("SwiftPM did not return an absolute coverage path");
    const cov = dirname(codecovPath),
      products = dirname(cov);
    const allProfiles = readdirSync(cov)
      .filter((n) => n.endsWith(".profraw"))
      .map((n) => join(cov, n));
    const profiles = allProfiles.filter((p) => statSync(p).mtimeMs >= epoch);
    if (!profiles.length)
      throw new Error("No fresh LLVM raw profiles produced by this test run");
    await run(
      llvm(
        "llvm-profdata",
        "merge",
        "-sparse",
        ...profiles,
        "-o",
        join(out, "all.profdata"),
      ),
      "profile-merge",
    );
    const objects =
      o.objects?.map((p) => resolve(root, p)) ??
      readdirSync(products)
        .filter((n) => n.endsWith(".xctest"))
        .map((n) => {
          const path = join(products, n);
          return statSync(path).isDirectory()
            ? join(path, "Contents", "MacOS", n.slice(0, -7))
            : path;
        });
    if (!objects.length || objects.some((p) => !existsSync(p)))
      throw new Error(
        "No complete test object set found; supply repeated --object paths",
      );
    await run(
      llvm(
        "llvm-cov",
        "export",
        objects[0],
        ...objects.slice(1).flatMap((p) => ["-object", p]),
        "-instr-profile=" + join(out, "all.profdata"),
      ),
      "coverage",
    );
    const exportDiagnostics = readFileSync(
      join(out, "coverage.stderr"),
      "utf8",
    );
    if (/warning:|error:/i.test(exportDiagnostics))
      throw new Error(
        "LLVM export reported warnings; inspect coverage.stderr before treating the mapping as valid",
      );
    const scopes = o.scopes?.map(safePath);
    const swiftFiles = Object.keys(before).filter(
      (p) =>
        p.endsWith(".swift") &&
        !(scopes
          ? !scopes.some((s) => p === s || p.startsWith(s + "/"))
          : /(?:^|\/)(?:Tests|__tests__)(?:\/|$)/i.test(p)),
    );
    if (!swiftFiles.length)
      throw new Error("No Swift source files in the selected lint scope");
    writeFileSync(
      join(out, "swiftlint.yml"),
      "only_rules:\n  - cyclomatic_complexity\ncyclomatic_complexity:\n  warning: 0\n  error: 100000\n  ignores_case_statements: false\n",
    );
    await run(
      [
        "swiftlint",
        "lint",
        "--quiet",
        "--no-cache",
        "--config",
        join(out, "swiftlint.yml"),
        "--reporter",
        "json",
        ...swiftFiles,
      ],
      "complexity",
    );
    const swiftlintVersion = (
        await run(["swiftlint", "version"], "swiftlint-version")
      ).trim(),
      llvmVersionOutput = (
        await run(llvm("llvm-cov", "--version"), "llvm-version")
      ).trim(),
      llvmVersion =
        llvmVersionOutput.match(/version\s+(\d+\.\d+\.\d+)/)?.[1] ??
        llvmVersionOutput;
    const after = sourceHashes(root);
    writeFileSync(
      join(out, "sources-after.json"),
      JSON.stringify(after, null, 2) + "\n",
    );
    requireUnchanged(before, after);
    const snapshot = adaptSwift({
      root,
      lint: JSON.parse(readFileSync(join(out, "complexity.stdout"), "utf8")),
      coverage: JSON.parse(readFileSync(join(out, "coverage.stdout"), "utf8")),
      manifest: after,
      swiftlintVersion,
      llvmVersion,
      complexityInput: join(out, "complexity.stdout"),
      coverageInput: join(out, "coverage.stdout"),
    });
    requireUnchanged(after, sourceHashes(root));
    writeFileSync(
      join(out, "source-manifest.json"),
      JSON.stringify(after, null, 2) + "\n",
    );
    writeFileSync(
      join(out, "snapshot.json"),
      JSON.stringify(snapshot, null, 2) + "\n",
    );
    const receipt = {
      status: "measured",
      root,
      sourceFiles: Object.keys(after).length,
      swiftlintVersion,
      llvmVersion,
      profiles,
      ignoredStaleProfiles: allProfiles.length - profiles.length,
      objects,
      scopes: scopes ?? "all Git-visible Swift files except Tests",
      commands,
      elapsedMilliseconds: performance.now() - start,
    };
    writeFileSync(
      join(out, "collection.json"),
      JSON.stringify(receipt, null, 2) + "\n",
    );
    return receipt;
  } catch (error) {
    writeFileSync(
      join(out, "collection.json"),
      JSON.stringify(
        {
          status: "failed",
          error: String(error),
          commands,
          elapsedMilliseconds: performance.now() - start,
        },
        null,
        2,
      ) + "\n",
    );
    throw error;
  }
}
const usage =
  "Usage: bun swift-collect.ts --root SWIFTPM_REPO --out NEW_EVIDENCE_DIRECTORY [--scope RELATIVE_SOURCE_DIRECTORY] [--object TEST_BINARY] [--jobs 4]\nRuns full SwiftPM tests with fresh coverage, SwiftLint threshold zero, and exports all discovered test bundles. Produces snapshot.json and producer source/test hashes. Requires swift, swiftlint, and LLVM tools (xcrun on macOS).";
if (import.meta.main) {
  try {
    if (process.argv.includes("--help")) {
      console.log(usage);
      process.exit(0);
    }
    const a = parseArgs(process.argv.slice(2), [
      "--root",
      "--out",
      "--scope",
      "--object",
      "--jobs",
    ]);
    if (!a["--root"] || !a["--out"]) throw new Error(usage);
    const r = await collectSwift({
      root: a["--root"][0],
      out: a["--out"][0],
      scopes: a["--scope"],
      objects: a["--object"],
      jobs: a["--jobs"] ? Number(a["--jobs"][0]) : undefined,
    });
    console.log(JSON.stringify(r, null, 2));
  } catch (error) {
    console.error(error instanceof Error ? error.message : String(error));
    process.exitCode = 1;
  }
}
