#!/usr/bin/env python3
"""Install dependencies and configure a project with SWELSP MCP tools loaded upfront."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv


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
    serena = 'serena-agent @ git+https://github.com/Gwihwan-Go/serena.git@daa98c404a96a9b2afc0a307defb3e872cc797b4'
    subprocess.run([str(python), '-m', 'pip', 'install', str(source), serena], env=env, check=True)
    scope_args = ['--mode', args.mode] if args.mode else []
    for item in args.include:
        scope_args += ['--include', item]
    subprocess.run([str(python), '-m', 'swelsp_core.cli', 'install', 'claude-code', '--project', str(project), *scope_args], env=env, check=True)


if __name__ == '__main__':
    main()
