"""Rebuild the packaged lexical index from the pinned source archive (no import)."""
from collections import defaultdict
import hashlib
from pathlib import Path
import sys
import tarfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

# https://pypi.org/project/jieba/0.42.1/  See jieba-LICENSE.txt in the package.
SHA = "055ca12f62674fafed09427f176506079bc135638a14e23e25be909131928db2"


def build(path):
    if hashlib.sha256(path.read_bytes()).hexdigest() != SHA:
        raise ValueError("unexpected jieba source")
    with tarfile.open(path) as archive:
        rows = archive.extractfile("jieba-0.42.1/jieba/dict.txt").read().decode().splitlines()
    lex = defaultdict(list)
    for row in rows:
        word, freq, pos = row.split()
        lex[ord(word[0]) % 1024].append(row)
    target = Path(__file__).resolve().parents[1] / "src/intent_translator_mcp/zh_words.zip"
    with ZipFile(target, "w") as output:
        for k, group in sorted(lex.items()):
            output.writestr(ZipInfo(str(k)), "\n".join(group), compress_type=ZIP_DEFLATED)
    print(len(rows), sum(int(x.split()[1]) for x in rows), max(len(x.split()[0]) for x in rows))
    print(hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    build(Path(sys.argv[1]))
