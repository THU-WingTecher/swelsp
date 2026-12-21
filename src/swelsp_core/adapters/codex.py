"""Project-local Codex MCP and annotation hooks; preserve user configuration."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
import tomllib

from ..codex_hook import TOOLS

BEGIN, END = '# swelsp:begin', '# swelsp:end'
HOOK_MODULE = 'swelsp_core.codex_hook'
# Codex starts MCP servers with a minimal environment; forward proxy settings.
PROXY_VARS = ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'no_proxy', 'all_proxy')


def _own_hook(handler: dict) -> bool:
    try:
        parts = shlex.split(handler.get('command', ''))
        return len(parts) == 3 and parts[1:] == ['-m', HOOK_MODULE]
    except ValueError:
        return False


def install(project: Path) -> None:
    project = project.resolve(strict=True)
    if not project.is_dir():
        raise ValueError(f'Not a directory: {project}')
    config_path = project / '.codex/config.toml'
    hooks_path = project / '.codex/hooks.json'
    original = {p: p.read_bytes() if p.exists() else None for p in (config_path, hooks_path)}
    config = (original[config_path] or b'').decode('utf-8')
    tomllib.loads(config)  # Reject malformed existing files before any write.
    start = finish = None
    if BEGIN in config or END in config:
        if config.count(BEGIN) != 1 or config.count(END) != 1 or config.index(BEGIN) > config.index(END):
            raise ValueError('Malformed SWELSP markers in .codex/config.toml')
        start, finish = config.index(BEGIN), config.index(END) + len(END)
        base = config[:start] + config[finish:]
    else:
        base = config
    parsed = tomllib.loads(base)
    if 'swelsp' in parsed.get('mcp_servers', {}):
        raise ValueError('Existing unmanaged swelsp MCP entry; preserve or remove it explicitly before installing')
    if parsed.get('features', {}).get('hooks') is False:
        raise ValueError('Project disables hooks; explicitly enable them before installing SWELSP')
    q = json.dumps
    block = '\n'.join([
        BEGIN, '[mcp_servers.swelsp]', f'command = {q(sys.executable)}',
        f'args = {q(["-m", "swelsp_core.cli", "mcp", "--project", str(project)])}',
        'startup_timeout_sec = 30', 'tool_timeout_sec = 300',
        f'enabled_tools = {q(list(TOOLS))}',
        'env = { PYTHONNOUSERSITE = "1" }', f'env_vars = {q(list(PROXY_VARS))}', END,
    ])
    config = (config[:start] + block + config[finish:]) if start is not None else config + ('\n' if config else '') + block + '\n'
    tomllib.loads(config)
    settings = json.loads(original[hooks_path] or '{}')
    if not isinstance(settings, dict) or not isinstance(settings.get('hooks', {}), dict):
        raise ValueError('.codex/hooks.json must contain an object of hook events')
    hooks = settings.setdefault('hooks', {})
    command = shlex.join([sys.executable, '-m', HOOK_MODULE])
    matcher = 'Bash|' + '|'.join('mcp__swelsp__' + name for name in TOOLS)
    for event, match in (('SessionStart', None), ('PreToolUse', matcher), ('PostToolUse', 'Bash')):
        entries = hooks.get(event, [])
        if not isinstance(entries, list):
            raise ValueError(f'{event} hooks must be an array')
        retained = []
        for entry in entries:
            others = [h for h in entry['hooks'] if not _own_hook(h)]
            if others:
                retained.append({**entry, 'hooks': others})
        new = {'hooks': [{'type': 'command', 'command': command, 'timeout': 5}]}
        if match:
            new['matcher'] = match
        hooks[event] = retained + [new]

    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.swelsp-', dir=path.parent)
        try:
            if path.exists():
                os.fchmod(fd, path.stat().st_mode & 0o777)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
            os.replace(temp, path)
        finally:
            if os.path.exists(temp):
                os.unlink(temp)

    written = []
    try:
        for path, data in ((config_path, config.encode()), (hooks_path, (json.dumps(settings, indent=2) + '\n').encode())):
            if original[path] is not None:
                backup = path.with_name(path.name + '.swelsp-backup')
                if not backup.exists():
                    backup.write_bytes(original[path])
                    backup.chmod(0o600)
            write(path, data)
            written.append(path)
    except Exception:
        for path in reversed(written):
            if original[path] is None:
                path.unlink(missing_ok=True)
            else:
                write(path, original[path])
        raise
    print(f'SWELSP configured for Codex in {project}. Start Codex here, trust this project, '
          'review/approve the SWELSP hooks, then check /mcp and /hooks. Restart after installation. '
          'User-global config, model and sandbox permissions were not changed.')
