.PHONY: cpu-check test check rig-check rig-gate rig-bench coverage doctor

test:  # host Python: rig/runtime only; use `make check` on the development machine
	python3 -m unittest discover -s tests -v

check:
	ops/check.sh

rig-check:
	ops/rig_check.sh

rig-gate:  # LABEL=name [ARGS="--smoke"]; docs/model-upgrade.md
	ops/rig_gate.sh $(LABEL) $(ARGS)

rig-bench:  # [NAME=gflo-bench] rebuild the private benchmark on the rig from ops/benchmark/seed
	ops/rig_bench.sh $(NAME)

coverage:
	.venv/bin/coverage erase
	.venv/bin/coverage run -m unittest discover -s tests -v
	.venv/bin/coverage combine
	.venv/bin/coverage report

doctor:
	python3 -m gflo doctor

cpu-check:  # verify public main across local and remote CPU workers
	ops/factory/cpu_check.sh

.PHONY: cpu-check-live
cpu-check-live:
	GFLO_CPU_REPORT=1 ops/factory/cpu_check.sh
