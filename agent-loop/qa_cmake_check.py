#!/usr/bin/env python3
"""Source lists of a KiCad tree's qa/ CMakeLists.txt after a merge: entries twice in one file, and entries for files that
are not there.  Prints one line per finding, ends with 1 if there is any.  Upstream has some of both (other lists
in the same file, optional files): with BASE_TREE, such as the tree merged into, only those that BASE_TREE lacks.

    agent-loop/qa_cmake_check.py KICAD_TREE [BASE_TREE]
"""
import re
import sys
from pathlib import Path


def findings(tree):
    """(file, entry, what) -> line"""
    result = {}

    for cmake in sorted((tree / "qa").rglob("CMakeLists.txt")):
        name = str(cmake.relative_to(tree))
        seen = {}
        text = re.sub(r"#.*", "", cmake.read_text(errors="replace"))

        for lineno, line in enumerate(text.splitlines(), 1):
            for word in line.split():
                word = word.strip("()\"")

                if not re.fullmatch(r"[\w./-]+\.(cpp|c|h)", word):
                    continue

                if word in seen:
                    result[( name, word, f"twice (first at {seen[word]})" )] = lineno
                else:
                    seen[word] = lineno

                if not ( cmake.parent / word ).exists():
                    result[( name, word, "missing" )] = lineno

    return result


mine = findings(Path(sys.argv[1]))
base = findings(Path(sys.argv[2])) if len(sys.argv) > 2 else {}
base_keys = {( name, word, what.split(" (")[0] ) for name, word, what in base}
new = [key for key in mine if ( key[0], key[1], key[2].split(" (")[0] ) not in base_keys]

for name, word, what in new:
    print(f"{name}:{mine[( name, word, what )]}: {word} {what}")

sys.exit(1 if new else 0)
