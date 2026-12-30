"""Finding Blender, and running the scene in it."""
import json
import os
import shutil
import subprocess

VARIABLE = 'KICAD_RENDER_BLENDER'
HOW = f'''Blender is not here: neither ${VARIABLE} nor `blender` in the PATH. It is free, needs no installation, and this skill does not fetch it
by itself. Ask the person; then get it from https://www.blender.org/download/ (Linux: unpack the .tar.xz anywhere, 400 MB; macOS: the app; or the
system's package manager) and put the path of its program into ${VARIABLE} (macOS: /Applications/Blender.app/Contents/MacOS/Blender)'''


class NoBlender(Exception):
    pass


def find(environment=os.environ):
    """The path of its program. A variable that leads nowhere is an error, not a reason to take another one"""
    named = environment.get(VARIABLE)
    if named:
        path = os.path.expanduser(named)
        if os.path.isdir(path):
            path = os.path.join(path, 'blender')
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            raise NoBlender(f'${VARIABLE} is {named}: there is no program')
        return path
    found = shutil.which('blender', path=environment.get('PATH', ''))
    if not found:
        raise NoBlender(HOW)
    return found


def run(program, job):
    """Runs scene.py with this job and returns its report"""
    path = os.path.join(job['tmp'], 'job.json')
    with open(path, 'w') as f:
        json.dump(job, f)
    scene = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'scene.py')
    log = os.path.join(job['tmp'], 'blender.log')
    with open(log, 'w') as f:
        code = subprocess.run([program, '-b', '--factory-startup', '--python-exit-code', '3', '-noaudio', '-P', scene, '--', path],
                              stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL).returncode
    if code or not os.path.exists(job['report']):
        with open(log, errors='replace') as f:
            lines = [line for line in f.read().splitlines() if line.strip()]
        said = [line[4:].strip() for line in lines if line.startswith('kv: ')]
        raise RuntimeError(said[-1] if said else f'Blender ended with {code}:\n' + '\n'.join(lines[-15:]))
    with open(job['report']) as f:
        return json.load(f)
