#!/usr/bin/env bun
/** Adapted CRAP, not a language-neutral complexity measurement. Saved artifacts only. */
import { readFileSync, writeFileSync } from "node:fs";
import { resolve, relative, isAbsolute } from "node:path";
import {
  parseArgs,
  safePath,
  sha256,
  sourceAt,
  type Snapshot,
  type Measurement,
} from "./quality-diff";
type Region = number[];
type LLVMFunction = { name: string; filenames: string[]; regions: Region[] };
type Lint = {
  file: string;
  line: number;
  character: number;
  rule_id: string;
  reason: string;
};
type Options = {
  root: string;
  lint: Lint[];
  coverage: {
    data: Array<{
      files: Array<{ filename: string }>;
      functions: LLVMFunction[];
    }>;
  };
  manifest?: Record<string, string>;
  sourcePrefix?: string;
  swiftlintVersion?: string;
  llvmVersion?: string;
  complexityInput?: string;
  coverageInput?: string;
};
const normalize = (p: string) => p.replace(/^\/private\/tmp\//, "/tmp/");
/** Mask comments and strings, retaining line/column locations. Swift nested comments supported. */
function masked(source: string) {
  let out = source.split(""),
    i = 0;
  const blank = (start: number, end: number) => {
    for (let n = start; n < end; n++) if (out[n] !== "\n") out[n] = " ";
  };
  while (i < source.length) {
    const start = i;
    if (source.startsWith("//", i)) {
      while (i < source.length && source[i] !== "\n") i++;
      blank(start, i);
    } else if (source.startsWith("/*", i)) {
      let depth = 1;
      i += 2;
      while (i < source.length && depth) {
        if (source.startsWith("/*", i)) {
          depth++;
          i += 2;
        } else if (source.startsWith("*/", i)) {
          depth--;
          i += 2;
        } else i++;
      }
      if (depth) throw new Error("Unterminated Swift comment");
      blank(start, i);
    } else {
      const m = source.slice(i).match(/^(#*)("""|")/);
      if (m) {
        const hashes = m[1],
          quote = m[2],
          end = quote + hashes;
        i += m[0].length;
        let closed = false;
        while (i < source.length) {
          if (source.startsWith("\\" + hashes, i)) {
            i += 2 + hashes.length;
          } else if (source.startsWith(end, i)) {
            i += end.length;
            closed = true;
            break;
          } else i++;
        }
        if (!closed) throw new Error("Unterminated Swift string");
        blank(start, i);
      } else i++;
    }
  }
  return out.join("");
}
function declaration(source: string, line: number, column: number) {
  const clean = masked(source),
    lines = clean.split("\n");
  if (
    line < 1 ||
    line > lines.length ||
    column < 1 ||
    column > lines[line - 1].length + 1
  )
    throw new Error("Invalid SwiftLint declaration location");
  const offset =
    lines.slice(0, line - 1).reduce((n, s) => n + s.length + 1, 0) + column - 1;
  let parens = 0,
    brackets = 0,
    body = -1;
  for (let i = offset; i < clean.length; i++) {
    const c = clean[i];
    if (c === "(") parens++;
    if (c === ")") parens--;
    if (c === "[") brackets++;
    if (c === "]") brackets--;
    if (c === "{" && parens === 0 && brackets === 0) {
      body = i;
      break;
    }
    if (c === "}" && parens === 0 && brackets === 0) break;
  }
  if (body < 0) throw new Error("No unique declaration body");
  let depth = 1,
    end = body + 1;
  for (; end < clean.length && depth; end++) {
    if (clean[end] === "{") depth++;
    if (clean[end] === "}") depth--;
  }
  if (depth) throw new Error("Unbalanced declaration body");
  const pos = (index: number) => {
    const before = clean.slice(0, index),
      at = before.lastIndexOf("\n");
    return [before.split("\n").length, index - at];
  };
  const start = pos(body),
    finish = pos(end);
  const signature = source.slice(offset, body).replace(/\s+/g, " ").trim();
  return {
    bodyLine: start[0],
    bodyColumn: start[1],
    endLine: finish[0],
    endColumn: finish[1],
    signature,
    nested:
      /(?<![.\w])(?:func\s+[A-Za-z_]|(?:init[?!]?|deinit|subscript)\s*\()/.test(
        clean.slice(body + 1, end - 1),
      ),
  };
}
const inside = (r: Region, b: Region) =>
  (r[0] > b[0] || (r[0] === b[0] && r[1] >= b[1])) &&
  (r[2] < b[2] || (r[2] === b[2] && r[3] <= b[3]));
export function adaptSwift(
  o: Options,
): Snapshot & { diagnostics: unknown[]; elapsedMilliseconds: number } {
  const started = performance.now(),
    root = normalize(resolve(o.root)),
    prefix = o.sourcePrefix ? normalize(resolve(o.sourcePrefix)) : root;
  const pathOf = (p: string) => {
    p = normalize(p);
    if (!isAbsolute(p)) return safePath(p);
    const rel = relative(prefix, p);
    if (rel.startsWith("../") || rel === ".." || isAbsolute(rel))
      throw new Error(`Artifact path is outside --source-prefix/--root: ${p}`);
    return safePath(rel);
  };
  if (
    !Array.isArray(o.lint) ||
    !Array.isArray(o.coverage?.data) ||
    !o.coverage.data.length
  )
    throw new Error(
      "Expected SwiftLint JSON array and llvm-cov export data array",
    );
  // All export units participate; duplicate symbols/body starts stay ambiguous, never pick the first.
  const llvm = o.coverage.data
    .flatMap((d) => d.functions ?? [])
    .flatMap((f) => {
      if (
        !Array.isArray(f.regions) ||
        !Array.isArray(f.filenames) ||
        !f.regions.length
      )
        return [];
      if (
        f.regions.some(
          (r) => r.length < 8 || !r.every(Number.isFinite) || r[4] < 0,
        )
      )
        throw new Error(`Invalid LLVM region data for ${f.name}`);
      const regions = f.regions;
      const first = regions.find((r) => r[7] === 0);
      if (!first || !f.filenames[first[5]]) return [];
      let path: string;
      try {
        path = pathOf(f.filenames[first[5]]);
      } catch {
        return [];
      }
      return [
        {
          ...f,
          path,
          outer: first,
          regions: regions.filter(
            (r) =>
              r[7] === 0 &&
              f.filenames[r[5]] &&
              normalize(f.filenames[r[5]]) === normalize(f.filenames[first[5]]),
          ),
        },
      ];
    });
  const diagnostics: unknown[] = [],
    functions: Measurement[] = [],
    seen = new Set<string>();
  for (const v of o.lint.filter((v) => v.rule_id === "cyclomatic_complexity")) {
    const path = pathOf(v.file),
      source = sourceAt(o.root, "WORKTREE", path).toString("utf8"),
      fileSha256 = sha256(source),
      d = v.reason.match(/(?:currently )?complexity is (\d+)/);
    if (!d)
      throw new Error(
        `Unrecognized SwiftLint complexity reason at ${path}:${v.line}`,
      );
    if (!Number.isInteger(v.line) || !Number.isInteger(v.character))
      throw new Error("SwiftLint requires declaration line and character");
    const key = `${path}:${v.line}:${v.character}`;
    if (seen.has(key))
      throw new Error(`Duplicate SwiftLint declaration: ${key}`);
    seen.add(key);
    let parsed: ReturnType<typeof declaration> | undefined;
    try {
      parsed = declaration(source, v.line, v.character);
    } catch (error) {
      diagnostics.push({ path, line: v.line, reason: String(error) });
    }
    const f: Measurement = {
      id: parsed?.signature ?? `unmapped:${v.line}:${v.character}`,
      path,
      startLine: v.line,
      endLine: parsed?.endLine ?? v.line,
      fileSha256,
      complexity: Number(d[1]) + 1,
      coverage: null,
      status: "unmapped-declaration",
    };
    if (parsed) {
      const matches = llvm.filter(
        (g) =>
          g.path === path &&
          g.outer[0] === parsed!.bodyLine &&
          g.outer[1] === parsed!.bodyColumn &&
          g.outer[2] === parsed!.endLine &&
          g.outer[3] === parsed!.endColumn,
      );
      if (parsed.nested) f.status = "nested-named-declaration";
      else if (matches.length !== 1)
        f.status = matches.length ? "ambiguous-llvm-body" : "no-llvm-body";
      else {
        const match = matches[0],
          regions = new Map<string, Region>();
        for (const member of llvm.filter(
          (g) => g.path === path && inside(g.outer, match.outer),
        ))
          for (const r of member.regions.filter((r) =>
            inside(r, match.outer),
          )) {
            const key = [r[0], r[1], r[2], r[3], r[5], r[6], r[7]].join(":");
            const existing = regions.get(key);
            if (!existing || r[4] > existing[4]) regions.set(key, r);
          }
        const rr = [...regions.values()];
        if (rr.length) {
          f.coverage = rr.filter((r) => r[4] > 0).length / rr.length;
          f.status = "mapped";
          diagnostics.push({
            path,
            line: v.line,
            regionCount: rr.length,
            coveredRegions: rr.filter((r) => r[4] > 0).length,
            symbol: match.name,
          });
        } else f.status = "no-code-regions";
      }
    }
    if (o.manifest && o.manifest[path] !== fileSha256) {
      f.coverage = null;
      f.status = o.manifest[path]
        ? "collector-source-hash-mismatch"
        : "missing-collector-source-hash";
    }
    functions.push(f);
  }
  // A repeated signature in different scopes cannot be paired safely across revisions.
  const ids = new Map<string, Measurement[]>();
  for (const f of functions) {
    const k = JSON.stringify([f.path, f.id]);
    ids.set(k, [...(ids.get(k) ?? []), f]);
  }
  for (const group of ids.values())
    if (group.length > 1)
      for (const f of group) {
        f.id += ` [ambiguous-scope:${f.startLine}]`;
        f.coverage = null;
        f.status = "ambiguous-function-identity";
      }
  return {
    schemaVersion: 1,
    method: `swiftlint:${o.swiftlintVersion ?? "unspecified"}:decisions+1;llvm:${o.llvmVersion ?? "unspecified"}:unique-body-contained-kind0-regions:v1`,
    inventory: "partial",
    provenance: {
      complexity:
        o.complexityInput ?? "saved SwiftLint JSON (threshold zero required)",
      coverage: o.coverageInput ?? "saved llvm-cov export JSON",
      sourceBinding:
        o.manifest && o.swiftlintVersion && o.llvmVersion
          ? "verified"
          : "unverified",
      versionsKnown: Boolean(o.swiftlintVersion && o.llvmVersion),
      sourceManifest: o.manifest
        ? "caller-supplied producer hashes; matched per file"
        : "absent; scores cannot establish current source risk",
      inputManifest: o.manifest,
      inputScope: { kind: "swift-git", prefix: "" },
      scope:
        "SwiftLint-reported declarations only; zero-decision declarations omitted; closures included; nested named declarations and ambiguous identities unmeasured",
    },
    functions,
    diagnostics,
    elapsedMilliseconds: performance.now() - started,
  };
}
if (import.meta.main) {
  try {
    if (process.argv.includes("--help")) {
      console.log(
        "Usage: bun swift-crap.ts --root SOURCE --complexity LINT.json --coverage LLVM.json --out SNAPSHOT.json [--source-prefix COLLECTOR_ROOT] [--source-manifest PATH_TO_SHA256.json] [--swiftlint-version VERSION] [--llvm-version VERSION]\nA producer manifest and both tool versions are required for verified measurements. Missing or ambiguous measurements remain null.",
      );
      process.exit(0);
    }
    const a = parseArgs(process.argv.slice(2), [
      "--root",
      "--complexity",
      "--coverage",
      "--out",
      "--source-prefix",
      "--source-manifest",
      "--swiftlint-version",
      "--llvm-version",
    ]);
    if (!a["--root"] || !a["--complexity"] || !a["--coverage"] || !a["--out"])
      throw new Error(
        "Usage: bun swift-crap.ts --root SOURCE --complexity LINT.json --coverage LLVM.json --out SNAPSHOT.json [--source-prefix COLLECTOR_ROOT] [--source-manifest PATH_TO_SHA256.json] [--swiftlint-version VERSION] [--llvm-version VERSION]",
      );
    const load = (p: string) => JSON.parse(readFileSync(p, "utf8"));
    const r = adaptSwift({
      root: a["--root"][0],
      lint: load(a["--complexity"][0]),
      coverage: load(a["--coverage"][0]),
      complexityInput: a["--complexity"][0],
      coverageInput: a["--coverage"][0],
      sourcePrefix: a["--source-prefix"]?.[0],
      manifest: a["--source-manifest"]
        ? load(a["--source-manifest"][0])
        : undefined,
      swiftlintVersion: a["--swiftlint-version"]?.[0],
      llvmVersion: a["--llvm-version"]?.[0],
    });
    writeFileSync(a["--out"][0], JSON.stringify(r, null, 2) + "\n");
    console.log(
      JSON.stringify({
        functions: r.functions.length,
        mapped: r.functions.filter((f) => f.status === "mapped").length,
        sourceBinding: r.provenance.sourceBinding,
        elapsedMilliseconds: r.elapsedMilliseconds,
      }),
    );
  } catch (e) {
    console.error(e instanceof Error ? e.message : String(e));
    process.exitCode = 1;
  }
}
