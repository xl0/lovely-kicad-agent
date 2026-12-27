"""One line for every `kc`, `kp`, `kr`, `kb` call in a log that stays on this machine, for `kc log`: what was run, how long it took and where the
time went. The command line is in it, cut short; of the design no more than the project's path. $KC_LOG=0: none.

A call writes a line when it begins and one when it ends, so that one which is killed (a shell's time limit: often the longest) is not lost. A
line is JSON: t (when it began, s since 1970), pid, tool, argv; the first has `begins`, the last wall (s) and exit; as far as known: agent,
project, kicad (s waiting for its answers), tools (s in the router and kicad-cli), blocks ({document: edit blocks}), undone (edit blocks taken
back), parts, tracks, in (the tool that ran this one: its time is in that one's).

The file is in the cache folder: what agents in a sandbox may write, and lasts.

Python's standard library only: the other skills load this file by its path."""
import atexit
import contextlib
import json
import os
import sys
import time

LIMIT = 4_000_000  # bytes; then the log becomes `calls.jsonl.1`, in place of the one before
line = {}  # of this process, empty: nothing is logged


def path():
    return os.path.join(os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache'), 'kicad-agent', 'calls.jsonl')


def unwritable():
    """Why no line gets into the log from here, or None."""
    there = path()
    while not os.path.exists(there):
        there = os.path.dirname(there)
    if not os.access(there, os.W_OK):
        return f'nothing is logged from here: {path()} cannot be written ({there} is read-only?). $XDG_CACHE_HOME puts it elsewhere'


def note(**known):
    line.update(known)


def add(key, amount, of=None):
    """Adds to a sum of this call, or with `of` to that one of a table of sums."""
    into, key = (line.setdefault(key, {}), of) if of else (line, key)
    into[key] = into.get(key, 0) + amount


@contextlib.contextmanager
def timed(key):
    begun = time.time()
    try:
        yield
    finally:
        add(key, time.time() - begun)


def logged(tool, main):
    """Runs `main()` and returns what it does; the line is written when the process ends, after what `main` left to do then."""
    if os.environ.get('KC_LOG') == '0':
        return main()
    cut = lambda a: a if len(a) <= 60 and '\n' not in a else a.split('\n')[0][:60] + '...'
    line.update(t=round(time.time(), 2), pid=os.getpid(), tool=tool, argv=[cut(a) for a in sys.argv[1:25]])
    # the name of the agent as `kc` has it (session.me), which puts in the one of `--as`
    session = os.environ.get('CLAUDE_CODE_SESSION_ID', '')
    if name := os.environ.get('KC_AGENT') or (f'session {session[:4]}' if session else ''):
        line['agent'] = name
    if 'KC_LOG_IN' in os.environ:
        line['in'] = os.environ['KC_LOG_IN']
    os.environ['KC_LOG_IN'] = tool
    put({**line, 'begins': 1})
    line['exit'] = 1
    atexit.register(write)  # the first to be registered runs last
    try:
        code = main()
        line['exit'] = code or 0
        return code
    except SystemExit as e:
        line['exit'] = e.code if isinstance(e.code, int) else int(e.code is not None)
        raise


def write():
    line['wall'] = time.time() - line['t']
    put(line)


def put(record):
    text = json.dumps({k: round(v, 2) if isinstance(v, float) else v for k, v in record.items()}, separators=(',', ':')) + '\n'
    log = path()
    with contextlib.suppress(OSError):  # a call does not fail for its log; `kc log` says if it can't be written
        os.makedirs(os.path.dirname(log), exist_ok=True)
        if os.path.exists(log) and os.path.getsize(log) > LIMIT:
            os.replace(log, log + '.1')
        f = os.open(log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)  # command lines are in it
        try:
            os.write(f, text.encode())  # one write, so that lines of calls that end together stay whole
        finally:
            os.close(f)


def running(pid):
    with contextlib.suppress(OSError), open(f'/proc/{pid}/cmdline', 'rb') as f:
        return b'kicad_' in f.read()
    return False


def read(since=0):
    """The calls that began at `since` or later, oldest first. One whose end is missing and whose process is gone has `cut`; one that is
    still at work is left out."""
    calls = {}
    for log in (path() + '.1', path()):
        with contextlib.suppress(FileNotFoundError), open(log) as f:
            for c in (json.loads(l) for l in f if l.endswith('}\n')):
                calls[c['pid'], c['t']] = c  # the end comes after the beginning and takes its place
    for key, c in list(calls.items()):
        if c.pop('begins', 0):
            if running(c['pid']):
                del calls[key]
            else:
                c['cut'] = True
    return sorted((c for c in calls.values() if c['t'] >= since), key=lambda c: c['t'])


def kind(call):
    """The row of `kc log --by command` that a call belongs to. `py` by what it did."""
    words = iter(call['argv'])
    for word in words:  # the options of the tool itself come before the command
        if word in ('-p', '--project', '--wait', '--as'):
            next(words, None)
        elif not word.startswith('-'):
            break
    else:
        return call['tool']
    name = f"{call['tool']} {word}"
    if call['tool'] != 'kc' or word != 'py':
        return name
    given = list(words)
    if '--minutes' in given:
        del given[given.index('--minutes'):given.index('--minutes') + 2]
    if given and given[0] != '-':
        return 'py: script file'
    if call.get('cut'):
        return 'py: cut off'  # what it did is not known
    blocks = call.get('blocks') or {}
    return 'py: board edit' if 'board' in blocks else 'py: schematic edit' if blocks else 'py: reads only'


def table(calls, by):
    """`kc log`, as lines. `by`: 'command' or 'agent'. A call that was cut off is counted, its time is not known."""
    own = [c for c in calls if 'in' not in c]
    trouble = unwritable()
    if not own:
        why = trouble or ('$KC_LOG=0 is set: none are written' if os.environ.get('KC_LOG') == '0' else
                          'none in that time' if os.path.exists(path()) else 'the file is not there yet')
        return [f'no calls to tell of: {why}' + ('' if trouble else f'. The log: {path()}')]
    rows = {}
    for c in own:
        rows.setdefault(kind(c) if by == 'command' else c.get('agent') or '(no name)', []).append(c)
    at = lambda walls, share: walls[min(len(walls) - 1, int(share * len(walls)))]
    width = max(map(len, [*rows, 'all together']))
    out = [f'{by:{width}}     n  cut off  failed  total s  median s  90 % s  of it KiCad  router, kicad-cli']
    total = lambda group: sum(c.get('wall', 0) for c in group)
    for name, group in [*sorted(rows.items(), key=lambda r: -total(r[1])), ('all together', own)]:
        ended = [c for c in group if not c.get('cut')]
        walls = sorted(c['wall'] for c in ended) or [0]
        median = (walls[(len(walls) - 1) // 2] + walls[len(walls) // 2]) / 2
        out.append(f"{name:{width}} {len(group):5d} {len(group) - len(ended):8d} {sum(c['exit'] != 0 for c in ended):7d} {total(ended):8.0f} {median:9.1f}"
                   f" {at(walls, .9):7.1f} {sum(c.get('kicad', 0) for c in ended):12.0f} {sum(c.get('tools', 0) for c in ended):18.0f}")
    blocks = sum(n for c in own for n in (c.get('blocks') or {}).values())
    out.append(f"{blocks} edit blocks, {sum(c.get('undone', 0) for c in own)} taken back with `undo`" +
               (f'; {len(calls) - len(own)} calls that another tool made are in that tool\'s time' if len(calls) > len(own) else ''))
    return out + [trouble] * bool(trouble)
