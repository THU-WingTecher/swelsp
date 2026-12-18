#!/usr/bin/env python3
"""Prepare immutable runtime inputs; manage one no-model Docker LSP instance.

prepare never starts Docker. start/request/stop are executor-only live actions.
Runtime failures are preserved, never substituted by a host bridge or grep.
"""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import time


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024*1024), b''):
            h.update(chunk)
    return h.hexdigest()


def tree(path):
    root = Path(path)
    if root.is_file():
        return {'file': digest(root)}
    result = {}
    for file in sorted(root.rglob('*')):
        rel = str(file.relative_to(root))
        if '.git' in file.relative_to(root).parts:
            raise ValueError('Git metadata forbidden in runtime mount: ' + str(file))
        if file.is_symlink():
            result[rel] = {'link': os.readlink(file)}
        elif file.is_file():
            result[rel] = {'sha256': digest(file), 'mode': file.stat().st_mode & 0o777}
        elif not file.is_dir():
            raise ValueError('Special file forbidden in runtime mount: ' + str(file))
    return result


def git(source, *args, **kwargs):
    env = {k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
               GIT_AUTHOR_NAME='SWELSP fixture', GIT_AUTHOR_EMAIL='fixture@localhost',
               GIT_COMMITTER_NAME='SWELSP fixture', GIT_COMMITTER_EMAIL='fixture@localhost',
               GIT_AUTHOR_DATE='2000-01-01T00:00:00Z', GIT_COMMITTER_DATE='2000-01-01T00:00:00Z')
    # Large instance trees can trigger background auto-gc immediately after
    # commit. It races the following metadata walk and removes loose object
    # directories mid-rglob. Keep the synthetic one-commit repo stable.
    return subprocess.run(['git','-c','gc.auto=0','-C',str(source), *args], env=env, check=True, **kwargs)


def archive_target_tree(source, commit, output):
    """Export all target blobs regardless of export-ignore; never Git objects/refs."""
    entries = git(source, 'ls-tree', '-rz', '--full-tree', commit,
                  capture_output=True).stdout.split(b'\0')
    rows = []
    for entry in filter(None, entries):
        meta, name = entry.split(b'\t', 1)
        mode, kind, oid = meta.split()
        path = os.fsdecode(name)
        if Path(path).is_absolute() or '..' in Path(path).parts or '.git' in Path(path).parts:
            raise ValueError('Unsafe target path: ' + path)
        if mode == b'160000' and kind == b'commit':
            continue  # Gitlink content is intentionally not materialized.
        if kind != b'blob' or mode not in (b'100644', b'100755', b'120000'):
            raise ValueError('Unsupported target entry: ' + repr(entry))
        rows.append((mode, oid, path))
    data = git(source, 'cat-file', '--batch', input=b''.join(oid+b'\n' for _,oid,_ in rows),
               capture_output=True).stdout
    cursor = 0
    with tarfile.open(output, 'w') as tar:
        for mode, oid, path in rows:
            end = data.index(b'\n', cursor)
            actual, kind, size = data[cursor:end].split()
            if actual != oid or kind != b'blob':
                raise ValueError('Unexpected Git blob response')
            size = int(size); cursor = end + 1
            blob = data[cursor:cursor+size]; cursor += size
            if len(blob) != size or data[cursor:cursor+1] != b'\n':
                raise ValueError('Truncated Git blob response')
            cursor += 1
            item = tarfile.TarInfo(path)
            if mode == b'120000':
                item.type = tarfile.SYMTYPE; item.linkname = os.fsdecode(blob); item.mode = 0o777
                tar.addfile(item)
            else:
                item.mode = 0o755 if mode == b'100755' else 0o644; item.size = size
                tar.addfile(item, io.BytesIO(blob))
        if cursor != len(data):
            raise ValueError('Unexpected trailing Git data')


