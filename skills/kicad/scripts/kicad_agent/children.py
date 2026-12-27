"""Programs that work for us and end when we do, however that comes about: a signal, an error, or that we are simply gone."""
import contextlib
import ctypes
import os
import signal
import subprocess
import sys
import threading
import time
import weakref

ENDS = signal.SIGTERM, signal.SIGINT, signal.SIGHUP
PATIENCE = 1, 1  # seconds after a signal: until requests to a KiCad are hung up, and from then until we end without tidying up in Python
PR_SET_PDEATHSIG = 1
prctl = ctypes.CDLL(None, use_errno=True).prctl if sys.platform == 'linux' else lambda *_: 0


class State:
    """No locks: a signal's handler runs in the middle of anything, also of itself (`timeout` sends two), and would wait for what it interrupted"""
    ending = 0  # the signal by which we end
    whole = 0  # > 0: in what is not to be broken off by an error; the signal's comes after it
    watched = False
    parent = 0  # the process that started us
    attached = False  # we are not in the background: we may be `tied`, to end with it
    tied = False


running, tidies, clients = set(), [], weakref.WeakSet()  # programs; what to call if Python does not get to tidy up; those that wait for a KiCad
needed = {}  # {program that the others work for: what raises the error if it has ended}


def start(command, before=None, **more):
    """subprocess.Popen of a program that the system kills when the thread that called this ends: call it from one that waits for the program. before: called in it first"""
    us = os.getpid()

    def tied():
        prctl(PR_SET_PDEATHSIG, signal.SIGKILL)
        if os.getppid() != us:  # gone already
            os._exit(1)
        if before:
            before()
    if State.ending:
        raise SystemExit(128 + State.ending)
    process = subprocess.Popen(command, preexec_fn=tied, **more)
    running.difference_update([p for p in tuple(running) if p.returncode is not None])
    running.add(process)
    if State.ending:  # the signal came in between: it did not know this one
        process.kill()
        process.wait()
        raise SystemExit(128 + State.ending)
    return process


def run(command):
    """(return code, stderr) of a program that ends with us"""
    process = start(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        while True:
            with contextlib.suppress(subprocess.TimeoutExpired):
                told = process.communicate(timeout=0.2)[1]
                return process.returncode, told
            all_there()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def all_there():
    """For what takes long without a word to the KiCad it works for: an error if that has ended"""
    for process, ended_ in tuple(needed.items()):
        if process.poll() is not None:
            ended_()


def end(process):
    """Ends a program of ours: asked first, then not"""
    process.terminate()
    try:
        process.wait(1)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def how(process):
    """How a program ended, in words"""
    code = process.wait()
    return f'signal {-code}, {signal.Signals(-code).name}' if code < 0 else f'code {code}'


def end_all():
    for p in tuple(running):
        if p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(p.pid, signal.SIGKILL)


@contextlib.contextmanager
def unbroken():
    """What is made in here is noted before a signal ends us, or `tidies` has to"""
    State.whole += 1
    try:
        yield
    finally:
        State.whole -= 1
        if State.ending and not State.whole and threading.current_thread() is threading.main_thread() and not sys.exc_info()[0]:
            ended(State.ending)


def ended(number):
    raise KeyboardInterrupt if number == signal.SIGINT else SystemExit(128 + number)


@contextlib.contextmanager
def tidied(what):
    """`what` is called if a signal ends us in here and Python does not get to tidy up: it waits for a KiCad, or computes. Only what is quick"""
    tidies.append(what)
    try:
        yield
    finally:
        tidies.remove(what)


@contextlib.contextmanager
def end_by_signals():
    """In here SIGTERM, SIGINT and SIGHUP end what `start` started, and then us, within `PATIENCE`: as any other error does if Python gets to it"""
    reads, writes = os.pipe()
    os.set_blocking(writes, False)
    State.parent = os.getppid()
    ours = lambda number: number in ENDS or number == signal.SIGUSR1 and State.tied and os.getppid() != State.parent  # that also comes when only a thread of the parent ends

    def watch():
        """Hears of a signal at once, also while Python waits for a call into C"""
        while number := os.read(reads, 1):
            if ours(number[0]):
                State.ending = State.ending or number[0]
                end_all()
                time.sleep(PATIENCE[0])
                for client in tuple(clients) if not State.whole else ():
                    client.hang_up()
                time.sleep(PATIENCE[1])
                end_all()
                last = threading.Thread(target=tidy_up, daemon=True)  # which may wait for a lock that nobody will open
                last.start()
                last.join(PATIENCE[1])
                os.write(2, f'{said(number[0])}\n'.encode())
                os._exit(128 + number[0])
        os.close(reads)

    def heard(number, _):
        if ours(number) and not heard.once:
            heard.once = True
            State.ending = State.ending or number
            end_all()
            if not State.whole:
                ended(number)
    heard.once = False
    ignored = {n for n in ENDS if signal.getsignal(n) == signal.SIG_IGN}
    State.attached = not ignored & {signal.SIGINT, signal.SIGHUP} and os.getpgrp() != os.getpid()  # a job of a terminal gets its SIGHUP
    before = {n: signal.signal(n, heard) for n in (*ENDS, signal.SIGUSR1) if n not in ignored}
    old = signal.set_wakeup_fd(writes, warn_on_full_buffer=False)
    threading.Thread(target=watch, daemon=True).start()
    State.watched = True
    try:
        yield
    finally:
        if not State.ending:  # else it watches until we are gone: what runs at the exit may wait for a KiCad, too
            State.watched = False
            signal.set_wakeup_fd(old)
            for n, handler in before.items():
                signal.signal(n, handler)
            os.close(writes)


def said(number):
    return f'kc: ended by {signal.Signals(number).name}'


def tidy_up():
    for what in reversed(tuple(tidies)):
        with contextlib.suppress(Exception):
            what()


@contextlib.contextmanager
def end_with_us(tidy=None):
    """For work with programs of our own: it also ends when the shell or program ends that started us, unless we were sent to the background (`&` in a
    script, nohup, setsid). tidy: as with `tidied`"""
    main = threading.current_thread() is threading.main_thread()  # signals are its
    with end_by_signals() if main and not State.watched else contextlib.nullcontext(), tidied(tidy) if tidy else contextlib.nullcontext():
        first = main and State.attached and not State.tied
        if first:
            State.tied = True
            prctl(PR_SET_PDEATHSIG, signal.SIGUSR1)
            if os.getppid() != State.parent:
                os.kill(os.getpid(), signal.SIGTERM)
        try:
            yield
        finally:
            if first:
                prctl(PR_SET_PDEATHSIG, 0)
                State.tied = False
