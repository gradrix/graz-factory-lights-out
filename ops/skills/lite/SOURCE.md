# Source

Lite arms (user idea 2026-12-09: SFLO and Matt skills rewritten for small models). One file per role, 70–250 words, written by the agent from the pinned copies in `../sflo` (simonasrazm/skills 4f2c724, MIT) and `../matt` (mattpocock/skills 9169c92, MIT). Each keeps its source's method and drops what a local role cannot use: sub-agents, trackers, asking the user, report files, linked references.

| Role | sflo/ from | matt/ from |
|---|---|---|
| coder | s-dev | tdd (with tests.md, mocking.md) |
| qa | s-qa | code-review (two axes; the smell list kept; added: only the spec axis decides accept or reject, as the role must return one verdict) |
| researcher | smart-shot (resolve, discover, act, verify) | research |
| orchestrator | s-waydriver | to-tickets |

They are benchmark arms (`ops/skills/arms.json`: `sflo-lite`, `matt-lite`); editing a file changes the arm, so record the commit with every result.
