"""Runs in the build container for check.sh: g++ -fsyntax-only on files of /work/src, with the commands of /work/build."""
import concurrent.futures
import glob
import json
import os
import shlex
import subprocess
import sys

SRC, BUILD, PROTO = '/work/src', '/work/build', '/tmp/proto'
commands = {c['file']: c for c in json.load(open(f'{BUILD}/compile_commands.json'))}

# The messages as this tree has them, before those of the last build
os.makedirs(f'{PROTO}/api')
subprocess.run(['protoc', f'--cpp_out={PROTO}/api', f'--proto_path={SRC}/api/proto',
                *glob.glob(f'{SRC}/api/proto/**/*.proto', recursive=True)], check=True)


def command_for(path):
    """A file that no build has seen is compiled as its nearest neighbour is."""
    if path in commands:
        return commands[path]
    return max(commands.values(), key=lambda c: (len(os.path.commonpath([path, c['file']])), '/CMakeFiles/' in c['command']))


def check(name):
    path = f'{SRC}/{name}'
    entry = command_for(path)
    args, skip = [], False
    for a in shlex.split(entry['command']):
        if skip or a in ('-o', '-MF', '-MT', '-MQ'):
            skip = not skip
        elif a not in ('-c', '-MD', '-MMD', '-gsplit-dwarf', entry['file']) and not a.endswith('ccache'):
            args.append(a)
    compiler, *options = args
    r = subprocess.run([compiler, f'-I{PROTO}', f'-I{PROTO}/api', *options, '-fsyntax-only', path], cwd=entry['directory'],
                       capture_output=True, text=True)
    return name, r


failed = False
with concurrent.futures.ThreadPoolExecutor(8) as pool:
    for name, r in pool.map(check, sys.argv[1:]):
        failed |= r.returncode != 0
        print('FAIL' if r.returncode else 'ok  ', name)
        if r.stderr:
            print(r.stderr[:6000])
sys.exit(failed)