# Limits are explicit and apply to the transport, not silent truncation.
LOG_MAX_BYTES = 8 * 1024**3
LOG_TIMEOUT_S = 600
LOG_STDERR_MAX_BYTES = 1024**2
LOG_EXPORT_SCRIPT = r'''
import hashlib, io, json, os, stat, sys, tarfile
from pathlib import Path
root = Path('/tmp/swelsp-container')
manifest = {}
with tarfile.open(fileobj=sys.stdout.buffer, mode='w|') as archive:
    for path in sorted(root.iterdir()):
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode) or path.suffix not in ('.log', '.json'):
            continue
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024*1024), b''):
                digest.update(chunk)
            stream.seek(0)
            info = tarfile.TarInfo(path.name); info.size = before.st_size; info.mode = 0o600
            archive.addfile(info, stream)
        after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
            raise RuntimeError('Log changed during export: ' + path.name)
        manifest[path.name] = {'size':before.st_size, 'sha256':digest.hexdigest()}
    if 'bridge.log' not in manifest:
        raise RuntimeError('bridge.log missing')
    body = json.dumps(manifest, sort_keys=True).encode()
    info = tarfile.TarInfo('EXPORT-MANIFEST.json'); info.size = len(body); info.mode = 0o600
    archive.addfile(info, io.BytesIO(body))
'''


