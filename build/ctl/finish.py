#!/usr/bin/env python3
"""Post-install step: bundle libraries and relocate. Idempotent; keeps mtimes of unchanged files.

  finish.py bundle DIR            copy shared libs the ELFs in DIR need into DIR/lib, except those
                                  of the base packages (/opt/base-pkgs.txt); set their RUNPATH.
  finish.py relocate DIR NEW [OLD]  rewrite the padded install prefix OLD (and the one in DIR/.prefix)
                                  in all files of DIR to NEW (same length; padded with '/').
"""
import os, subprocess, sys, shutil

def elfs(d):
    for root, _, files in os.walk(d):
        for f in files:
            p = os.path.join(root, f)
            if os.path.islink(p) or not os.path.isfile(p): continue
            with open(p, 'rb') as fh:
                if fh.read(4) == b'\x7fELF': yield p

def run(*a): return subprocess.run(a, check=True, capture_output=True, text=True).stdout

DLOPENED = ['libngspice.so.0']
UNRESOLVED = []

def deps(p):
    out = subprocess.run(['ldd', p], capture_output=True, text=True, env=dict(os.environ, LD_LIBRARY_PATH='/opt/wx/lib')).stdout
    for l in out.splitlines():
        if 'not found' in l: UNRESOLVED.append((p, l.strip()))
        if '=> /' in l: yield l.split('=>')[1].split()[0]

def set_runpath(p, rp):
    if run('patchelf', '--print-rpath', p).strip() != rp:
        st = os.stat(p); run('patchelf', '--force-rpath', '--set-rpath', rp, p); os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))

def bundle(out):
    out = os.path.realpath(out); lib = out + '/lib'; os.makedirs(lib, exist_ok=True)
    pk = open('/opt/base-pkgs.txt').read().split()
    base = set()
    for l in subprocess.run(['dpkg', '-L', *pk], capture_output=True, text=True).stdout.splitlines():
        if '.so' in l: base.add(os.path.realpath(l))
    # ELFs elsewhere than bin/ or lib/ (plugins) need the way back to lib/
    for p in elfs(out):
        d = os.path.dirname(p)
        if d not in (out + '/bin', lib): set_runpath(p, '$ORIGIN/' + os.path.relpath(lib, d))
    rec = out + '/.bundled'
    prev = set(open(rec).read().split()) if os.path.exists(rec) else set()
    todo, seen, n = list(elfs(out)), set(), 0
    kept = set()   # bundled by an earlier run and still needed

    def take(d):
        nonlocal n
        r = os.path.realpath(d)
        if r.startswith(lib + '/') and os.path.basename(r) in prev: kept.add(os.path.basename(r))
        if r in base or r.startswith(out + '/') or d in seen: return
        seen.add(d)
        dst = lib + '/' + os.path.basename(d)
        if not os.path.exists(dst) or os.stat(dst).st_mtime_ns != os.stat(r).st_mtime_ns:
            shutil.copy2(r, dst); n += 1
        os.chmod(dst, 0o755)
        set_runpath(dst, '$ORIGIN')
        todo.append(dst)

    for name in DLOPENED:   # loaded by name at run time, so ldd does not list them
        take(next(l.split('=>')[1].strip() for l in run('ldconfig', '-p').splitlines() if l.strip().startswith(name + ' ')))
    while todo:
        for d in deps(todo.pop()): take(d)
    # drop libs bundled earlier that are no longer needed
    names = {os.path.basename(d) for d in seen} | kept
    gone = prev - names
    for g in gone:
        if os.path.exists(lib + '/' + g): os.remove(lib + '/' + g)
    open(rec, 'w').write('\n'.join(sorted(names)))
    print(f'bundled {len(names)} libs ({n} copied, {len(gone)} dropped)')
    # final check: nothing may be unresolved with the final layout
    UNRESOLVED.clear()
    for p in elfs(out): list(deps(p))
    if UNRESOLVED:
        for p, l in sorted(set(UNRESOLVED))[:20]: print('UNRESOLVED', os.path.relpath(p, out), l, file=sys.stderr)
        sys.exit(1)

def relocate(out, new, old=None):
    out = os.path.realpath(out)
    pf = out + '/.prefix'
    olds = {old} if old else set()
    if os.path.exists(pf): olds.add(open(pf).read())
    old = max(olds, key=len)
    new = new.rstrip('/')
    assert len(new) < len(old), f'path too long ({len(new)} >= {len(old)})'
    new = new + '/' * (len(old) - len(new))
    n, cnt = new.encode(), 0
    for p in elfs(out):
        b = c = open(p, 'rb').read()
        for o in olds:
            if o != new: c = c.replace(o.encode(), n)
        if c != b:
            # A new file in its place: written into, one that a running KiCad has loaded would end it
            st = os.stat(p); open(p + '.new~', 'wb').write(c); os.chmod(p + '.new~', st.st_mode); os.utime(p + '.new~', ns=(st.st_atime_ns, st.st_mtime_ns))
            os.replace(p + '.new~', p); cnt += 1
    open(pf, 'w').write(new)
    print(f'relocated: {cnt} files patched')

if __name__ == '__main__':
    {'bundle': bundle, 'relocate': relocate}[sys.argv[1]](*sys.argv[2:])
