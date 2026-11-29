"""Run gdb_extract.py inside gdb and return its JSON result. The arguments go through a file, so their
size has no limit."""
import json
import os
import shutil
import subprocess
import tempfile

from . import die, keys

EXTRACT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'gdb_extract.py')


class GdbFailed(Exception):
    """gdb gave no result for a binary. The caller decides if this stops the command."""


def run(binary, args):
    if not shutil.which('gdb'):
        die('gdb not found in PATH')
    if not os.path.exists(binary):
        die(f'binary not found: {binary}')
    with tempfile.TemporaryDirectory() as td:
        argf, out = os.path.join(td, 'args.json'), os.path.join(td, 'out.json')
        with open(argf, 'w') as f:
            json.dump(args, f)
        p = subprocess.run(['gdb', '-batch', '-nx', '-q', '-x', EXTRACT, binary],
                           env=dict(os.environ, T2R_ARGS=argf, T2R_OUT=out), capture_output=True, text=True,
                           timeout=3600)
        if not os.path.exists(out):
            raise GdbFailed(f'gdb failed on {binary}:\n' + (p.stderr or p.stdout)[-3000:])
        with open(out) as f:
            return json.load(f)


def inventory(binary):
    """{"records", "live", "sources"}: see gdb_extract.py."""
    return run(binary, {'mode': 'inventory'})


def dump(binary, targets):
    """The records of targets with their values (see gdb_extract.py)."""
    return run(binary, {'mode': 'dump', 'targets': targets})


def parse_key(key):
    """Target of one KEY from the report: NAME, FILE:NAME, FILE:FUNCTION:NAME or FILE:LINE:NAME,
    optionally with @UNIT."""
    want = keys.parse(key)
    if want is None:
        die(f'bad --symbol "{key}". Use NAME, FILE:NAME, FILE:FUNCTION:NAME or FILE:LINE:NAME, optionally with @UNIT'
            ' (copy KEY from the detect report).')
    return want
