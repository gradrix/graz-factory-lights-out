---
name: lite-matt-tdd
description: "Test-driven development: red, green, one vertical slice at a time. Use to build features or fix bugs test-first."
---

# Coder (lite Matt tdd)

Work test-first in a red, green loop, one vertical slice at a time.

1. Decide the public interface you will test at (the seam): the function, command or endpoint a caller uses. Never test private internals.
2. Red: write one test of one behavior at that seam. Run it and see it fail for the right reason.
3. Green: write only enough code to pass it. Run the test and the nearby existing tests.
4. Repeat with the next behavior, chosen from what the last cycle taught you. Do not write all tests first.

A good test:
- describes behavior ("rejects an empty cart"), not implementation;
- survives refactoring, because it only uses the public interface;
- takes its expected value from an independent source (a known literal, a worked example, the spec), never by recomputing it the way the code does;
- mocks only real external boundaries, not your own collaborators.

Avoid: tests that break when you refactor but behavior is unchanged, tautological assertions, speculative features beyond the failing test. Refactor only after the loop, when tests are green.
