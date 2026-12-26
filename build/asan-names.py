#!/usr/bin/python3
"""asan-names.py <name> <report>: a report of dist/<name>-asan with functions and lines, by the debug info on the build host.
Frames of the system's, GTK's and wx's libraries are left out."""
import os
import re
import subprocess
import sys

FRAME = re.compile(r'(#\d+) 0x\w+ .*\((\S+/lib/|\S+/bin/)(?:\.\./lib/)?(_\w+\.kiface|kicad|libkigal\S*|libki\S*)\+(0x\w+)\)')
name, report = sys.argv[1:]
lines = open(report).read().splitlines()
wanted = {}  # file: its addresses
for line in lines:
    if m := FRAME.search(line):
        wanted.setdefault(m[3], {})[m[4]] = None
# build.sh puts the command between single quotes
command = '; '.join(f'f=$(find . -name "{file}" -type f | head -1); echo "FILE {file}"; gdb -q -batch {" ".join(f"""-ex "info line *{a}" """ for a in addresses)} $f 2>&1 | grep address | c++filt'
                    for file, addresses in wanted.items())
told = subprocess.run([f'{os.path.dirname(os.path.abspath(__file__))}/build.sh', '--asan', '--shell', name, command],
                      stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True).stdout
for part in told.split('FILE ')[1:]:
    file, *answers = part.splitlines()
    assert len(answers) == len(wanted[file]), part
    for address, answer in zip(wanted[file], answers):
        place = re.search(r'[Ll]ine (\d+) of "(?:\.\./src/)?([^"]+)"', answer)
        function = re.search(r'<(.+?)(?:\+\d+)?>(?: and ends| but| \.|\.|$)', answer)
        wanted[file][address] = f'{function[1] if function else "?"}  {place[2] + ":" + place[1] if place else ""}'
for line in lines:
    if m := FRAME.search(line):
        print(f'    {m[1]} {wanted[m[3]][m[4]]}')
    elif line.startswith('SUMMARY'):
        break
    elif not re.match(r'\s+#', line):
        print(line)
