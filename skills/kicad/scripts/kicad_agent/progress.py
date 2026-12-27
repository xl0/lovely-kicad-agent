"""What a long command is at, on stderr for whoever reads along: at the start and every `EVERY` seconds. One that says nothing looks as if it hung."""
import contextlib
import sys
import threading
import time

EVERY = 20


class Now:
    what, more = '', None


def at(what, more=None):
    """From now on the command does this. more(): a word on how far it is, asked for each time that it is told"""
    Now.what, Now.more = what, more


@contextlib.contextmanager
def told(command, what):
    at(what)
    begun, done = time.time(), threading.Event()

    def tell():
        while True:
            more = ''
            with contextlib.suppress(Exception):  # what it looks at may be gone just now
                more = Now.more() if Now.more else ''
            print(f'(kc {command}: {time.time() - begun:.0f} s, {Now.what}{more and ": " + more})', file=sys.stderr, flush=True)
            if done.wait(EVERY):
                return
    threading.Thread(target=tell, daemon=True).start()
    try:
        yield
    finally:
        done.set()
