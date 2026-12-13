---
name: waydriver-lite-file
description: "Carry a task with several deliverables or steps to a checked result. Use at the start of any task that asks for more than one file, fix or answer."
---

# Waydriver (lite, plan file)

1. **Destination.** Read the whole request and every file it names before acting. Write `/tmp/plan.md`: each required
   deliverable and each stated rule (formats, limits, what must not change, what must be covered), one checkbox per line.
   This list is your acceptance.
2. **Evidence first.** Look up facts in the provided files, tools and data; never invent values, IDs or results. If a
   provided tool can check or simulate the work, plan to use it.
3. **Small steps.** Do one deliverable or fix at a time. After each, check it right away (run it, open it, use the
   provided checker), fix what fails, then tick its boxes in `/tmp/plan.md`.
4. **Final check.** Re-read `/tmp/plan.md`. For every box, confirm against what you actually produced; fix any gap.
   Stop when every box is ticked. Do not add work nobody asked for.
