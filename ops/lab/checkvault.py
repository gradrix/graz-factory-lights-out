"""Placeholder vault for lab check runs (unit 09): the same variable names as home-lab's vault, no real values.

  checkvault.py ANSIBLE_DIR VAULT_PASS_FILE OUT_DIR    # runs in the gflo-lab-runner image, trusted side only

Reads the committed base (never a factory patch) and writes, at the same relative paths under OUT_DIR, a plain
copy of every vault-encrypted file with each string value replaced by a placeholder, and of every file with inline
`!vault` values with those values replaced. The untrusted check container gets OUT_DIR laid over its clone and no
vault password, so no output of a check run can carry a real secret.
"""
import re
import sys
from pathlib import Path

PLACEHOLDER = 'gflo-placeholder'
# `key: !vault |` followed by the indented header and hex lines of the encrypted value.
INLINE = re.compile(r'!vault[ \t]*\|[-+]?[ \t]*\n(?:[ \t]+(?:\$ANSIBLE_VAULT\S*|[0-9a-fA-F]+)[ \t]*(?:\n|$))+')


def placeholders(value):
    if isinstance(value, dict):
        return {key: placeholders(item) for key, item in value.items()}
    if isinstance(value, list):
        return [placeholders(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return PLACEHOLDER


def inline(text):
    return INLINE.sub(f'"{PLACEHOLDER}"\n', text)


def build(ansible_dir, decrypt, out):
    """Write placeholder copies under out; return their relative paths. decrypt(bytes) -> str."""
    import yaml
    written = []
    for path in sorted(Path(ansible_dir).rglob('*')):
        if not path.is_file() or path.is_symlink() or '.git' in path.parts:
            continue
        try:
            text = path.read_text()
        except (UnicodeDecodeError, OSError):
            continue
        if text.startswith('$ANSIBLE_VAULT'):
            try:
                content = yaml.safe_dump(placeholders(yaml.safe_load(decrypt(text.encode()))), sort_keys=False)
            except Exception as error:  # undecryptable or not YAML: nothing of it reaches the check run
                print(f"{path.relative_to(ansible_dir)}: placeholder only ({type(error).__name__})", file=sys.stderr)
                content = PLACEHOLDER + "\n"
        elif '!vault' in text:
            content = inline(text)
        else:
            continue
        relative = path.relative_to(ansible_dir)
        (Path(out) / relative).parent.mkdir(parents=True, exist_ok=True)
        (Path(out) / relative).write_text(content)
        written.append(str(relative))
    return written


def main():
    from ansible.constants import DEFAULT_VAULT_ID_MATCH
    from ansible.parsing.vault import VaultLib, VaultSecret
    ansible_dir, password_file, out = sys.argv[1:4]
    vault = VaultLib([(DEFAULT_VAULT_ID_MATCH, VaultSecret(Path(password_file).read_bytes().strip()))])
    for relative in build(ansible_dir, lambda data: vault.decrypt(data).decode(), out):
        print(relative)


if __name__ == '__main__':
    main()
