"""KiCad's /ide server against the real Claude Code client: what reaches the model?

    ide_client_test.py dist/ide path/to/some.kicad_pro [--only manager|standalone|diagnostics|switched_off]

Starts KiCad under Xvfb with private settings, drives it by its API, mouse and keyboard, and looks at
what the client sends to the model. Never touches ~/.claude or the user's display.
Needs python packages pynng and protobuf, and Xvfb, openbox, protoc, ImageMagick and `claude`.

`MockApi` stands in for the Anthropic API and records the requests, `Claude` runs the real client
in a pseudo-terminal with a private configuration directory, `RawClient` is a bare WebSocket client,
`Display` is the virtual screen, `KiCad` one running program, `Test` the scenarios.
"""
import argparse, base64, ctypes, fcntl, glob, http.server, importlib, json, logging, os, pty, re, shutil, signal, socket, stat
import struct, subprocess, sys, tempfile, termios, threading, time, traceback


class MockApi:
    """Answers with 'ok', or with the tool calls (name, input) in `calls`, one for each request.
    `requests` holds the requests that carry tools: the main conversation's."""

    def __init__(self):
        self.requests = []
        self.calls = []
        api = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *args):
                pass

            def reply(self, code, body=b'', content_type='application/json'):
                self.send_response(code)
                self.send_header('content-type', content_type)
                self.send_header('content-length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.reply(404)

            do_HEAD = do_GET

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers.get('content-length', 0))) or b'{}')
                call = None
                if self.path.split('?')[0].endswith('/messages') and len(req.get('tools', [])) > 5:
                    api.requests.append(req)
                    call = api.calls.pop(0) if api.calls else None
                msg = {'id': f'msg_{len(api.requests)}', 'type': 'message', 'role': 'assistant', 'model': req.get('model', 'x'),
                       'content': [], 'stop_reason': None, 'stop_sequence': None,
                       'usage': {'input_tokens': 1, 'output_tokens': 1}}
                if not req.get('stream'):
                    msg.update(content=[{'type': 'text', 'text': 'ok'}], stop_reason='end_turn')
                    return self.reply(200, json.dumps(msg).encode())
                block, delta, reason = {'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': 'ok'}, 'end_turn'
                if call:
                    block = {'type': 'tool_use', 'id': f'toolu_{len(api.requests)}', 'name': call[0], 'input': {}}
                    delta = {'type': 'input_json_delta', 'partial_json': json.dumps(call[1])}
                    reason = 'tool_use'
                events = [('message_start', {'message': msg}),
                          ('content_block_start', {'index': 0, 'content_block': block}),
                          ('content_block_delta', {'index': 0, 'delta': delta}),
                          ('content_block_stop', {'index': 0}),
                          ('message_delta', {'delta': {'stop_reason': reason, 'stop_sequence': None},
                                             'usage': {'output_tokens': 1}}),
                          ('message_stop', {})]
                self.reply(200, ''.join(f'event: {t}\ndata: {json.dumps({"type": t, **d})}\n\n'
                                        for t, d in events).encode(), 'text/event-stream')

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'


def wait_for(what, condition, timeout=20.0):
    end = time.time() + timeout
    while not (r := condition()):
        if time.time() > end:
            raise TimeoutError(what)
        time.sleep(.05)
    return r


def message_texts(message):
    content = message['content']
    return [content] if isinstance(content, str) else [c.get('text') or json.dumps(c) for c in content]


class Claude:
    """The real client, connected to the IDE server that announces itself in `config`/ide for `cwd`."""

    def __init__(self, api, config, cwd):
        self.api = api
        self.screen = b''
        key = 'sk-ant-test-0000000000000000'
        os.makedirs(f'{config}/ide', exist_ok=True)
        with open(f'{config}/.claude.json', 'w') as f:
            json.dump({'hasCompletedOnboarding': True, 'theme': 'dark',
                       'customApiKeyResponses': {'approved': [key[-20:]], 'rejected': []},
                       'projects': {cwd: {'hasTrustDialogAccepted': True, 'hasCompletedProjectOnboarding': True}}}, f)
        env = {k: v for k, v in os.environ.items() if not k.startswith(('CLAUDE', 'ANTHROPIC'))}
        env.update(CLAUDE_CONFIG_DIR=config, ANTHROPIC_BASE_URL=api.url, ANTHROPIC_API_KEY=key,
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1', DISABLE_AUTOUPDATER='1', TERM='xterm-256color')
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 40, 140, 0, 0))
        self.process = subprocess.Popen(['claude', '--ide', '--permission-mode', 'default'], cwd=cwd, env=env, stdin=slave, stdout=slave,
                                        stderr=slave, start_new_session=True)
        os.close(slave)
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while data := os.read(self.master, 65536):
                self.screen += data
        except OSError:
            pass

    def type(self, text):
        os.write(self.master, text.encode())

    def ask(self, text):
        """Send a prompt; return the texts of the user message it became, attachments included."""
        n = len(self.api.requests)
        self.type(text)
        time.sleep(.7)
        self.type('\r')
        wait_for(f'request for {text!r}', lambda: any(
            text in t for r in self.api.requests[n:] for m in r['messages'] for t in message_texts(m)))
        time.sleep(1)
        messages = self.api.requests[-1]['messages']
        last_reply = max((i for i, m in enumerate(messages) if m['role'] == 'assistant'), default=-1)
        return '\n'.join(t for m in messages[last_reply + 1:] for t in message_texts(m))

    def close(self):
        self.process.terminate()
        self.process.wait(10)


