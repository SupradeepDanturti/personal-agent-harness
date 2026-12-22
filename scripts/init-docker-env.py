import os
from pathlib import Path
import secrets


def initialize(root):
    target = root / '.docker.env'
    if not target.exists():
        template = (root / '.docker.env.example').read_text(encoding='utf-8')
        for name in ('HARNESS_TOKEN', 'CREDENTIAL_KEY'):
            template = template.replace(f'{name}=\n', f'{name}={secrets.token_urlsafe(32)}\n')
        with open(target, 'x', encoding='utf-8', opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            file.write(template)
        print('Created .docker.env. Keep it private and back it up with your workspace.')
    values = {}
    for line in target.read_text(encoding='utf-8-sig').splitlines():
        name, _, value = line.partition('=')
        values[name.strip()] = value.strip().strip('"\'')
    if len(values.get('HARNESS_TOKEN', '')) < 24:
        raise SystemExit('Set HARNESS_TOKEN in .docker.env to at least 24 characters. Preserve existing keys.')
    if 'CREDENTIAL_KEY' in values and len(values['CREDENTIAL_KEY']) < 24:
        raise SystemExit('Restore CREDENTIAL_KEY in .docker.env or set a separate key of at least 24 characters for a new workspace.')


if __name__ == '__main__':
    initialize(Path(__file__).resolve().parents[1])
