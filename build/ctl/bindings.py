#!/usr/bin/env python3
"""The Python bindings that fit one KiCad: `kipy` of kicad-python, with the messages of that KiCad's source tree.

  bindings.py KICAD_TREE KICAD_PYTHON OUT     writes OUT/kipy

Needs protoc and nothing else. kicad-python's own generator (tools/generate_protos.py) also wants protoletariat, for relative
imports, and mypy-protobuf, for type stubs. Here the imports are rewritten below, and there are no stubs.
OUT/kipy is replaced in one go: who is importing it has the old one or the new one."""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

tree, bindings, out = (Path(a).resolve() for a in sys.argv[1:])
sys.path.insert(0, str(bindings))
sys.dont_write_bytecode = True
from tools.generate_protos import collect_proto_sources, verify_generated_imports  # noqa: E402
from tools.kicad_version import resolve_kicad_api_version  # noqa: E402

out.mkdir(parents=True, exist_ok=True)
new = Path(tempfile.mkdtemp(prefix='.new-', dir=out))
new.chmod(0o755)
# Generated ones that may lie there are of another KiCad
shutil.copytree(bindings / 'kipy', new / 'kipy', ignore=shutil.ignore_patterns('*_pb2.py', '*_pb2.pyi', '__pycache__', 'kicad_api_version.py'))
proto, source = new / 'kipy/proto', tree / 'api/proto'
subprocess.run(['protoc', f'--proto_path={source}', f'--python_out={proto}', '--experimental_allow_proto3_optional',
                *collect_proto_sources(str(source))], check=True)
packages = '|'.join(sorted(d.name for d in source.iterdir() if d.is_dir()))
for module in proto.rglob('*_pb2.py'):
    dots = '.' * len(module.relative_to(proto).parts)
    text = module.read_text()
    module.write_text(re.sub(rf'^from ((?:{packages})[\w.]*) import', rf'from {dots}\1 import', text, flags=re.M))
verify_generated_imports(proto)
(new / 'kipy/kicad_api_version.py').write_text(f'KICAD_API_VERSION = "{resolve_kicad_api_version(tree)}"\n')

if (out / 'kipy').exists():
    os.rename(out / 'kipy', new / 'old')
os.rename(new / 'kipy', out / 'kipy')
shutil.rmtree(new)
print(f'bindings: {sum(1 for _ in (out / "kipy/proto").rglob("*_pb2.py"))} message files')
