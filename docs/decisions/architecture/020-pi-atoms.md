# 020 · Scoped Factory workers

Unit 33, 2026-12-16. The owner requested disposable Pi sessions and shared evaluation.
Keep the existing worker default while measuring quality, cost per accepted delivery and retries.
A first live two-step Pi run integrated both patches. This establishes feasibility only.

For local atom queues, set `worker` to `pi` or `scoped` in the coder config. Both use the same
prompt and file tools. The latter is a Python control. Pi uses the agent core in Skills Lab's
Pi 1.10.0 cache. Override `pi_prefix` with the absolute Node installation prefix containing
bin/node and the global Pi package. Only use operator-controlled installations and configs.
Each attempt starts clean. Factory supplies the provider, GPU accounting, tools and conversation
history. Pi controls tool execution and continuation. No Pi extensions or host shell are exposed.
The read tool accepts declared paths. Edit and write accept only writable paths. Check runs the
existing read-only verifier, which can run project code across the repository and return diagnostics.
Scope limits direct tool access. It cannot provide secrecy between files inside the test environment.
A final text response submits work. Failure evidence goes back through the normal retry and planner loop.

Declare a dependency by listing its output file in the next atom's read or writable paths.
The queue publishes accepted source files through Git with version, producer, commit and SHA-256
in task.json. A mismatched blob stops the handoff. This avoids a second mutable artifact database.
Keep closely coupled changes together. Requests for undeclared context require replanning.

## Evaluate

Under the GPU batch lease run
`python3 -m ops.factory.skillbench OUT CODER.json SKILL_DIR --repeats 3 --split search`.
Prepare OUT/atoms.json using ops/factory/replay.py pick. For a multi-step case replace its
atom field with a chain array of ordered atom definitions from the same starting commit.
Use a fresh OUT per worker and skill. Keep model, settings, cases and seed count fixed.
Use scoped versus pi to isolate agent-loop effects. The native worker also changes tool access.
Workbench shows execution totals and trial history. Elapsed time includes contention.
Injection records the configured text, with no inference about whether the model followed it.

Repeated baseline failures or retries on distinct search cases feed Studio's existing proposal
library. Use --split confirm with unseen independent cases reserved before generation.
Never use confirmation cases as generation inputs. An optional skill_evidence array
in the coder config names operator-trusted entries with skill (directory), search and confirm
(report paths). The first matching candidate needs two disjoint reports with at least 20
cases and two repeats each, matching runtime profile and revision, candidate findings,
nonnegative lower pass bounds and no higher tokens per success. These conservative thresholds
are engineering defaults. Case hashes detect exact duplicates only. Operators must check for
semantic overlap. Explicit skill_file takes precedence. Selection never publishes a skill.