def stream_logs(command, destination, *, max_bytes=LOG_MAX_BYTES,
                timeout=LOG_TIMEOUT_S, stderr_max=LOG_STDERR_MAX_BYTES):
    """Bounded-memory stream; incomplete artifacts retained and never marked complete."""
    import selectors
    destination.mkdir(parents=True, exist_ok=False)
    partial = destination/'logs.tar.partial'
    errors = destination/'export.stderr'
    result = {'complete':False, 'argv':command, 'max_bytes':max_bytes,
              'timeout_seconds':timeout, 'stderr_max_bytes':stderr_max,
              'bytes_received':0, 'stderr_bytes':0, 'returncode':None}
    proc = None; started = time.monotonic()
    try:
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
        with partial.open('xb') as out, errors.open('xb') as err, selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ, (out, 'bytes_received', max_bytes))
            sel.register(proc.stderr, selectors.EVENT_READ, (err, 'stderr_bytes', stderr_max))
            while sel.get_map():
                remaining = timeout - (time.monotonic()-started)
                if remaining <= 0:raise TimeoutError('Log export deadline exceeded')
                for key, _ in sel.select(min(remaining, 0.2)):
                    chunk = os.read(key.fileobj.fileno(), 1024*1024)
                    if not chunk:
                        sel.unregister(key.fileobj);continue
                    target, field, limit = key.data
                    if result[field]+len(chunk)>limit:
                        raise ValueError('Log export limit exceeded: '+field)
                    target.write(chunk);result[field]+=len(chunk)
            result['returncode'] = proc.wait(timeout=max(0.001,timeout-(time.monotonic()-started)))
        if result['returncode'] != 0:raise RuntimeError('Log export subprocess failed')
        hashes = {}; manifest = None; extracted = 0
        files = destination/'files'; files.mkdir()
        with tarfile.open(partial, 'r|') as archive:
            for item in archive:
                if time.monotonic()-started >= timeout:raise TimeoutError('Log verification deadline exceeded')
                extracted += item.size
                if item.size < 0 or extracted > max_bytes:raise ValueError('Expanded log limit exceeded')
                if not item.isfile() or Path(item.name).name != item.name or item.name in hashes:
                    raise ValueError('Unsafe or duplicate archive member: '+item.name)
                if manifest is not None:raise ValueError('Unexpected member after manifest')
                stream = archive.extractfile(item)
                if item.name == 'EXPORT-MANIFEST.json':
                    if item.size>1024**2:raise ValueError('Manifest too large')
                    manifest = json.loads(stream.read());continue
                if Path(item.name).suffix not in ('.log','.json'):
                    raise ValueError('Unexpected log type')
                h = hashlib.sha256();size=0
                with (files/item.name).open('xb') as out:
                    while chunk := stream.read(1024*1024):
                        if time.monotonic()-started >= timeout:raise TimeoutError('Log verification deadline exceeded')
                        out.write(chunk);h.update(chunk);size+=len(chunk)
                hashes[item.name] = {'size':size, 'sha256':h.hexdigest()}
        if not manifest or manifest != hashes or 'bridge.log' not in hashes:
            raise ValueError('Missing or mismatching export manifest/log hashes')
        result.update(archive_sha256=digest(partial), files=hashes)
        partial.rename(destination/'logs.tar')
        result['complete'] = True
    except Exception as exc:
        result['error'] = f'{type(exc).__name__}: {exc}'
    finally:
        if proc is not None:
            if proc.poll() is None:
                import signal
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=10)
            result['returncode'] = proc.returncode
            proc.stdout.close();proc.stderr.close()
        result['elapsed_seconds'] = time.monotonic()-started
        (destination/'export-integrity.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


def driver_source(c):
    bundled = Path(__file__).resolve().parents[2]/'src'
    return bundled if (bundled/'swelsp_core/docker_transport.py').is_file() else Path(c['core_src'])


def prepare(config_path):
    c = json.loads(config_path.read_text())
    if not re.fullmatch(r'[a-z0-9][a-z0-9_.-]+', c['name']):
        raise ValueError('Unsafe unique container name')
    if not re.fullmatch(r'[0-9a-f]{40}', c['base_commit']):
        raise ValueError('Full target commit required')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', c['image_id']) or '@sha256:' not in c['image']:
        raise ValueError('Immutable image reference and image ID required')
    root = Path(c['output']).resolve()
    root.mkdir(parents=True, exist_ok=False)
    (root/'config.json').write_text(json.dumps(c, indent=2)+'\n')
    # Export only the exact target tree. Source objects, refs and remotes
    # are NEVER mounted, copied or made visible inside the instance container.
    archive = root/'target.tar'
    archive_target_tree(c['source_repo'], c['base_commit'], archive)
    workspace = root/'workspace'; workspace.mkdir()
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            if '.git' in Path(member.name).parts:
                raise ValueError('Source archive contains Git metadata')
        # Extract data before creating links, so no archive write can follow one.
        members = tar.getmembers()
        links = {m.name for m in members if m.issym()}
        host_paths = [str(Path(c[k]).resolve()) for k in ('source_repo', 'output',
                      'core_src', 'serena_src', 'serena_home_seed')]
        host_paths += [str(Path(m['source']).resolve()) for m in c['runtime_mounts']]
        for member in members:
            path = Path(member.name)
            if path.is_absolute() or '..' in path.parts or any(
                    str(parent) in links for parent in path.parents):
                raise ValueError('Unsafe archive path/link ancestor: ' + member.name)
            if member.issym():
                # Absolute targets resolve in the container namespace; never follow
                # them on the host. Explicit host-source references are forbidden.
                target = os.path.normpath(member.linkname)
                if target.startswith('/') and any(target == h or target.startswith(h + '/')
                                                  for h in host_paths):
                    raise ValueError('Symlink references a host-only path: ' + member.name)
        tar.extractall(workspace, members=[m for m in members if not m.issym()], filter='data')
        for member in members:
            if member.issym():
                link = workspace / member.name
                link.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(member.linkname, link)
    git(workspace, 'init', '-q')
    with (workspace/'.git/info/exclude').open('a') as exclude:
        exclude.write('\n# SWELSP instance-generated cache, retained as evidence\n.serena/\n')
    git(workspace, 'add', '-f', '.')
    # Preserve exact gitlink mode/OID in the synthetic index without exporting
    # submodule Git metadata or inventing submodule contents.
    entries = git(c['source_repo'], 'ls-tree', '-rz', '--full-tree', c['base_commit'],
                  capture_output=True).stdout.split(b'\0')
    indexed = {row.split(b'\t', 1)[1]: row.split(b'\t', 1)[0].split()[1]
               for row in git(workspace, 'ls-files', '-sz', capture_output=True).stdout.split(b'\0') if row}
    for entry in filter(None, entries):
        meta, name = entry.split(b'\t', 1)
        mode, kind, oid = meta.split()
        if kind == b'blob' and indexed.get(name) != oid:
            # Re-index exact exported bytes; .gitattributes must not normalize
            # CRLF or apply clean filters while constructing the target snapshot.
            data = os.fsencode(os.readlink(workspace / os.fsdecode(name))) if mode == b'120000' else (workspace / os.fsdecode(name)).read_bytes()
            actual = git(workspace, 'hash-object', '-w', '--no-filters', '--stdin',
                         input=data, capture_output=True).stdout.strip()
            if actual != oid:
                raise ValueError('Exported blob differs from target: ' + os.fsdecode(name))
            git(workspace, 'update-index', '--add', '--cacheinfo',
                mode.decode() + ',' + oid.decode() + ',' + os.fsdecode(name))
        if mode == b'160000' and kind == b'commit':
            git(workspace, 'update-index', '--add', '--cacheinfo',
                '160000,' + oid.decode() + ',' + os.fsdecode(name))
    git(workspace, '-c', 'commit.gpgsign=false', 'commit', '-qm', 'isolated target tree')
    if git(workspace,'rev-list','--all','--count',capture_output=True,text=True).stdout.strip() != '1':
        raise ValueError('Expected a single synthetic commit')
    provenance = {'target_commit': c['base_commit'],
                  'target_tree': git(c['source_repo'],'rev-parse',c['base_commit']+'^{tree}',capture_output=True,text=True).stdout.strip(),
                  'synthetic_head': git(workspace,'rev-parse','HEAD',capture_output=True,text=True).stdout.strip(),
                  'workspace_tree': git(workspace,'rev-parse','HEAD^{tree}',capture_output=True,text=True).stdout.strip(),
                  'archive_sha256': digest(archive), 'source_history_exported': False}
    if provenance['target_tree'] != provenance['workspace_tree']:
        raise ValueError('Exported tree differs from target (submodules/export-ignore need explicit handling)')
    (root/'source.json').write_text(json.dumps(provenance, indent=2)+'\n')
    runtime = root/'runtime'; runtime.mkdir()
    shutil.copytree(c['core_src'], runtime/'core', ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.copytree(c['serena_src'], runtime/'serena', ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    # The transport endpoint comes from this reviewed checkout even when an
    # explicitly pinned Java candidate supplies the semantic implementation.
    endpoint = Path(__file__).resolve().parents[2]/'src/serena_agent/container_endpoint.py'
    if not endpoint.is_file():
        endpoint = Path(c['core_src'])/'serena_agent/container_endpoint.py'
    shutil.copy2(endpoint, runtime/'core/serena_agent/container_endpoint.py')
    # npm's .bin entries are symlinks to package entrypoints. Dereferencing
    # them changes import.meta.url and makes TypeScript/Vue look for the wrong
    # node_modules/package.json path after the home seed is copied.
    shutil.copytree(c['serena_home_seed'], root/'home/serena', symlinks=True)
    for source_link in Path(c['serena_home_seed']).rglob('*'):
        if source_link.is_symlink():
            copied_link = root/'home/serena'/source_link.relative_to(c['serena_home_seed'])
            if not copied_link.is_symlink() or os.readlink(copied_link) != os.readlink(source_link):
                raise ValueError('Private-home symlink changed during copy: '+str(source_link))
    (root/'home/user').mkdir()
    for seed in c.get('writable_seeds', []):
        target = Path(seed['target'])
        if target.is_absolute() or '..' in target.parts or target.parts[0] in ('serena','user'):
            raise ValueError('Invalid private-home seed destination')
        shutil.copytree(seed['source'], root/'home'/target)

    runtime_pins = tree(runtime)
    seeds = tree(root/'home')
    mounts = []
    protected = ('/testbed','/opt/swelsp','/tmp','/proc','/dev','/run','/var/run','/etc')
    for mount in c['runtime_mounts']:
        source, target = Path(mount['source']).resolve(), mount['target']
        if not source.exists() or not target.startswith('/') or target == '/' or any(target == p or target.startswith(p+'/') for p in protected):
            raise ValueError('Invalid/protected dependency mount: '+str(mount))
        if source.is_relative_to(Path(c['source_repo']).resolve()) or source in Path(c['source_repo']).resolve().parents:
            raise ValueError('Target repository/history cannot be a runtime mount')
        mounts.append({**mount, 'pins':tree(source)})
    env = c.get('environment', {})
    forbidden = {'SERENA_SOCKET','SERENA_CWD','PYTHONPATH','SWELSP_HOST_PID_NS','HOME','SERENA_HOME'}
    if forbidden.intersection(env) or any(k.startswith('GIT_') or any(word in k for word in ('API_KEY','TOKEN','SECRET')) for k in env):
        raise ValueError('Protected or credential environment key')
    pins = {'runtime':runtime_pins, 'home_seed':seeds, 'mounts':mounts,
            'driver_sha256':digest(__file__), 'source':provenance,
            'config_sha256':digest(root/'config.json'),
            'git_metadata':tree(workspace/'.git'),
            'transport_sha256':digest(driver_source(c)/'swelsp_core/docker_transport.py')}
    (root/'pins.json').write_text(json.dumps(pins, indent=2)+'\n')
    (root/'pins.sha256').write_text(digest(root/'pins.json')+'\n')
    print(root)


def load(root):
    if digest(root/'pins.json') != (root/'pins.sha256').read_text().strip():
        raise ValueError('Pins drift')
    pins = json.loads((root/'pins.json').read_text())
    c = json.loads((root/'config.json').read_text())
    if digest(root/'config.json') != pins['config_sha256'] or digest(__file__) != pins['driver_sha256'] or digest(driver_source(c)/'swelsp_core/docker_transport.py') != pins['transport_sha256']:
        raise ValueError('Config/driver drift; prepare a new output')
    c = json.loads((root/'config.json').read_text())
    if Path(c['output']).resolve() != root:
        raise ValueError('Output identity mismatch')
    return c, pins


def argv(root, c):
    env = dict(c.get('environment', {}))
    env.update(HOME='/opt/swelsp-home/user', SERENA_HOME='/opt/swelsp-home/serena',
               SERENA_CWD='/testbed', PYTHONPATH='/opt/swelsp/core:/opt/swelsp/serena',
               PYTHONDONTWRITEBYTECODE='1', PYTHONNOUSERSITE='1',
               SWELSP_HOST_PID_NS=os.readlink('/proc/self/ns/pid'),
               SERENA_TOOL_TIMEOUT='1800', SWELSP_PUBLIC_TIMEOUT_S='1800',
               SWELSP_SERENA_CALL_TIMEOUT_S='1800',
               SWELSP_READ_DEF_CLASS_OUTLINE_TIMEOUT='1800', SWELSP_FBP_LSP_TIMEOUT='1800',
               SWELSP_FIND_REFS_SUFFIX_RETRY_TIMEOUT='1800', SERENA_JDTLS_CLAMP_READY_TIMEOUT='1800')
    # Keep image PATH/toolchains unless explicitly bound by the reviewed config.
    command = ['docker','run','--detach','--pull=never','--name',c['name'],
               '--network','none','--read-only','--tmpfs','/tmp:rw,exec',
               '--workdir','/testbed','--label','swelsp.validation='+c['name']]
    for source,target,readonly in [(root/'runtime','/opt/swelsp',True),
                                   (root/'workspace','/testbed',False),
                                   (root/'home','/opt/swelsp-home',False)]:
        command += ['--mount',f'type=bind,src={source},dst={target}'+(',readonly' if readonly else '')]
    for mount in c['runtime_mounts']:
        command += ['--mount',f"type=bind,src={mount['source']},dst={mount['target']},readonly"]
    for key,value in env.items():
        command += ['--env',key+'='+str(value)]
    command += ['--entrypoint','sleep',c['image'],'infinity']
    return command


def receipt(root, kind, value):
    path=root/f'{time.time_ns()}-{kind}.json'
    path.write_text(json.dumps(value,indent=2)+'\n')
    return path


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    sub.add_parser('prepare').add_argument('config',type=Path)
    for action in ('plan','start','status','stop','request'):
        p=sub.add_parser(action);p.add_argument('root',type=Path)
        if action=='request':p.add_argument('request',type=Path)
    args=parser.parse_args()
    if args.action=='prepare':prepare(args.config);return
    root=args.root.resolve();c,pins=load(root)
    if args.action=='plan':
        print(json.dumps({'argv':argv(root,c),'python':c['python'],'model_calls':0},indent=2));return
    sys.path.insert(0,str(driver_source(c)))
    from swelsp_core.docker_transport import DockerLSP
    identity=(root/'container.id').read_text().strip() if (root/'container.id').exists() else c['name']
    client=DockerLSP(identity,c['python'])
    if args.action=='start':
        if (root/'started').exists():raise ValueError('One-shot start already consumed')
        if tree(root/'runtime') != pins['runtime'] or tree(root/'home') != pins['home_seed']:
            raise ValueError('Runtime/home seed drift')
        for mount in pins['mounts']:
            if tree(Path(mount['source']).resolve()) != mount['pins']:
                raise ValueError('Dependency drift: '+mount['source'])
        if tree(root/'workspace/.git') != pins['git_metadata']:
            raise ValueError('Git metadata drift; possible history exposure')
        if git(root/'workspace','status','--porcelain',capture_output=True,text=True).stdout or git(root/'workspace','rev-parse','HEAD',capture_output=True,text=True).stdout.strip()!=pins['source']['synthetic_head']:
            raise ValueError('Target workspace drift')
        image=subprocess.check_output(['docker','image','inspect',c['image'],'--format','{{.Id}}'],text=True).strip()
        if image!=c['image_id']:raise ValueError('Image ID mismatch')
        (root/'started').open('x').close()
        command=argv(root,c);receipt(root,'command',command)
        result=subprocess.run(command,capture_output=True,text=True,timeout=120)
        receipt(root,'docker-run',{'returncode':result.returncode,'stdout':result.stdout,'stderr':result.stderr})
        result.check_returncode()
        (root/'container.id').write_text(result.stdout.strip()+'\n')
        try:
            client=DockerLSP(result.stdout.strip(),c['python'])
            value=client.start()
        except Exception as exc:
            receipt(root,'start-failed',{'error':str(exc),'cleanup_command':['python3',str(Path(__file__).resolve()),'stop',str(root)]})
            raise
    elif args.action=='stop':
        cid=(root/'container.id').read_text().strip()
        inspected=subprocess.run(['docker','inspect',cid],capture_output=True,text=True,timeout=15)
        receipt(root,'inspect',{'stdout':inspected.stdout,'stderr':inspected.stderr})
        try:value=client.stop()
        except Exception as exc:value={'endpoint_stop_error':str(exc)}
        try:
            value['workspace']=client.request({'operation':'workspace-status'})
        except Exception as exc:value['workspace_audit_error']=str(exc)
        destination=root/('container-evidence-'+str(time.time_ns()))
        logs=stream_logs(['docker','exec',cid,c['python'],'-c',LOG_EXPORT_SCRIPT], destination)
        value['log_export']=logs
        value['log_evidence_path']=str(destination)
        if not logs['complete']:
            receipt(root,'stop-log-export-failed',value)
            raise RuntimeError('Log export failed; container retained for recovery, NOT removed')
        removed=subprocess.run(['docker','rm','-f',cid],capture_output=True,text=True,timeout=40)
        value['remove_returncode']=removed.returncode
        value['remove_stderr']=removed.stderr
        absent=subprocess.run(['docker','inspect',cid],capture_output=True,text=True,timeout=15)
        value['post_remove_inspect_returncode']=absent.returncode
        value['post_remove_inspect_stderr']=absent.stderr
        value['container_absent']=absent.returncode != 0 and ('No such' in absent.stderr)
        receipt(root,'stop',value);print(json.dumps(value));removed.check_returncode();return
    else:
        try:
            request={'operation':'status'} if args.action=='status' else json.loads(args.request.read_text())
            receipt(root,'request-input',request)
            value=client.request(request)
        except Exception as exc:
            receipt(root,'request-failed',{'error':str(exc)})
            raise
    path=receipt(root,args.action,value);print(json.dumps({'receipt':str(path),'result':value}))


if __name__=='__main__':main()