class RawClient:
    """Enough of a WebSocket client to send one request and to see a refusal."""

    def __init__(self, port, token=None, protocol='mcp', host=None, address='127.0.0.1'):
        self.socket = socket.create_connection((address, port), 5)
        self.socket.settimeout(5)
        lines = [f'GET / HTTP/1.1', f'Host: {host or f"127.0.0.1:{port}"}', 'Upgrade: websocket',
                 'Connection: Upgrade', f'Sec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}',
                 'Sec-WebSocket-Version: 13', f'Sec-WebSocket-Protocol: {protocol}']
        if token is not None:
            lines.append(f'X-Claude-Code-Ide-Authorization: {token}')
        self.socket.sendall(('\r\n'.join(lines) + '\r\n\r\n').encode())
        self.file = self.socket.makefile('rb')
        self.status = int(self.file.readline().split()[1])
        while self.file.readline().strip():
            pass

    def send(self, *messages):
        out = b''
        for m in messages:
            b = json.dumps(m).encode()
            n = len(b)
            mask = os.urandom(4)
            size = (bytes([0x80 | n]) if n < 126 else b'\xfe' + struct.pack('>H', n) if n < 65536
                    else b'\xff' + struct.pack('>Q', n))
            out += b'\x81' + size + mask + bytes(x ^ mask[i % 4] for i, x in enumerate(b))
        self.socket.sendall(out)

    def receive(self):
        """The next message, or None when the server has closed the connection."""
        try:
            head = self.file.read(2)
        except ConnectionResetError:
            return None
        if len(head) < 2 or head[0] & 15 == 8:
            return None
        assert head[0] == 0x81, f'not a complete text frame: {head!r}'
        n = head[1]
        if n == 126:
            n = struct.unpack('>H', self.file.read(2))[0]
        elif n == 127:
            n = struct.unpack('>Q', self.file.read(8))[0]
        return json.loads(self.file.read(n))

    def request(self, method, params=None, id=1):
        self.send({'jsonrpc': '2.0', 'id': id, 'method': method, 'params': params or {}})
        while (m := self.receive()) is not None:
            if m.get('id') == id:
                return m


