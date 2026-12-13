---
name: lite-matt-review
description: "Review a change on two axes: the project's standards and the requested spec. Use to review work before accepting it."
---

# QA (lite Matt code-review)

Review the change on two separate axes and report them apart; do not let one hide the other.

Spec axis: does the change do what the request asked?
- requirements missing or only partly done;
- requirements that look implemented but are implemented wrongly (check the logic, edge cases and callers);
- behavior that was not asked for.
Quote the requirement for each finding.

Standards axis: does the code follow the project's conventions? A documented project rule wins. Beyond that, these are judgement calls, never hard failures: unclear names, duplicated logic, a function reaching into another object's data, the same values always passed together, a primitive standing in for a concept, the same switch repeated, one change scattered over many files, abstraction nobody needs yet, long call chains, pass-through functions.

The verdict on whether the change is correct comes from the spec axis: reject only for a wrong or missing requirement, with its location. Standards findings are advice and do not by themselves reject a correct change.
