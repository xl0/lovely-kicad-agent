"""On the PYTHONPATH of a measured `kc`: notes in $KC_TIMES, as a line of JSON when it ends, its own CPU seconds and how long it waited for each kind of request.
$KC_REQUESTS: a line for each request, [name, when it was sent, when answered]."""
import atexit
import collections
import json
import os
import threading
import time

from kipy import client
import pynng

waits, count, asked = collections.Counter(), collections.Counter(), collections.defaultdict(list)  # by thread: one tells KiCad now and then what the command does
send, receive = client.KiCadClient.send, pynng.Req0.recv_msg


def named(self, command, response_type):
    asked[threading.get_ident()].append(('' if '/agent-' in self._socket_path or '/api' in self._socket_path else 'copy:') + type(command).__name__ + (' + fill' if getattr(command, 'refill_zones', False) else ''))
    try:
        return send(self, command, response_type)
    finally:
        asked[threading.get_ident()].pop()


def waited(self, *a, **kw):
    t, name = time.perf_counter(), asked[threading.get_ident()][-1]
    try:
        return receive(self, *a, **kw)
    finally:
        waits[name] += time.perf_counter() - t
        count[name] += 1
        if 'KC_REQUESTS' in os.environ:
            with open(os.environ['KC_REQUESTS'], 'a') as f:
                f.write(json.dumps([name, time.time() - time.perf_counter() + t, time.time()]) + '\n')


def told():
    with open(os.environ['KC_TIMES'], 'a') as f:
        f.write(json.dumps({'python': time.process_time(), 'waits': {k: [round(v, 4), count[k]] for k, v in waits.items()}}) + '\n')


client.KiCadClient.send, pynng.Req0.recv_msg = named, waited
atexit.register(told)
