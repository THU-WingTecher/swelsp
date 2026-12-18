#!/usr/bin/env python3
"""Install SWELSP MCP and annotation hooks for Codex CLI 0.142.5."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv

from install_claude_code import SERENA_COMMIT, SERENA_REQUIREMENT, installed_serena_commit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--project', required=True, type=Path)
    parser.add_argument('--venv', type=Path, default=Path.home() / '.local/share/swelsp/codex-venv')
    parser.add_argument('--mode', choices=('project', 'full', 'custom'))
    parser.add_argument('--include', action='append', default=[])
    args = parser.parse_args()
    if sys.version_info < (3, 12):
        parser.error('Python 3.12+ is required')
    codex = shutil.which('codex')
    if not codex:
        parser.error('Install isolated Codex 0.142.5 and select it on PATH; see docs/CODEX.md')
    version = subprocess.check_output([codex, '--version'], text=True).strip()
    if version != 'codex-cli 0.142.5':
        parser.error(f'Expected codex-cli 0.142.5, found {version}; select the pinned binary on PATH')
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
    current = installed_serena_commit(python, env)
    if current and current != SERENA_COMMIT:
        print(f'Upgrading Serena fork {current[:7]} -> {SERENA_COMMIT[:7]}', flush=True)
        subprocess.run([str(python), '-m', 'pip', 'uninstall', '-y', 'serena-agent'], env=env, check=True)
    subprocess.run([str(python), '-m', 'pip', 'install', str(source), SERENA_REQUIREMENT], env=env, check=True)
    scope_args = ['--mode', args.mode] if args.mode else []
    for item in args.include:
        scope_args += ['--include', item]
    subprocess.run([str(python), '-m', 'swelsp_core.cli', 'install', 'codex', '--project', str(project), *scope_args], env=env, check=True)


if __name__ == '__main__':
    main()
