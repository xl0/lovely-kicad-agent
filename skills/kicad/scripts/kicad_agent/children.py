"""Programs that work for us and end when we do, however that comes about: a signal, an error, or that we are simply gone."""
import contextlib
import ctypes
import os
import signal
import subprocess
import sys
import threading

ENDS = signal.SIGTERM, signal.SIGINT, signal.SIGHUP
PATIENCE = 5  # seconds to tidy up in after a signal: Python hears of one only when a call into C, a long rule check say, comes back
PR_SET_PDEATHSIG = 1
prctl = ctypes.CDLL(None, use_errno=True).prctl if sys.platform == 'linux' else lambda *_: 0
running, lock, ending, watched = set(), threading.Lock(), threading.Event(), threading.Event()


def start(command, **more):
    """subprocess.Popen of a program that the system kills when the thread that called this ends: call it from one that waits for the program"""
    us = os.getpid()

    def tied():
        prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
        if os.getppid() != us:  # gone already
            os._exit(1)
    with lock:
        if ending.is_set():
            raise SystemExit(1)
        process = subprocess.Popen(command, preexec_fn=tied, **more)
        running.difference_update([p for p in running if p.returncode is not None])
        running.add(process)
    return process


def run(command):
    """(return code, stderr) of a program that ends with us"""
    process = start(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    told = process.communicate()[1]
    return process.returncode, told


def end_all():
    ending.set()
    with lock:
        for p in running:
            if p.returncode is None:
                p.kill()


@contextlib.contextmanager
def end_with_us(tidy=None):
    """In here SIGTERM, SIGINT and SIGHUP end what `start` started, and then us, as any other error does. So does the end of the shell or program that
    started us, unless we were sent to the background (`&` in a script, nohup, setsid). tidy: may be called instead, where nothing
    but files of our own is at stake, if Python does not get to it in time."""
    if watched.is_set() or threading.current_thread() is not threading.main_thread():  # signals are the main thread's
        yield
        return
    watched.set()
    parent = os.getppid()
    reads, writes = os.pipe()
    os.set_blocking(writes, False)

    def watch():
        """Hears of a signal at once, also while Python waits for a call into C"""
        while number := os.read(reads, 1):
            if number[0] in ENDS or number[0] == signal.SIGUSR1 and os.getppid() != parent:
                end_all()
                if tidy and not left.wait(PATIENCE):
                    tidy()
                    os._exit(128 + number[0])
                return

    def ended(number, _):
        if number != signal.SIGUSR1 or os.getppid() != parent:  # that also comes when only a thread of the parent ends
            end_all()
            raise KeyboardInterrupt if number == signal.SIGINT else SystemExit(128 + number)
    ignored = {n for n in ENDS if signal.getsignal(n) == signal.SIG_IGN}
    attached = not ignored & {signal.SIGINT, signal.SIGHUP} and os.getpgrp() != os.getpid()  # a job of a terminal gets its SIGHUP
    before = {n: signal.signal(n, ended) for n in (*ENDS, *([signal.SIGUSR1] if attached else [])) if n not in ignored}
    old, left = signal.set_wakeup_fd(writes, warn_on_full_buffer=False), threading.Event()
    watcher = threading.Thread(target=watch, daemon=True)
    watcher.start()
    if attached:
        prctl(PR_SET_PDEATHSIG, signal.SIGUSR1)
        if os.getppid() != parent:
            os.kill(os.getpid(), signal.SIGTERM)
    try:
        yield
    finally:
        left.set()
        if attached:
            prctl(PR_SET_PDEATHSIG, 0)
        signal.set_wakeup_fd(old)
        for n, handler in before.items():
            signal.signal(n, handler)
        os.close(writes)
        watcher.join()
        os.close(reads)
        watched.clear()