class Display:
    """A virtual screen with a window manager, and a hand on its mouse and keyboard."""

    KEYSYMS = {'ctrl': 0xffe3, 'shift': 0xffe1, 'alt': 0xffe9, 'escape': 0xff1b, 'return': 0xff0d}

    def __init__(self, log):
        r, w = os.pipe()
        self.server = subprocess.Popen(['Xvfb', '-displayfd', str(w), '-screen', '0', '1600x1000x24', '+extension', 'GLX'],
                                       pass_fds=[w], stderr=subprocess.DEVNULL)
        os.close(w)
        with os.fdopen(r) as f:
            self.name = ':' + f.readline().strip()
        self.wm = subprocess.Popen(['openbox', '--sm-disable'], env=dict(os.environ, DISPLAY=self.name),
                                   stdout=log, stderr=log)
        x, xt = self.x, self.xt = ctypes.CDLL('libX11.so.6'), ctypes.CDLL('libXtst.so.6')
        x.XOpenDisplay.restype = ctypes.c_void_p
        for f in (x.XDefaultRootWindow, x.XInternAtom):
            f.restype = ctypes.c_ulong
        self.d = ctypes.c_void_p(x.XOpenDisplay(self.name.encode()))
        self.root = ctypes.c_ulong(x.XDefaultRootWindow(self.d))
        # Windows come and go under our hands
        self.on_error = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)(lambda *a: 0)
        x.XSetErrorHandler(self.on_error)
        time.sleep(1)

    def close(self):
        self.wm.terminate()
        self.server.terminate()

    def atom(self, name):
        return ctypes.c_ulong(self.x.XInternAtom(self.d, name.encode(), 0))

    def property(self, window, name):
        kind, fmt = ctypes.c_ulong(), ctypes.c_int()
        n, left, data = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.POINTER(ctypes.c_ubyte)()
        self.x.XGetWindowProperty(self.d, ctypes.c_ulong(window), self.atom(name), ctypes.c_long(0), ctypes.c_long(1024),
                                  0, ctypes.c_ulong(0), ctypes.byref(kind), ctypes.byref(fmt), ctypes.byref(n),
                                  ctypes.byref(left), ctypes.byref(data))
        if not data:
            return b'' if fmt.value != 32 else []
        out = (list(ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))[:n.value]) if fmt.value == 32
               else bytes(data[:n.value]))
        self.x.XFree(data)
        return out

    def windows(self):
        """{title: id} of the top-level windows, the most recently opened last."""
        return {self.property(w, '_NET_WM_NAME').decode(): w for w in self.property(self.root.value, '_NET_CLIENT_LIST') or []}

    def window(self, part, timeout=60):
        return wait_for(f'window {part!r} among {list(self.windows())}',
                        lambda: next((w for t, w in self.windows().items() if part in t), None), timeout)

    def _message(self, window, kind, *data):
        event = (ctypes.c_long * 24)()
        event[0], event[4], event[5], event[6] = 33, window, self.atom(kind).value, 32
        event[7:7 + len(data)] = data
        self.x.XSendEvent(self.d, self.root, 0, ctypes.c_long(0x180000), event)
        self.x.XSync(self.d, 0)

    def activate(self, window):
        self._message(window, '_NET_ACTIVE_WINDOW', 2, 0, 0)
        wait_for('window to become active', lambda: self.property(self.root.value, '_NET_ACTIVE_WINDOW') == [window])
        time.sleep(.3)

    def close_window(self, window):
        self._message(window, '_NET_CLOSE_WINDOW', 0, 2)

    def key(self, combination):
        """'ctrl+e', '`': pressed in the active window."""
        codes = [self.x.XKeysymToKeycode(self.d, ctypes.c_ulong(self.KEYSYMS.get(k) or ord(k)))
                 for k in combination.split('+')]
        for c in codes:
            self.xt.XTestFakeKeyEvent(self.d, c, 1, 0)
        for c in reversed(codes):
            self.xt.XTestFakeKeyEvent(self.d, c, 0, 0)
        self.x.XSync(self.d, 0)

    def move(self, x, y):
        self.xt.XTestFakeMotionEvent(self.d, -1, int(x), int(y), 0)
        self.x.XSync(self.d, 0)

    def button(self, down, n=1):
        self.xt.XTestFakeButtonEvent(self.d, n, int(down), 0)
        self.x.XSync(self.d, 0)

    def drag(self, x0, y0, x1, y1, steps=30, seconds=1.0):
        self.move(x0, y0)
        time.sleep(.2)
        self.button(True)
        for i in range(1, steps + 1):
            self.move(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
            time.sleep(seconds / steps)
        self.button(False)

    def screenshot(self, path):
        subprocess.run(['import', '-window', 'root', path], env=dict(os.environ, DISPLAY=self.name))


class Protocol:
    """KiCad's API messages by their short name, from the .proto files of the source that is tested."""

    def __init__(self, proto_dir, out):
        files = [os.path.relpath(f, proto_dir) for f in glob.glob(f'{proto_dir}/**/*.proto', recursive=True)]
        os.makedirs(out)
        subprocess.run(['protoc', f'-I{proto_dir}', f'--python_out={out}', *files], check=True)
        sys.path.insert(0, out)
        self.messages, self.enums = {}, {}
        for f in files:
            module = importlib.import_module(f[:-6].replace('/', '.') + '_pb2')
            for name, value in vars(module).items():
                if isinstance(value, type):
                    self.messages.setdefault(name, value)
                elif isinstance(value, int):
                    self.enums[name] = value

    def __getattr__(self, name):
        return self.enums[name] if name in self.enums else self.messages[name]


class KiCadError(Exception):
    pass


class KiCad:
    """One program of KiCad (kicad, pcbnew, eeschema) on `display` with its own settings, socket and lockfile."""

    def __init__(self, prefix, display, protocol, home, program, *args, env={}, settings={}):
        self.p, self.display = protocol, display
        os.makedirs(f'{home}/tmp', exist_ok=True)
        self.socket = f'{home}/tmp/kicad/api.sock'
        assert len(self.socket) < 100, 'socket path too long, use a shorter TMPDIR'
        self.log = open(f'{home}/{program}.log', 'a')
        self.process = subprocess.Popen(
            [f'{prefix}/bin/{program}', *args], stdout=self.log, stderr=self.log, start_new_session=True,
            env={**{k: v for k, v in os.environ.items() if k != 'WAYLAND_DISPLAY'}, 'DISPLAY': display.name, 'TMPDIR': f'{home}/tmp', 'KICAD_CONFIG_HOME': f'{home}/config',
                 'XDG_DATA_HOME': f'{home}/data', 'XDG_CACHE_HOME': f'{home}/cache', 'LIBGL_ALWAYS_SOFTWARE': '1',
                 'GDK_BACKEND': 'x11', **env})

    def alive(self):
        return self.process.poll() is None

    def call(self, name, reply=None, **fields):
        """Send a request; return the reply unpacked as message `reply`."""
        import pynng
        logging.getLogger('pynng').setLevel(logging.CRITICAL)  # KiCad may not listen yet
        req = self.p.ApiRequest()
        req.header.client_name = 'ide_client_test'
        req.message.Pack(self.p.messages[name](**fields), type_url_prefix='type.googleapis.com/')
        for _ in range(100):
            with pynng.Req0(dial=f'ipc://{self.socket}', recv_timeout=30000) as s:
                s.send(req.SerializeToString())
                rep = self.p.ApiResponse.FromString(s.recv())
            if rep.status.status not in (self.p.AS_NOT_READY, self.p.AS_BUSY):
                break
            time.sleep(.1)
        if rep.status.status != self.p.AS_OK:
            raise KiCadError(f'{name}: {rep.status.error_message}')
        if reply:
            out = self.p.messages[reply]()
            rep.message.Unpack(out)
            return out

    def document(self, kind):
        docs = self.call('GetOpenDocuments', 'GetOpenDocumentsResponse', type=kind).documents
        return docs[0] if docs else None

    def wait_document(self, kind, timeout=60):
        def get():
            try:
                return self.document(kind)
            except Exception:
                return None
        return wait_for(f'document of type {kind}', get, timeout)

    def terminate(self):
        if self.alive():
            os.killpg(self.process.pid, signal.SIGKILL)
        self.process.wait()


IDE_SELECTION = 'The user selected the lines'


class Test:
    """All scenarios. Each `check` prints PASS or FAIL and the run goes on; `texts` collects samples of what is sent."""

    def __init__(self, prefix, project, source, keep, canvas='software'):
        self.prefix, self.keep = prefix, keep
        self.failed = []
        self.texts = {}
        self.times = []
        self.dir = tempfile.mkdtemp(prefix='ide')
        self.home, self.config = f'{self.dir}/home', f'{self.dir}/claude'
        self.repo = f'{self.dir}/repo'
        name = os.path.splitext(os.path.basename(project))[0]
        self.project_dir = f'{self.repo}/hw/{name}'
        # The project is somebody's work: only ever touch a copy
        shutil.copytree(os.path.dirname(os.path.abspath(project)), self.project_dir,
                        ignore=shutil.ignore_patterns('*-backups', '*.lck', '.git'))
        subprocess.run(['git', 'init', '-q', self.repo], check=True)
        self.pro, self.sch, self.pcb = (f'{self.project_dir}/{name}.kicad_{x}' for x in ('pro', 'sch', 'pcb'))
        self.name = name
        version = subprocess.run([f'{prefix}/bin/kicad-cli', 'version'], capture_output=True, text=True,
                                 check=True).stdout.strip()
        settings = f'{self.home}/config/' + '.'.join(version.split('.')[:2])
        os.makedirs(settings)
        os.makedirs(f'{self.config}/ide')
        with open(f'{settings}/kicad_common.json', 'w') as f:
            json.dump({'api': {'enable_server': True},
                       'graphics': {'canvas_type': {'opengl': 1, 'software': 2, 'vulkan': 3}[canvas]},
                       'do_not_show_again': {'data_collection_prompt': True, 'update_check_prompt': True},
                       'meta': {'filename': 'kicad_common.json', 'version': 7}}, f)
        for table, kind in (('sym-lib-table', 'sym_lib_table'), ('fp-lib-table', 'fp_lib_table'),
                            ('design-block-lib-table', 'design_block_lib_table')):
            with open(f'{settings}/{table}', 'w') as f:
                f.write(f'({kind}\n  (version 7)\n)\n')
        with open(f'{settings}/user.hotkeys', 'w') as f:
            f.write('common.Agent.sendSelection\tCtrl+Shift+J\t\n'
                    'pcbnew.DRCTool.runDRC\tCtrl+Shift+K\t\neeschema.InspectionTool.runERC\tCtrl+Shift+K\t\n')
        self.protocol = Protocol(f'{source}/api/proto', f'{self.dir}/proto')
        self.log = open(f'{self.dir}/log', 'w')
        self.display = Display(self.log)
        self.api = MockApi()
        self.claude = self.kicad = None
        print(f'KiCad {version}, files in {self.dir}', flush=True)

    def check(self, what, ok, detail=''):
        print(('PASS  ' if ok else 'FAIL  ') + what + (f'\n      {detail}' if detail and not ok else ''), flush=True)
        if not ok:
            self.failed.append(what)
            self.display.screenshot(f'{self.dir}/fail{len(self.failed)}.png')
        return ok

    def start(self, program, *args, env={}):
        self.kicad = KiCad(self.prefix, self.display, self.protocol, self.home, program, *args,
                           env={'CLAUDE_CONFIG_DIR': self.config, 'KICAD_IDE_SERVER': '1', **env})
        return self.kicad

    def locks(self):
        """(port, contents) of the lockfiles of this KiCad: one that was killed before leaves its own."""
        found = []
        for path in glob.glob(f'{self.config}/ide/*.lock'):
            try:
                with open(path) as f:
                    data = json.load(f)
            except (OSError, ValueError):
                continue
            if data.get('pid') == self.kicad.process.pid:
                found.append((int(os.path.basename(path)[:-5]), data))
        return found

    def lock(self):
        return wait_for('lockfile of KiCad', self.locks, 60)[0]

    def connect(self, cwd):
        self.claude = Claude(self.api, self.config, cwd)
        wait_for('client to be ready', lambda: b'\xe2\x9d\xaf' in self.claude.screen or b'>' in self.claude.screen)
        time.sleep(4)

    def raw(self):
        port, lock = self.lock()
        client = RawClient(port, lock['authToken'])
        client.request('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {},
                                      'clientInfo': {'name': 'test', 'version': '1'}}, id=0)
        client.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                    {'jsonrpc': '2.0', 'method': 'ide_connected', 'params': {'pid': os.getpid()}})
        return client

    # Selecting

    def header(self, doc):
        header = self.protocol.ItemHeader()
        header.document.CopyFrom(doc)
        return header

    def items(self, doc, kind, message):
        reply = self.kicad.call('GetItems', 'GetItemsResponse', header=self.header(doc),
                                types=[getattr(self.protocol, kind)])
        out = []
        for item in reply.items:
            m = self.protocol.messages[message]()
            if item.Unpack(m):
                out.append(m)
        return out

    def select(self, doc, *ids):
        self.kicad.call('ClearSelection', header=self.header(doc))
        if ids:
            self.kicad.call('AddToSelection', header=self.header(doc), items=ids)
        time.sleep(.6)

    def describe(self, doc, detail='SD_FULL'):
        return self.kicad.call('DescribeSelection', 'DescribeSelectionResponse', header=self.header(doc),
                               detail=getattr(self.protocol, detail)).text

    def highlighted(self, doc):
        return list(self.kicad.call('GetHighlightedNets', 'HighlightedNetsResponse', header=self.header(doc)).net_names)

    def asked(self, what, *expected):
        """What the model gets with a prompt; checks for the strings, or that there is no selection at all."""
        text = self.claude.ask(f'question {time.time():.3f}')
        if expected:
            missing = [e for e in expected if e not in text]
            if self.check(what, IDE_SELECTION in text and not missing, f'missing {missing} in {text[-1500:]!r}'):
                self.texts[what] = text[text.index(IDE_SELECTION):]
        else:
            self.check(what, IDE_SELECTION not in text, text[-1500:])
        return text

    def highlight_at(self, window, doc, item):
        """Press the hotkey for highlighting with the mouse on an item."""
        self.kicad.call('FocusOnItems', document=doc, items=[item])
        self.display.activate(window)
        # The canvas is not quite in the middle of the window: look around until something lights up
        for dx, dy in [(dx, dy) for dy in range(-60, 61, 6) for dx in (0, -40, 40)]:
            self.display.move(800 + dx, 500 + dy)
            time.sleep(.12)
            self.display.key('`')
            time.sleep(.25)
            if nets := self.highlighted(doc):
                return nets
        return []

    # Scenarios

    def lockfile(self):
        stale = {'mine': ('KiCad', 65001), 'foreign': ('VS Code', 65002)}
        dead = subprocess.Popen(['true'])
        dead.wait()
        for name, port in stale.values():
            with open(f'{self.config}/ide/{port}.lock', 'w') as f:
                json.dump({'workspaceFolders': [self.repo], 'pid': dead.pid, 'ideName': name, 'transport': 'ws',
                           'authToken': 'x'}, f)
        self.start('kicad', self.pro)
        port, lock = self.lock()
        path = f'{self.config}/ide/{port}.lock'
        self.check('lockfile names project directory and git root',
                   set(lock['workspaceFolders']) == {self.repo, self.project_dir}, lock)
        self.check('lockfile is private', stat.S_IMODE(os.stat(path).st_mode) == 0o600)
        self.check('own stale lockfile removed', not os.path.exists(f'{self.config}/ide/65001.lock'))
        self.check('foreign lockfile kept', os.path.exists(f'{self.config}/ide/65002.lock'))
        os.remove(f'{self.config}/ide/65002.lock')
        listening = subprocess.run(['ss', '-ltnH', f'sport = :{port}'], capture_output=True, text=True).stdout
        self.check('listens on localhost only', '127.0.0.1:' in listening and len(listening.splitlines()) == 1, listening)
        for what, kw in (('no token', {}), ('a wrong token', {'token': 'wrong'}),
                         ('a wrong protocol', {'token': lock['authToken'], 'protocol': 'other'}),
                         ('a foreign host name', {'token': lock['authToken'], 'host': 'example.com'})):
            client = RawClient(port, **kw)
            refused = client.status != 101
            if not refused:
                try:
                    client.send({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
                    refused = client.receive() is None
                except (BrokenPipeError, ConnectionResetError):
                    refused = True
            self.check(f'refuses {what}', refused)

    def open_editors(self):
        manager = self.display.window(self.name)
        self.display.activate(manager)
        self.display.key('ctrl+p')
        self.board = self.kicad.wait_document(self.protocol.DOCTYPE_PCB)
        self.pcb_window = self.display.window('PCB Editor')
        self.display.activate(manager)
        self.display.key('ctrl+e')
        self.schematic = self.kicad.wait_document(self.protocol.DOCTYPE_SCHEMATIC)
        self.sch_window = self.display.window('Schematic Editor')
        self.manager = manager
        time.sleep(2)

    def timed(self, what, call):
        """Median and worst time of a request, less that of one that does nothing."""
        def measure(f):
            times = []
            for _ in range(15):
                start = time.perf_counter()
                f()
                times.append(1000 * (time.perf_counter() - start))
            return sorted(times)
        base = measure(lambda: self.kicad.call('Ping'))[7]
        times = measure(call)
        self.times.append(f'{what}: {times[7] - base:.1f} ms, at most {times[-1] - base:.1f} ms')

    def timing(self):
        for name, window, kind, message in (
                ('board', self.pcb_window, 'KOT_PCB_FOOTPRINT', 'FootprintInstance'),
                ('schematic', self.sch_window, 'KOT_SCH_SYMBOL', 'SchematicSymbolInstance')):
            self.follow_sheet()
            doc = getattr(self, name)
            self.display.activate(window)
            items = self.items(doc, kind, message)
            every = [i.id for i in items]
            if name == 'board':
                tracks = self.items(doc, 'KOT_PCB_TRACE', 'Track')
                nets = [t.net.name for t in tracks]
                busiest = max(set(nets), key=nets.count)
                subjects = {'the busiest net, ' + busiest: [t.id for t in tracks if t.net.name == busiest],
                            'every track': [t.id for t in tracks]}
            else:
                subjects = {'every wire': [w.id for w in self.items(doc, 'KOT_SCH_LINE', 'SchematicLine')]}
            for what, ids in {'one part': every[:1], **subjects, 'every part': every}.items():
                self.select(doc, *ids)
                for detail in ('SD_NORMAL', 'SD_FULL'):
                    size = len(self.describe(doc, detail))
                    self.timed(f'{name}: {what} ({len(ids)}), {detail[3:].lower()}, {size} characters',
                               lambda: self.describe(doc, detail))
            self.select(doc)
            for request in ('CaptureView', 'RenderArea'):
                self.timed(f'{name}: {request}', lambda: self.kicad.call(request, header=self.header(doc)))

    def board_selection(self):
        doc = self.board
        # The user has both editors open and works in this one
        self.display.activate(self.pcb_window)
        self.asked('nothing selected, nothing sent')
        parts = sorted(self.items(doc, 'KOT_PCB_FOOTPRINT', 'FootprintInstance'),
                       key=lambda f: -len(f.definition.items))
        tracks = self.items(doc, 'KOT_PCB_TRACE', 'Track')
        ref = parts[0].reference_field.text.text.text
        self.select(doc, parts[0].id)
        self.asked('board: a part', self.name + '.kicad_pcb', f'Selected: part {ref}', 'pins by net')
        self.texts['board: a part, full'] = self.describe(doc)
        # The client does not repeat a selection it has sent, so only one it has not sent shows that it forgets
        self.select(doc, parts[1].id)
        self.select(doc)
        self.asked('board: unselected, nothing sent')
        self.select(doc, *(p.id for p in parts[:6]))
        self.asked('board: several parts', '6 parts')
        net = next(t.net.name for t in tracks if 'GND' not in t.net.name)
        of_net = [t for t in tracks if t.net.name == net]
        self.select(doc, of_net[0].id)
        self.asked('board: a track with its net', 'track', f'net {net}', 'pin', 'routed')
        self.select(doc, *(t.id for t in tracks))
        self.asked('board: all tracks', 'nets')
        self.select(doc, of_net[0].id)
        self.kicad.call('RunAction', action='pcbnew.EditorControl.highlightNetSelection')
        self.kicad.call('ClearSelection', header=self.header(doc))
        time.sleep(.6)
        self.check('board: GetHighlightedNets', self.highlighted(doc) == [net], self.highlighted(doc))
        self.select(doc, *(t.id for t in of_net))
        self.asked('board: a whole net selected', net)
        self.select(doc)
        self.asked('board: a highlighted net', f'Highlighted: net {net}', 'Selected: nothing', 'class')
        self.texts['board: a highlighted net, full'] = self.describe(doc)
        self.kicad.call('RunAction', action='pcbnew.EditorControl.clearHighlight')
        time.sleep(.6)
        self.asked('board: highlight cleared, nothing sent')

    def follow_sheet(self):
        """Selecting parts on the board takes the schematic editor to the sheet of one of them."""
        self.schematic = self.kicad.wait_document(self.protocol.DOCTYPE_SCHEMATIC)

    def schematic_selection(self):
        self.follow_sheet()
        doc = self.schematic
        self.display.activate(self.sch_window)
        # The net highlighted on the board lit up here too, and clearing it there leaves it lit
        self.unhighlight(doc)
        symbols = [s for s in self.items(doc, 'KOT_SCH_SYMBOL', 'SchematicSymbolInstance')
                   if not s.reference_field.text.text.startswith('#')]
        lines = self.items(doc, 'KOT_SCH_LINE', 'SchematicLine')
        symbol = max(symbols, key=lambda s: len(s.definition.items))
        self.select(doc, symbol.id)
        self.asked('schematic: a part', self.name + '.kicad_sch', f'Selected: part {symbol.reference_field.text.text}',
                   'pins by net')
        self.texts['schematic: a part, full'] = self.describe(doc)
        self.select(doc, next(s.id for s in symbols if s is not symbol))
        self.select(doc)
        self.asked('schematic: unselected, nothing sent')
        self.select(doc, *(s.id for s in symbols[:6]))
        self.asked('schematic: several parts', 'parts')
        self.select(doc, lines[0].id)
        self.asked('schematic: a wire with its net', 'net ', 'on sheet')
        self.select(doc)
        nets = self.highlight_at(self.sch_window, doc, lines[0].id)
        self.check('schematic: GetHighlightedNets', bool(nets))
        if nets:
            time.sleep(.6)
            self.asked('schematic: a highlighted net', f'Highlighted: net {nets[0]}', 'pin')
            self.texts['schematic: a highlighted net, full'] = self.describe(doc)
        self.unhighlight(doc)
        self.asked('schematic: highlight cleared, nothing sent')

    def unhighlight(self, doc):
        # The canvas takes the key only with the focus. The first Escape drops the selection. RunAction reaches
        # only the board editor when both are open.
        self.display.drag(380, 880, 380, 880)
        for _ in range(4):
            time.sleep(.6)
            if not self.highlighted(doc):
                break
            self.display.key('escape')
        self.check('schematic: Escape clears the highlight', not self.highlighted(doc))

    def drag_select(self):
        """A drag over the whole board may not send more than a few messages."""
        client = self.raw()
        parts = self.items(self.board, 'KOT_PCB_FOOTPRINT', 'FootprintInstance')
        self.kicad.call('FocusOnItems', document=self.board, items=[p.id for p in parts])
        self.display.activate(self.pcb_window)
        time.sleep(1)
        client.socket.settimeout(1.5)
        seen = []

        def drain():
            try:
                while (m := client.receive()) is not None:
                    if m.get('method') == 'selection_changed':
                        seen.append(m['params'])
            except TimeoutError:
                pass

        drain()
        seen.clear()
        client.file = client.socket.makefile('rb')
        self.display.drag(360, 170, 1230, 890)
        drain()
        if seen:
            self.texts['board: a drag-selection, pushed'] = seen[-1]['text']
            self.texts['board: a drag-selection, full'] = self.describe(self.board)
        self.check('drag-select sends the outcome', seen and 'Selected: ' in seen[-1]['text'], seen)
        self.check('drag-select does not flood', len(seen) <= 3, f'{len(seen)} messages')
        self.select(self.board)
        client.socket.close()

    def send_to_agent(self):
        part = self.items(self.board, 'KOT_PCB_FOOTPRINT', 'FootprintInstance')[0]
        self.follow_sheet()
        symbol = next(s for s in self.items(self.schematic, 'KOT_SCH_SYMBOL', 'SchematicSymbolInstance')
                      if not s.reference_field.text.text.startswith('#'))
        for name, window, doc, item in (('board', self.pcb_window, self.board, part),
                                        ('schematic', self.sch_window, self.schematic, symbol)):
            self.display.activate(window)
            self.select(doc, item.id)
            before = len(self.claude.screen)
            self.display.move(800, 500)
            self.display.key('ctrl+shift+j')
            try:
                wait_for('mention', lambda: b'agent-' in self.claude.screen[before:], 5)
            except TimeoutError:
                self.check(f'{name}: send to agent', False, self.claude.screen[before:][-500:])
                continue
            text = self.asked(f'{name}: send to agent', 'KiCad')
            self.check(f'{name}: the file sent was read', 'Positions' in text, text[-2500:])
            pictures = re.findall(r'/\S+\.png', text)
            self.check(f'{name}: two pictures sent', len(set(pictures)) == 2 and all(map(os.path.exists, pictures)),
                       pictures)
            self.keep_pictures(f'{name}-sent', *dict.fromkeys(pictures))
            self.select(doc)

    def keep_pictures(self, name, *paths):
        """KiCad removes them on exit."""
        os.makedirs(f'{self.dir}/pictures', exist_ok=True)
        for path in paths:
            if os.path.exists(path):
                shutil.copy(path, f'{self.dir}/pictures/{name}-{os.path.basename(path)}')

    def snapshots(self):
        for name, kind, message, highlight in (
                ('board', 'KOT_PCB_FOOTPRINT', 'FootprintInstance', True),
                ('schematic', 'KOT_SCH_SYMBOL', 'SchematicSymbolInstance', False)):
            self.follow_sheet()
            doc = getattr(self, name)
            items = sorted(self.items(doc, kind, message), key=lambda i: -len(i.definition.items))

            def picture(what, request, **fields):
                reply = self.kicad.call(request, 'SnapshotResponse', header=self.header(doc), **fields)
                with open(reply.path, 'rb') as f:
                    data = f.read()
                size = struct.unpack('>II', data[16:24])
                self.check(f'{name}: {what}', data[:4] == b'\x89PNG' and size == (reply.width, reply.height)
                           and reply.area.size.x_nm > 0, f'{size} {reply}')
                self.check(f'{name}: {what} is private', stat.S_IMODE(os.stat(reply.path).st_mode) == 0o600 and
                           stat.S_IMODE(os.stat(os.path.dirname(reply.path)).st_mode) == 0o700)
                self.keep_pictures(f'{name}-{what}'.replace(' ', '-'), reply.path)
                return reply

            def refused(what, **fields):
                try:
                    self.kicad.call('RenderArea', header=self.header(doc), **fields)
                except KiCadError as e:
                    return self.check(f'{name}: {what} is refused', True)
                self.check(f'{name}: {what} is refused', False)

            self.select(doc, items[0].id)
            if highlight:
                self.kicad.call('RunAction', action='pcbnew.EditorControl.highlightNetSelection')
                time.sleep(.5)
            view = picture('view', 'CaptureView')
            whole = picture('all of it', 'RenderArea')
            self.check(f'{name}: longer side is 1400 pixels', max(whole.width, whole.height) == 1400, whole)
            picture('an item', 'RenderArea', items=[items[0].id], width=800, height=600)
            area = self.protocol.Box2()
            area.position.CopyFrom(items[0].position)
            area.size.x_nm = area.size.y_nm = 10_000_000
            shown = picture('an area', 'RenderArea', area=area, width=500)
            self.check(f'{name}: the area asked for', shown.height == 500 and
                       abs(shown.area.position.x_nm - area.position.x_nm) < 50_000 and
                       abs(shown.area.size.x_nm - 10_000_000) < 50_000, shown)
            self.check(f'{name}: the view has not moved', picture('view again', 'CaptureView').area == view.area)
            refused('an unknown item', items=[self.protocol.KIID(value='00000000-0000-0000-0000-00000000dead')])
            refused('a huge picture', width=100000)
            if highlight:
                self.kicad.call('RunAction', action='pcbnew.EditorControl.clearHighlight')
            self.select(doc)
        for _ in range(25):
            last = self.kicad.call('RenderArea', 'SnapshotResponse', header=self.header(self.board), width=50).path
        files = os.listdir(os.path.dirname(last))
        self.check('only the last files are kept', len(files) == 20 and os.path.basename(last) in files, files)

    def edit(self):
        """KiCad offers no openDiff: the client has to show the change by itself."""
        path = f'{self.repo}/edited.txt'
        with open(path, 'w') as f:
            f.write('one\ntwo\n')
        self.api.calls = [('Read', {'file_path': path}),
                          ('Edit', {'file_path': path, 'old_string': 'two', 'new_string': 'three', 'replace_all': False})]
        n, before = len(self.api.requests), len(self.claude.screen)
        self.claude.type('edit the file')
        time.sleep(.7)
        self.claude.type('\r')

        def prompt():
            text = re.sub(rb'\x1b\[[0-9;?]*[a-zA-Z]|\s', b'', self.claude.screen[before:])
            return b'Doyouwantto' in text

        try:
            wait_for('permission prompt', prompt)
            time.sleep(1)
            self.claude.type('\r')
            wait_for('result of the edit', lambda: len(self.api.requests) >= n + 3)
        except TimeoutError as e:
            self.check('client edits files while connected', False, f'{e}: {self.claude.screen[before:][-1500:]}')
            self.claude.type('\x1b')
            return
        with open(path) as f:
            self.check('client edits files while connected', f.read() == 'one\nthree\n')
        time.sleep(1)

    def diagnostics(self):
        """A damaged document, checked by the user: the violations have to arrive as KiCad found them."""
        for program, path, kind, item, message, title, other in (
                ('pcbnew', self.pcb, 'DOCTYPE_PCB', 'KOT_PCB_TRACE', 'Track', 'PCB Editor', 'Design Rules Checker'),
                ('eeschema', self.sch, 'DOCTYPE_SCHEMATIC', 'KOT_SCH_LINE', 'SchematicLine', 'Schematic Editor',
                 'Electrical Rules Checker')):
            self.start(program, path)
            doc = self.kicad.wait_document(getattr(self.protocol, kind))
            window = self.display.window(title)
            client = self.raw()

            def violations(**arguments):
                reply = client.request('tools/call', {'name': 'getDiagnostics', 'arguments': arguments}, id=5)
                files = json.loads(reply['result']['content'][0]['text'])
                return [d for f in files if f['uri'].endswith(os.path.basename(path)) for d in f['diagnostics']]

            self.check(f'{program}: no violations before a check', violations() == [], violations())
            self.kicad.call('DeleteItems', header=self.header(doc),
                            item_ids=[t.id for t in self.items(doc, item, message)[:3]])
            self.display.activate(window)
            self.display.key('ctrl+shift+k')
            self.display.activate(self.display.window(other))
            self.display.key('return')
            try:
                found = wait_for('violations', violations, 40)
            except TimeoutError:
                found = []
            if self.check(f'{program}: getDiagnostics has the violations',
                          any('unconnected' in d['code'] or 'dangling' in d['code'] or 'not_connected' in d['code']
                              for d in found), found):
                self.texts[f'{program}: getDiagnostics, {len(found)} violations, first two'] = json.dumps(found[:2], indent=1)
                self.check(f'{program}: getDiagnostics for one file', violations(uri=f'file://{path}') == found)
                self.check(f'{program}: getDiagnostics for another file', violations(uri='file:///other') == [])
            client.socket.close()
            # The document is modified: a regular exit would ask to save it
            self.kicad.terminate()

    def alive(self, what):
        time.sleep(2)
        self.check(f'KiCad survives {what}', self.kicad.alive(), self.exit_reason())

    def exit_reason(self):
        with open(self.kicad.log.name) as f:
            return f'exit {self.kicad.process.poll()}: {f.read()[-800:]}'

    def quit(self, window, what):
        self.display.close_window(window)
        try:
            self.kicad.process.wait(40)
        except subprocess.TimeoutExpired:
            self.check(f'KiCad exits: {what}', False, f'still running, windows {list(self.display.windows())}')
            self.kicad.terminate()
        else:
            self.check(f'KiCad exits: {what}', self.kicad.process.returncode == 0, self.exit_reason())
        self.check(f'lockfile removed: {what}', not self.locks(), self.locks())
        self.check(f'files removed: {what}', not glob.glob(f'{self.home}/tmp/kicad/agent-*'))

    def closing(self):
        parts = self.items(self.board, 'KOT_PCB_FOOTPRINT', 'FootprintInstance')
        self.display.activate(self.pcb_window)
        self.select(self.board, parts[0].id)
        self.display.close_window(self.pcb_window)
        wait_for('board editor closed', lambda: not any('PCB Editor' in w for w in self.display.windows()), 20)
        time.sleep(.6)
        self.alive('closing the board editor with a selection')
        self.asked('board editor closed, nothing sent')
        self.display.activate(self.manager)
        self.display.key('ctrl+p')
        self.board = self.kicad.wait_document(self.protocol.DOCTYPE_PCB)
        self.pcb_window = self.display.window('PCB Editor')
        time.sleep(2)
        self.select(self.board, parts[0].id)
        self.asked('board editor reopened', 'Selected: part')
        self.claude.process.kill()
        self.claude.process.wait()
        self.alive('the client being killed')
        self.select(self.board, parts[1].id)
        self.connect(self.project_dir)
        self.asked('client started again, in the project directory', 'Selected: part')
        self.display.close_window(self.sch_window)
        self.alive('closing the schematic editor')
        self.display.close_window(self.pcb_window)
        self.alive('closing the last editor')
        self.quit(self.manager, 'project manager with the client connected')
        self.claude.close()

    def standalone(self):
        for program, path, kind, item, message, title in (
                ('pcbnew', self.pcb, 'DOCTYPE_PCB', 'KOT_PCB_FOOTPRINT', 'FootprintInstance', 'PCB Editor'),
                ('eeschema', self.sch, 'DOCTYPE_SCHEMATIC', 'KOT_SCH_LINE', 'SchematicLine', 'Schematic Editor')):
            self.start(program, path)
            doc = self.kicad.wait_document(getattr(self.protocol, kind))
            window = self.display.window(title)
            self.lock()
            self.connect(self.repo)
            self.select(doc, self.items(doc, item, message)[0].id)
            self.asked(f'standalone {program}', 'Selected: ')
            self.quit(window, f'standalone {program} with a selection and the client connected')
            self.claude.close()

    def switched_off(self):
        self.start('pcbnew', self.pcb, env={'KICAD_IDE_SERVER': '0'})
        self.kicad.wait_document(self.protocol.DOCTYPE_PCB)
        time.sleep(3)
        self.check('switched off: no lockfile', not self.locks())
        self.quit(self.display.window('PCB Editor'), 'switched off')

    def run(self, only):
        together = [self.lockfile, self.open_editors, self.board_selection, self.schematic_selection,
                    self.drag_select, self.send_to_agent, self.snapshots, self.edit, self.timing, self.closing]
        try:
            if not only or 'manager' in only:
                for scenario in together:
                    print(f'-- {scenario.__name__}', flush=True)
                    scenario()
                    if scenario == self.open_editors:
                        self.connect(self.repo)
            for scenario in (self.standalone, self.diagnostics, self.switched_off):
                if not only or scenario.__name__ in only:
                    print(f'-- {scenario.__name__}', flush=True)
                    scenario()
        except Exception:
            self.failed.append('stopped')
            traceback.print_exc()
            self.display.screenshot(f'{self.dir}/stopped.png')
            if self.kicad:
                print(self.exit_reason())
        finally:
            if self.kicad:
                self.kicad.terminate()
            if self.claude and self.claude.process.poll() is None:
                self.claude.process.kill()
            self.display.close()
        for what, text in self.texts.items():
            print(f'\n===== {what}\n{text}')
        print('\nTimes on the main thread, less those of a ping:\n' + '\n'.join(self.times))
        print(f'\n{len(self.failed)} failed {self.failed or ""}')
        if not self.failed and not self.keep:
            shutil.rmtree(self.dir)
        return 1 if self.failed else 0


if __name__ == '__main__':
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument('prefix', help='where KiCad is installed, e.g. dist/ide')
    a.add_argument('project', help='.kicad_pro with a routed board; worked on in a copy')
    a.add_argument('--source', default=f'{here}/kicad-ide', help='source tree of that KiCad, for its .proto files')
    a.add_argument('--only', action='append', choices=['manager', 'standalone', 'diagnostics', 'switched_off'])
    a.add_argument('--canvas', choices=['software', 'opengl', 'vulkan'], default='software',
                   help='a canvas that does not work here makes KiCad open a dialog, which stops the test')
    a.add_argument('--keep', action='store_true', help='keep the temporary directory of a run that passed')
    a = a.parse_args()
    sys.exit(Test(os.path.abspath(a.prefix), a.project, a.source, a.keep, a.canvas).run(a.only))
