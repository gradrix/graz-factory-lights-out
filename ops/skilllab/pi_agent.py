"""Harbor's Pi agent without the per-trial download (skills lab, 2026-12-15).

Harbor installs nvm, Node and Pi into every trial container from the internet (about 25 s of a 1-5 minute run). The
cell mounts a copy prepared once by `pi_cache.sh` (Harbor's own install snippet, Pi pinned) read-only at CACHE, and
install() links it as ~/.nvm, which is where Harbor's Pi runs from (`. ~/.nvm/nvm.sh; pi ...`). Every trial still
starts in a fresh container with a fresh Pi session; read-only means no run can change what the next one gets.
Without the mount (or on a copy with another Pi version) it falls back to Harbor's normal install.

Used as `harbor run -a ops.skilllab.pi_agent:CachedPi` with PYTHONPATH at the code root.
"""
import shlex

from harbor.agents.installed.pi import Pi

CACHE = '/opt/skilllab-pi'


class CachedPi(Pi):
    async def install(self, environment) -> None:
        want = shlex.quote(self._version or '')
        link = (f'set -eu; [ -s {CACHE}/.nvm/nvm.sh ] && [ "$(cat {CACHE}/VERSION 2>/dev/null)" = {want} ] || exit 3; '
                f'rm -rf "$HOME/.nvm"; ln -s {CACHE}/.nvm "$HOME/.nvm"; '
                f'. "$HOME/.nvm/nvm.sh"; test "$(pi --version 2>/dev/null | tail -n 1)" = {want} || exit 4')
        result = await self.exec_as_agent(environment, command=link)
        if getattr(result, 'return_code', 1) != 0:
            self.logger.warning(f'no prepared Pi at {CACHE} (exit {getattr(result, "return_code", "?")}): installing it')
            await self.exec_as_agent(environment, command='rm -f "$HOME/.nvm" 2>/dev/null || true')
            await super().install(environment)
