---
name: lite-matt-tickets
description: "Break a plan into small tracer-bullet steps with their dependencies. Use to split a larger job before doing it."
---

# Orchestrator (lite Matt to-tickets)

Break the work into tracer-bullet steps: vertical slices, each a narrow but complete path through every layer it needs, verifiable on its own.

1. Understand the current code first: explore until you know where the change belongs. Use the project's own names.
2. Look for a prefactor that makes the change easy; if there is one, it is the first step. Make the change easy, then make the easy change.
3. Each step: what end-to-end behavior it makes work, and which steps must finish before it (its blockers). A step with no blockers can start at once.
4. Keep steps small and ordered by their blockers. A wide mechanical change (rename across many files) goes expand, migrate, contract: add the new form, move callers over, then remove the old form.
5. Name the places each step changes; leave out places that only relate to it.
