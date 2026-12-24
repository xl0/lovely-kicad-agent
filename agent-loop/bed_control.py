"""Who has the pointer and the keys of a bed: the agent, or the person watching it.

One process of this runs in each bed. While the agent has control, what the person does in the viewer is ignored, a bar on
the screen says so, and the agent's pointer is drawn (a viewer shows only the person's own). An agent has control as long as
its connection to `control.sock` is open, so it ends when the agent's process does, however that happens. Requests, one a
line: `hold WHY` (answered when granted; one at a time), `mark` (a click was made here), `hide` (nothing drawn while this
connection is open: for screenshots)."""
import os
import selectors
import shutil
import socket
import subprocess
import sys
import time

import Xlib.ext

# python-xlib's XFIXES support breaks on Xtigervnc
Xlib.ext.__extensions__[:] = [e for e in Xlib.ext.__extensions__ if e[0] != 'XFIXES']
from Xlib import X, display  # noqa: E402
from Xlib.ext import shape  # noqa: E402

ORANGE, DARK, WHITE = 0xff7a00, 0x202020, 0xffffff
ARROW = [(0, 0), (0, 25), (6, 20), (10, 29), (15, 27), (11, 18), (19, 18)]
PATIENCE = 10  # seconds for the person to let go of buttons and keys


def vnc(program):
    """TigerVNC's program."""
    found = shutil.which(program)
    if not found:
        sys.exit(f'no {program}: sudo apt install tigervnc-standalone-server tigervnc-viewer')
    return found


def allow_person(display_name, allowed):
    for name in ('AcceptPointerEvents', 'AcceptKeyEvents'):
        r = subprocess.run([vnc('tigervncconfig'), '-display', display_name, '-set', f'{name}={int(allowed)}'],
                           capture_output=True, text=True)
        if r.returncode or 'failed' in r.stderr:  # it exits with 0 even when it fails
            raise RuntimeError(f'{name}: {r.stderr.strip()}')


