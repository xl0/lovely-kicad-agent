"""Does a running Claude Code reconnect to an /ide server that went away and came back?

    taskset -c 0-3 python3 agent-loop/ide_reconnect.py CASE... [--down 1,10,60] [--start flag|env|config|none] [--watch 40]
    CASE: same (port, token, lock) | token (same port, new token) | port (new port, new lock) | nolock (same port+token, no lock file)
          | two (a second matching IDE is up all along) | stale (lock kept, dead pid)  | pid (lock pid not alive, server up)

A fake IDE server (`server` below, separate process, killed by pid) and the real `claude` in a private config dir and HOME,
against a mock API (ide_client_test.MockApi). Never touches ~/.claude. Prints a line per run: what the server saw, when.
Only the prompt after the watch time costs an API turn, and that goes to the mock.
"""
import argparse, asyncio, json, os, re, shutil, signal, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def server(port, token, log, name):
    """Fake IDE: WebSocket 'mcp' with the auth header; logs connections and each message to `log` (json lines)."""
    import websockets

    def note(**kw):
        with open(log, 'a') as f:
            f.write(json.dumps({'t': time.time(), 'ide': name, **kw}) + '\n')

    async def auth(path, headers):
        ok = headers.get('X-Claude-Code-Ide-Authorization') == token
        note(ev='request', ok=ok)
        if not ok:
            return 401, [], b'no'

    async def handler(ws):
        note(ev='open')
        try:
            async for raw in ws:
                m = json.loads(raw)
                note(ev='msg', method=m.get('method'))
                if m.get('method') == 'ide_connected':
                    await ws.send(json.dumps({'jsonrpc': '2.0', 'method': 'selection_changed', 'params': {
                        'text': '', 'filePath': '/x', 'fileUrl': 'file:///x',
                        'selection': {'start': {'line': 0, 'character': 0}, 'end': {'line': 0, 'character': 0}, 'isEmpty': True}}}))
                elif 'id' in m and m.get('method') == 'initialize':
                    await ws.send(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {
                        'protocolVersion': m['params']['protocolVersion'], 'capabilities': {'tools': {}},
                        'serverInfo': {'name': 'fake', 'version': '1'}}}))
                elif 'id' in m and m.get('method') == 'tools/list':
                    await ws.send(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {'tools': []}}))
                elif 'id' in m:
                    await ws.send(json.dumps({'jsonrpc': '2.0', 'id': m['id'], 'result': {}}))
        finally:
            note(ev='close')

    async def main():
        async with websockets.serve(handler, '127.0.0.1', port, subprotocols=['mcp'], process_request=auth):
            await asyncio.Future()

    asyncio.run(main())


class Ide:
    def __init__(self, run, name, port, token, pid=None, lock=True):
        self.run, self.name, self.port, self.token = run, name, port, token
        self.lockpath = f'{run.config}/ide/{port}.lock'
        self.proc = subprocess.Popen([sys.executable, __file__, 'server', str(port), token, run.log, name])
        run.wait_port(port)
        if lock:
            self.write_lock(pid or self.proc.pid)

    def write_lock(self, pid):
        with open(self.lockpath, 'w') as f:
            json.dump({'workspaceFolders': [self.run.cwd], 'pid': pid, 'ideName': 'FakeIDE', 'transport': 'ws',
                       'runningInWindows': False, 'authToken': self.token}, f)

    def stop(self, keep_lock=False):
        self.proc.kill()
        self.proc.wait()
        if not keep_lock and os.path.exists(self.lockpath):
            os.remove(self.lockpath)


