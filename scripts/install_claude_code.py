#!/usr/bin/env python3
"""Install dependencies and configure a project with SWELSP MCP tools loaded upfront."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

# Serena fork commit used by the installer; keep in sync with the vendor/serena-fork submodule.
SERENA_COMMIT = 'daa98c404a96a9b2afc0a307defb3e872cc797b4'
SERENA_REQUIREMENT = f'serena-agent @ git+https://github.com/Gwihwan-Go/serena.git@{SERENA_COMMIT}'


def installed_serena_commit(python, env):
    """Commit of the serena-agent in the venv: None if absent, 'unknown' if not installed from git."""
    probe = ("import json, importlib.metadata as m\n"
             "try:\n"
             "    dist = m.distribution('serena-agent')\n"
             "except m.PackageNotFoundError:\n"
             "    raise SystemExit\n"
             "try:\n"
             "    print(json.loads(dist.read_text('direct_url.json'))['vcs_info']['commit_id'])\n"
             "except Exception:\n"
             "    print('unknown')")
    out = subprocess.run([str(python), '-c', probe], env=env, capture_output=True, text=True).stdout.strip()
    return out or None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--venv', type=Path, default=Path.home() / '.local/share/swelsp/venv')
    parser.add_argument('--mode', choices=('project', 'full', 'custom'))
    parser.add_argument('--include', action='append', default=[])
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error('Python 3.12+ is required')
    if not shutil.which('claude'):
        parser.error('Install Claude Code first: https://code.claude.com/docs/en/setup')
    project = args.project.resolve(strict=True)
    if not project.is_dir():
        parser.error('--project must be a directory')
    source = Path(__file__).resolve().parents[1]
    target = args.venv.absolute()
    if not (target / 'pyvenv.cfg').exists():
        if target.exists() and any(target.iterdir()):
            parser.error('--venv is not an empty directory or a virtual environment')
        venv.create(target, with_pip=True)
    python = target / 'bin/python'
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    env.pop('PYTHONHOME', None)
    env['PYTHONNOUSERSITE'] = '1'
    # Serena's version number does not change between fork commits, so pip would keep an older
    # build. Remove it first when the installed commit differs from the pin.
    current = installed_serena_commit(python, env)
    if current and current != SERENA_COMMIT:
        print(f'Upgrading Serena fork {current[:7]} -> {SERENA_COMMIT[:7]}', flush=True)
        subprocess.run([str(python), '-m', 'pip', 'uninstall', '-y', 'serena-agent'], env=env, check=True)
    subprocess.run([str(python), '-m', 'pip', 'install', str(source), SERENA_REQUIREMENT], env=env, check=True)
    scope_args = ['--mode', args.mode] if args.mode else []
    for item in args.include:
        scope_args += ['--include', item]
    subprocess.run([str(python), '-m', 'swelsp_core.cli', 'install', 'claude-code', '--project', str(project), *scope_args], env=env, check=True)


if __name__ == '__main__':
    main()
