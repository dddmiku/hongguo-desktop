"""Compile the tracked JNI adapter and pure-Java portable V5 signer."""
import re
import shutil
import struct
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / '_work/domestic-build'
WORK.mkdir(parents=True, exist_ok=True)

javac = shutil.which('javac')
if not javac:
    raise RuntimeError('A JDK with javac is required to build the signer')


def jdk_major(compiler):
    result = subprocess.run([compiler, '-version'], capture_output=True)
    output = (result.stdout + result.stderr).decode('utf-8', 'replace')
    match = re.search(r'javac\s+(\d+)(?:\.(\d+))?', output)
    if not match:
        raise RuntimeError('Cannot determine javac version')
    major = int(match.group(1))
    if major == 1 and match.group(2):
        major = int(match.group(2))
    return major


# Every build starts from an empty classes directory so stale or out-of-scope
# classes can never enter the shipped jar.
classes = WORK / 'classes'
if classes.exists():
    if classes.is_dir():
        shutil.rmtree(classes)
    else:
        classes.unlink()
classes.mkdir(parents=True)

major = jdk_major(javac)
release_flags = ['--release', '8'] if major >= 9 else ['-source', '8', '-target', '8']

# The independent registration leaf and test sources must never enter the
# production signer.
sources = sorted((ROOT / 'native/sign/src/com/hongguo/sign').rglob('*.java'))
if not sources:
    raise RuntimeError('Signer sources are missing')
command = ([javac, '-encoding', 'UTF-8'] + release_flags
           + ['-cp', str(ROOT / 'runtime/sign/unidbg-sign.jar'), '-d', str(classes)]
           + [str(path) for path in sources])
result = subprocess.run(command, capture_output=True)
if result.returncode:
    raise RuntimeError('Signer compilation failed: ' + result.stderr.decode('utf-8', 'replace'))

class_files = sorted(classes.rglob('*.class'))
if not class_files:
    raise RuntimeError('Signer compilation produced no classes')
for path in classes.rglob('*'):
    if path.is_file() and path.suffix != '.class':
        raise RuntimeError('Unexpected non-class build artifact: ' + path.name)
packaged = []
for file in class_files:
    relative = file.relative_to(classes).as_posix()
    if not relative.startswith('com/hongguo/sign/'):
        raise RuntimeError('Out-of-scope class in signer build: ' + relative)
    if relative.endswith('Test.class') or 'unidbg' in relative.lower():
        raise RuntimeError('Forbidden class in signer build: ' + relative)
    raw = file.read_bytes()
    if len(raw) < 8 or raw[:4] != b'\xca\xfe\xba\xbe' or struct.unpack('>H', raw[6:8])[0] != 52:
        raise RuntimeError('Signer class is not Java 8 bytecode: ' + relative)
    packaged.append((file, relative))

target = ROOT / 'runtime/sign/domestic-sign.jar'
with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
    for file, relative in packaged:
        # Fixed timestamps keep the shipped signer byte-reproducible from source.
        entry = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
        entry.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(entry, file.read_bytes())
print('Domestic signer compiled (%d classes, class version 52)' % len(packaged))