class Drawing:
    """The bar, the pointer and the click mark: windows that take no input and that the window manager does not see."""

    def __init__(self, x):
        self.x, self.screen = x, x.screen()
        self.root = self.screen.root
        self.font = x.open_font('9x15bold')
        self.pointer = self.window(20, 30, WHITE)
        self.pointer.shape_mask(shape.SO.Set, shape.SK.Bounding, 0, 0, self.polygon(20, 30, ARROW))
        self.ring = self.window(41, 41, ORANGE)
        self.ring.shape_mask(shape.SO.Set, shape.SK.Bounding, 0, 0, self.circle(41, 5))
        self.bar = self.window(10, 24, ORANGE)
        self.text, self.at, self.ring_until = '', None, 0

    def window(self, w, h, colour):
        window = self.root.create_window(0, 0, w, h, 0, X.CopyFromParent, background_pixel=colour, override_redirect=True,
                                         event_mask=X.ExposureMask)
        window.shape_rectangles(shape.SO.Set, shape.SK.Input, 0, 0, 0, [])
        return window

    def mask(self, w, h):
        bitmap = self.root.create_pixmap(w, h, 1)
        bitmap.fill_rectangle(bitmap.create_gc(foreground=0), 0, 0, w, h)
        return bitmap, bitmap.create_gc(foreground=1, background=0)

    def polygon(self, w, h, points):
        bitmap, gc = self.mask(w, h)
        bitmap.fill_poly(gc, X.Complex, X.CoordModeOrigin, points)
        return bitmap

    def circle(self, size, thick):
        bitmap, gc = self.mask(size, size)
        gc.change(line_width=thick)
        bitmap.arc(gc, thick, thick, size - 2 * thick, size - 2 * thick, 0, 360 * 64)
        return bitmap

    def show(self, text):
        self.text = f' The agent has the pointer{": " + text if text else ""} '
        width = 9 * len(self.text)
        self.bar.configure(x=(self.screen.width_in_pixels - width) // 2, y=0, width=width)
        self.bar.map()
        self.at = None
        self.pointer.map()
        self.paint()

    def paint(self):
        self.bar.clear_area()
        self.bar.draw_text(self.bar.create_gc(font=self.font, foreground=DARK), 0, 17, self.text.encode('latin-1', 'replace'))
        inner = [(2, 5), (2, 21), (6, 17), (11, 26), (12, 25), (8, 16), (14, 16)]
        self.pointer.fill_poly(self.pointer.create_gc(foreground=ORANGE), X.Complex, X.CoordModeOrigin, inner)
        self.x.sync()

    def hide(self):
        for w in (self.bar, self.pointer, self.ring):
            w.unmap()
        self.x.sync()

    def mark(self):
        p = self.root.query_pointer()
        self.ring.configure(x=p.root_x - 20, y=p.root_y - 20, stack_mode=X.Above)
        self.ring.map()
        self.ring_until = time.time() + 0.6
        self.x.sync()

    def follow(self):
        p = self.root.query_pointer()
        if (p.root_x, p.root_y) != self.at:
            self.at = p.root_x, p.root_y
            self.pointer.configure(x=self.at[0], y=self.at[1])
        for w in (self.bar, self.pointer):  # over windows raised meanwhile
            w.configure(stack_mode=X.Above)
        if self.ring_until and time.time() > self.ring_until:
            self.ring.unmap()
            self.ring_until = 0
        while self.x.pending_events():
            if self.x.next_event().type == X.Expose:
                self.paint()
        self.x.sync()

    def person_busy(self):
        """A button or key is down: taking control now would leave it stuck."""
        buttons = X.Button1Mask | X.Button2Mask | X.Button3Mask
        return bool(self.root.query_pointer().mask & buttons) or any(self.x.query_keymap())


def serve(path):
    x = display.Display()
    drawing = Drawing(x)
    allow_person(x.get_display_name(), True)
    server = socket.socket(socket.AF_UNIX)
    server.bind(path + '.new')
    server.listen(16)
    os.rename(path + '.new', path)  # there once it answers
    select = selectors.DefaultSelector()
    select.register(server, selectors.EVENT_READ)
    waiting, holder, hiding = [], None, set()  # waiting: [(connection, why, since)]
    try:
        while True:
            for key, _ in select.select(0.03 if holder or waiting else None):
                c = key.fileobj
                if c is server:
                    c, _ = server.accept()
                    select.register(c, selectors.EVENT_READ)
                    continue
                try:
                    data = c.recv(1000).decode()
                except ConnectionError:
                    data = ''
                if not data:  # done, or dead
                    select.unregister(c)
                    waiting = [w for w in waiting if w[0] is not c]
                    if c in hiding:
                        hiding.discard(c)
                        if holder and not hiding:
                            drawing.show(why)
                    if c is holder:
                        holder = None
                        if not waiting:
                            allow_person(x.get_display_name(), True)
                        drawing.hide()
                    c.close()  # the other side waits for this
                    continue
                for line in data.splitlines():
                    verb, _, rest = line.partition(' ')
                    if verb == 'hold':
                        waiting.append((c, rest, time.time()))
                    elif verb == 'mark':
                        if holder and not hiding:
                            drawing.mark()
                        c.sendall(b'ok\n')
                    elif verb == 'hide':
                        hiding.add(c)
                        drawing.hide()
                        c.sendall(b'drawn\n' if holder else b'ok\n')
            if waiting and not holder:
                c, why, since = waiting[0]
                if not drawing.person_busy():
                    waiting.pop(0)
                    allow_person(x.get_display_name(), False)
                    holder = c
                    if not hiding:
                        drawing.show(why)
                    c.sendall(b'ok\n')
                elif time.time() - since > PATIENCE:
                    waiting.pop(0)
                    c.sendall(b'the person holds a button or key down\n')
            if holder and not hiding:
                drawing.follow()
    finally:
        allow_person(x.get_display_name(), True)


class Connection:
    """The agent's end: `with Connection(path, 'hold drawing a wire'):`."""

    def __init__(self, path, request):
        self.path, self.request = path, request

    def __enter__(self):
        self.socket = socket.socket(socket.AF_UNIX)
        self.socket.connect(self.path)
        self.answer = self.ask(self.request)
        if self.answer not in ('ok', 'drawn'):
            self.socket.close()
            sys.exit(self.answer or 'the bed\'s control process is gone')
        return self

    def ask(self, request):
        self.socket.sendall(request.encode() + b'\n')
        return self.socket.makefile().readline().strip()

    def __exit__(self, *_):
        self.socket.shutdown(socket.SHUT_WR)
        self.socket.recv(1)  # until the other side has acted on it
        self.socket.close()


if __name__ == '__main__':
    serve(sys.argv[1])