class Run:
    def __init__(self, start, mode):
        from ide_client_test import MockApi
        self.api = MockApi()
        self.base = tempfile.mkdtemp(prefix='ider')
        self.config, self.cwd, self.log = f'{self.base}/cfg', f'{self.base}/proj', f'{self.base}/server.log'
        os.makedirs(f'{self.config}/ide'), os.makedirs(self.cwd), os.makedirs(f'{self.base}/home')
        open(self.log, 'w').close()
        self.start, self.mode = start, mode
        self.t0 = time.time()
        self.screen = b''

    def events(self):
        return [json.loads(l) for l in open(self.log)]

    def wait_port(self, port):
        import socket
        for _ in range(100):
            try:
                socket.create_connection(('127.0.0.1', port), 1).close()
                return
            except OSError:
                time.sleep(.1)
        raise TimeoutError(port)

    def launch(self):
        import fcntl, pty, struct, termios, threading
        key = 'sk-ant-test-0000000000000000'
        cfg = {'hasCompletedOnboarding': True, 'theme': 'dark',
               'customApiKeyResponses': {'approved': [key[-20:]], 'rejected': []},
               'projects': {self.cwd: {'hasTrustDialogAccepted': True, 'hasCompletedProjectOnboarding': True}}}
        if self.start == 'config':
            cfg['autoConnectIde'] = True
        with open(f'{self.config}/.claude.json', 'w') as f:
            json.dump(cfg, f)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CLAUDE', 'ANTHROPIC'))}
        env.update(CLAUDE_CONFIG_DIR=self.config, HOME=f'{self.base}/home', ANTHROPIC_BASE_URL=self.api.url,
                   ANTHROPIC_API_KEY=key, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_AUTOUPDATER='1',
                   TERM='xterm-256color')
        if self.start == 'env':
            env['CLAUDE_CODE_AUTO_CONNECT_IDE'] = 'true'
        args = ['claude', '--debug-file', f'{self.base}/debug.log', '--permission-mode', 'default']
        if self.start == 'flag':
            args.append('--ide')
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 140, 0, 0))
        self.claude = subprocess.Popen(args, cwd=self.cwd, env=env, stdin=slave, stdout=slave, stderr=slave,
                                       start_new_session=True)
        os.close(slave)

        def read():
            try:
                while d := os.read(self.master, 65536):
                    self.screen += d
            except OSError:
                pass
        threading.Thread(target=read, daemon=True).start()

    def type(self, text):
        os.write(self.master, text.encode())

    def text(self, n=600):
        s = re.sub(rb'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07', b' ', self.screen).decode('utf8', 'replace')
        return re.sub(r'\s+', ' ', s)[-n:]

    def count(self, ev, ide=None):
        return sum(1 for e in self.events() if e['ev'] == ev and (ide is None or e['ide'] == ide))

    def wait_for(self, what, cond, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if cond():
                return time.time()
            time.sleep(.2)
        return None

    def end(self):
        self.claude.terminate()
        try:
            self.claude.wait(10)
        except subprocess.TimeoutExpired:
            self.claude.kill()


def scenario(case, down, start, watch):
    r = Run(start, case)
    port = 38000 + os.getpid() % 1000 * 2 + (1 if case == 'port' else 0)
    port2 = port + 1000
    tokens = ['a' * 32, 'b' * 32]
    ide = Ide(r, 'A', port, tokens[0], pid=os.getpid())
    other = None
    r.launch()
    if start == 'none':
        time.sleep(4)
        r.type('/ide'), time.sleep(.7), r.type('\r'), time.sleep(1.5), r.type('\x1b[A'), time.sleep(1.5), r.type('\r'), time.sleep(.5), r.type('\r')
    t = r.wait_for('connect', lambda: r.count('msg') > 0 and any(e.get('method') == 'ide_connected' for e in r.events()), 40)
    if case == 'two':
        other = Ide(r, 'B', port + 2000, 'c' * 32, pid=os.getpid())
    if not t:
        ide.stop(), r.end(), other and other.stop()
        return f'{case} {down}s {start}: never connected at start; screen: {r.text()}'
    time.sleep(2)
    n_open = r.count('open')
    ide.stop(keep_lock=case in ('stale', 'nolock_'))
    if case == 'nolock':
        pass
    t_down = time.time()
    seen_from = len(r.screen)
    time.sleep(down)
    mark = len(r.events())
    if case == 'same':
        new = Ide(r, 'A2', port, tokens[0], pid=os.getpid())
    elif case == 'token':
        new = Ide(r, 'A2', port, tokens[1], pid=os.getpid())
    elif case == 'port':
        new = Ide(r, 'A2', port2, tokens[1], pid=os.getpid())
    elif case == 'nolock':
        new = Ide(r, 'A2', port, tokens[0], lock=False)
    elif case == 'pid':
        new = Ide(r, 'A2', port, tokens[0], pid=2 ** 22 - 3)
    elif case == 'two':
        new = Ide(r, 'A2', port, tokens[0], pid=os.getpid())
    else:
        raise SystemExit(f'case {case}')
    t_up = time.time()
    t = r.wait_for('reconnect', lambda: any(e['ev'] == 'open' and e['ide'] in ('A2',) for e in r.events()[mark:]), watch)
    out = [f'{case:6} down {down:2}s start={start:6}']
    if t:
        evs = [e for e in r.events()[mark:] if e['ev'] == 'open' and e['ide'] in ('A2',)]
        time.sleep(3)
        got = [e.get('method') for e in r.events()[mark:] if e['ev'] == 'msg']
        out.append(f'RECONNECT after {t - t_up:.1f}s up ({t - t_down:.1f}s from loss), msgs {got[:4]}')
    else:
        out.append(f'no reconnect in {watch}s')
        r.type('hello there'), time.sleep(.7), r.type('\r')
        t2 = r.wait_for('after prompt', lambda: any(e['ev'] == 'open' and e['ide'] == 'A2' for e in r.events()[mark:]), 15)
        out.append('after a prompt: ' + (f'connected ({t2 - t_up:.1f}s)' if t2 else 'still not'))
    if other:
        other.stop()
    new.stop(), r.end()
    dbg = [l.strip()[:160] for l in open(f'{r.base}/debug.log') if re.search(r'ide|IDE', l)]
    shown = re.sub(rb'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07', b' ', r.screen[seen_from:]).decode('utf8', 'replace')
    out.append('| shown after loss: ' + ' // '.join(sorted(set(re.sub(r'\s+', ' ', m) for m in re.findall(r'.{0,30}(?:IDE|ide |onnect|FakeIDE).{0,40}', shown)))[:6]))
    print(' '.join(out), flush=True)
    with open(f'{r.base}/ide-debug.txt', 'w') as f:
        f.write('\n'.join(dbg))
    print(f'   logs: {r.base} (ide-debug.txt)', flush=True)
    return None


def lockcheck(variant):
    """What the client checks of a lock file at the start (`--ide`): one variant of it, does it connect?"""
    r = Run('flag', variant)
    port = 39000 + os.getpid() % 1000
    ide = Ide(r, 'A', port, 'a' * 32, lock=False)
    lock = {'workspaceFolders': [r.cwd], 'pid': os.getpid(), 'ideName': 'FakeIDE', 'transport': 'ws',
            'runningInWindows': False, 'authToken': 'a' * 32}
    if variant == 'deadpid':
        lock['pid'] = 2 ** 22 - 3
    elif variant == 'nopid':
        del lock['pid']
    elif variant == 'otherfolder':
        lock['workspaceFolders'] = ['/nonexistent/other']
    elif variant == 'parentfolder':
        lock['workspaceFolders'] = [os.path.dirname(r.cwd)]
    elif variant == 'childfolder':
        os.makedirs(f'{r.cwd}/sub'), lock.update(workspaceFolders=[f'{r.cwd}/sub'])
    elif variant == 'nofolders':
        lock['workspaceFolders'] = []
    elif variant == 'badtoken':
        lock['authToken'] = 'z' * 32
    elif variant == 'second':
        Ide(r, 'B', port + 2000, 'c' * 32, pid=os.getpid())
    elif variant == 'notoken':
        del lock['authToken']
    with open(ide.lockpath, 'w') as f:
        json.dump(lock, f)
    r.launch()
    t = r.wait_for('c', lambda: any(e.get('method') == 'ide_connected' for e in r.events()), 15)
    print(f'lock {variant:12} -> ' + ('connects' if t else 'no connection') + f'  requests: {[e["ok"] for e in r.events() if e["ev"] == "request"]}', flush=True)
    ide.stop(), r.end()


if __name__ == '__main__':
    if sys.argv[1] == 'lock':
        for v in sys.argv[2:]:
            lockcheck(v)
        sys.exit()
    if sys.argv[1] == 'server':
        server(int(sys.argv[2]), *sys.argv[3:6])
        sys.exit()
    p = argparse.ArgumentParser()
    p.add_argument('cases', nargs='+')
    p.add_argument('--down', default='1')
    p.add_argument('--start', default='flag')
    p.add_argument('--watch', type=float, default=40)
    a = p.parse_args()
    for c in a.cases:
        for d in a.down.split(','):
            print(scenario(c, int(d), a.start, a.watch) or '', end='')
