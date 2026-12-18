"""Strict, non-fallback symbol probe used by the bridge launcher."""
import argparse
import json
from pathlib import Path
import socket
import subprocess

EXTENSIONS = {'.java', '.py', '.ts', '.tsx', '.js', '.go', '.rb', '.rs', '.php', '.cs', '.cpp', '.c', '.cc', '.cxx', '.h', '.hpp', '.hxx'}

def candidates(root):
    result = subprocess.run(['git', '-C', str(root), 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], capture_output=True, check=True)
    selected = sorted({name for name in result.stdout.decode().split('\0') if name and Path(name).suffix in EXTENSIONS and not ({'dist', 'node_modules', '.git', 'build', 'vendor', 'fixtures', 'generated', 'target'} & set(Path(name).parts)) and not name.endswith(('.d.ts', '.d.tsx')) and (Path(root) / name).is_file()})
    project = Path(root)/'.serena/project.yml'
    if project.exists():
        import yaml  # supplied by the Serena bridge environment
        languages = (yaml.safe_load(project.read_text()) or {}).get('languages', [])
        extensions = {'rust':{'.rs'}, 'ruby':{'.rb','.rake'}, 'java':{'.java'},
                      'python':{'.py','.pyi'}, 'php':{'.php'}, 'go':{'.go'},
                      'c':{'.c','.h'}, 'cpp':{'.cpp','.cc','.cxx','.h','.hpp','.hxx'},
                      'typescript':{'.js','.jsx','.ts','.tsx'}, 'typescript_vts':{'.js','.jsx','.ts','.tsx'}}
        known = [extensions[lang] for lang in languages if lang in extensions]
        if known and len(known)==len(languages):
            allowed=set().union(*known)
            selected=[name for name in selected if Path(name).suffix in allowed]
    return selected


def valid_symbols(raw):
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return False
    def valid(item):
        return isinstance(item, dict) and bool(item.get('name') or item.get('name_path')) and isinstance(item.get('kind'), int)
    kinds = {'File', 'Module', 'Namespace', 'Package', 'Class', 'Method', 'Property',
             'Field', 'Constructor', 'Enum', 'Interface', 'Function', 'Variable',
             'Constant', 'String', 'Number', 'Boolean', 'Array', 'Object', 'Key',
             'Null', 'EnumMember', 'Struct', 'Event', 'Operator', 'TypeParameter'}
    if isinstance(data, dict) and any(key in kinds and isinstance(names, list)
                                     and any((isinstance(name, str) and name.strip()) or (isinstance(name, dict) and isinstance(name.get('name'), str) and name['name'].strip()) for name in names)
                                     for key, names in data.items()):
        return True
    # Older overview versions use either a list or a filename-keyed mapping.
    groups = data.values() if isinstance(data, dict) else [data]
    return any(isinstance(group, list) and any(valid(item) for item in group) for group in groups)

def usable_symbol(name):
    # Synthetic callback names are not stable find_symbol name paths.
    return isinstance(name, str) and bool(name.strip()) and not any(x in name for x in ('callback', 'lambda', '<anonymous>', '(', ')'))


def first_symbol(raw):
    """Choose a real top-level symbol for a read-only tool-chain canary."""
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    def visit(value):
        if isinstance(value, dict):
            if (value.get('name_path') or value.get('name')) and value.get('kind') not in (1, 3, 4):
                name = value.get('name_path') or value.get('name')
                return name if usable_symbol(name) else None
            for key in ('Class', 'Function', 'Method', 'Struct', 'Interface', 'Enum', 'Module'):
                if key in value:
                    found = visit(value[key])
                    if found:
                        return found
            for key, child in value.items():
                if key in ('Package', 'Namespace', 'File'):
                    continue
                found = visit(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                if isinstance(child, str) and usable_symbol(child):
                    return child
                found = visit(child)
                if found:
                    return found
        return None
    return visit(data)


def probe(sock, relative_path, timeout=30):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(sock)
        conn.sendall((json.dumps({'tool': '__warmup_symbols__', 'budget_s': max(0.1, min(20, timeout-2)), 'args': {'relative_path': relative_path}}) + '\n').encode())
        data = bytearray()
        while b'\n' not in data:
            part = conn.recv(65536)
            if not part:
                break
            data.extend(part)
        reply = json.loads(data)
    raw = reply.get('output')
    ready = reply.get('ok') is True and valid_symbols(raw)
    return ready, {'file': relative_path, 'semantic_ready': ready, 'symbol': first_symbol(raw) if ready else None, 'diagnostic': str(raw if reply.get('ok') else reply.get('error'))[:1000]}

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--socket')
    parser.add_argument('--file')
    args = parser.parse_args()
    if not args.socket:
        print('\n'.join(candidates(args.root)))
        return 0
    try:
        ready, diagnostic = probe(args.socket, args.file)
    except Exception as exc:
        ready, diagnostic = False, {'file': args.file, 'semantic_ready': False, 'error': f'{type(exc).__name__}: {exc}'}
    print(json.dumps(diagnostic))
    return 0 if ready else 1

if __name__ == '__main__':
    raise SystemExit(main())
