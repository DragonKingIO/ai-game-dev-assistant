"""Pick a compatible Python (>= 3.12) before the skill imports anything else.

This file intentionally stays parseable by old interpreters (for example the
macOS Xcode Python 3.9.6 behind /usr/bin/python3). It only runs long enough to
re-exec the same command, with the same arguments, under a supported Python.
It never installs software, never uses the network and never edits files.
"""
import glob
import json
import os
import shutil
import subprocess
import sys

MINIMUM = (3, 12)
OVERRIDE = 'STUDIO_PYTHON'
MARKER = 'STUDIO_PYGUARD_FROM'
NAMES = ('python3.14', 'python3.13', 'python3.12')


def probe(path):
    try:
        out = subprocess.run([path, '-c', 'import sys;print(sys.version_info[0], sys.version_info[1])'],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, universal_newlines=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode:
        return None
    try:
        return tuple(int(x) for x in out.stdout.split())
    except ValueError:
        return None


def candidates():
    home = os.path.expanduser('~')
    found = []
    if os.environ.get(OVERRIDE):
        found.append(os.environ[OVERRIDE])
    # The official Colab CLI tool environment already carries the provider client used by owner commands.
    found.append(os.path.join(home, '.local/share/uv/tools/google-colab-cli/bin/python3'))
    for name in NAMES:
        path = shutil.which(name)
        if path:
            found.append(path)
    for prefix in ('/opt/homebrew/bin', '/usr/local/bin', os.path.join(home, '.local/bin')):
        for name in NAMES:
            found.append(os.path.join(prefix, name))
    found.extend(sorted(glob.glob(os.path.join(home, '.local/share/uv/python/cpython-3.1[2-9]*/bin/python3')), reverse=True))
    path = shutil.which('python3')
    if path:
        found.append(path)
    unique, seen = [], set()
    for item in found:
        real = os.path.realpath(item)
        if real in seen or not os.path.isfile(real) or not os.access(real, os.X_OK):
            continue
        seen.add(real)
        unique.append(item)
    return unique


def select():
    for path in candidates():
        version = probe(path)
        if version and version >= MINIMUM:
            return path, version
    return None, None


def fail(reason):
    sys.stderr.write(json.dumps({
        'error': 'compatible_python_not_found',
        'reason': reason,
        'current': '%d.%d.%d' % sys.version_info[:3],
        'required': '>=%d.%d' % MINIMUM,
        'override': 'set %s to the path of a Python %d.%d+ executable' % ((OVERRIDE,) + MINIMUM),
        'install_hint': ['brew install python@3.13', 'uv python install 3.12'],
        'compute_units_requested': 0,
    }, ensure_ascii=False) + '\n')
    sys.exit(3)


def ensure():
    if sys.version_info[:2] >= MINIMUM:
        return
    if os.environ.get(MARKER) == sys.executable:
        fail('re-exec loop: selected interpreter reports Python %d.%d' % sys.version_info[:2])
    if not os.path.isfile(sys.argv[0]):
        return  # imported or run via -m/-c: leave the host interpreter alone
    path, _ = select()
    if not path:
        fail('no Python %d.%d or newer was found on this computer' % MINIMUM)
    env = dict(os.environ)
    env[MARKER] = sys.executable
    flags = ['-B'] if sys.dont_write_bytecode else []
    os.execve(path, [path] + flags + [os.path.abspath(sys.argv[0])] + sys.argv[1:], env)
