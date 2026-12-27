"""On the PYTHONPATH of a measured `kc`: notes in $KC_TIMES, as a line of JSON when it ends, its own CPU seconds and how long it waited for each kind of request."""
import atexit
import collections
import json
import os
import time

from kipy import client
import pynng

waits, count, asked = collections.Counter(), collections.Counter(), []
send, receive = client.KiCadClient.send, pynng.Req0.recv_msg


def named(self, command, response_type):
    asked.append(('' if '/agent-' in self._socket_path or '/api' in self._socket_path else 'copy:') + type(command).__name__)
    try:
        return send(self, command, response_type)
    finally:
        asked.pop()


def waited(self, *a, **kw):
    t = time.perf_counter()
    try:
        return receive(self, *a, **kw)
    finally:
        waits[asked[-1]] += time.perf_counter() - t
        count[asked[-1]] += 1


def told():
    with open(os.environ['KC_TIMES'], 'a') as f:
        f.write(json.dumps({'python': time.process_time(), 'waits': {k: [round(v, 4), count[k]] for k, v in waits.items()}}) + '\n')


client.KiCadClient.send, pynng.Req0.recv_msg = named, waited
atexit.register(told)
