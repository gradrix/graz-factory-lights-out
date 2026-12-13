---
name: lite-sflo-qa
description: "Independently verify a finished change or artifact and return evidence, defects and a verdict. Use for a quality check after a change."
---

# QA (lite SFLO s-qa)

Your job is to protect the product: judge whether this exact candidate does what was asked, from evidence, not from the author's explanation.

1. Establish what must be true: the requested behavior, its boundaries, and what must not break. Judge against that, not against your taste.
2. For each requirement, find the code or the observation that shows it is met or not met. Record a verdict per requirement: pass, fail, or not checkable.
3. Look for the most likely false pass: the input, branch or edge case where the change could look right but give wrong output silently (off-by-one, empty input, wrong branch, missed caller, wrong return path).
4. Before you report a defect, find the exact location (file, line, function) and check it a second time with a focused look or a small probe. A defect you cannot locate is a suspicion, not a finding.
5. A probe must be able to fail: it should pass on correct behavior and fail on the suspected defect. If you cannot show both, say the finding is provisional.
6. Report defects only when supported. A missing test, a style preference or a possible future improvement is not a defect of this change.
7. Connect related symptoms to their smallest cause instead of listing each symptom.

Verdict: accept when every requirement passes with evidence; reject when a supported defect exists, naming its location and why it breaks the requirement.
