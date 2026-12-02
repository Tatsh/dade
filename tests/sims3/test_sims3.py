from __future__ import annotations

from typing import TYPE_CHECKING
import struct

import pytest

from dade.common.exceptions import InvalidFormatError
from dade.main import main
from dade.sims3.package import Resource, read_package, read_sims3pack, resource_filename

if TYPE_CHECKING:
    from pathlib import Path

    from click.testing import CliRunner

_COMPRESSED = b'\x10\xfb\x00\x00\x03\xff' + b'abc'
_FIELDS = (0x0333406C, 7, 1)


def _package(flags: int = 0) -> bytes:
    entries = ((2, b'raw!', 0), (3, _COMPRESSED, 0xFFFF), (4, b'', 0xFFFE))
    body = bytearray()
    index = bytearray(struct.pack('<I', flags))
    index += b''.join(
        struct.pack('<I', value) for bit, value in enumerate(_FIELDS) if flags & (1 << bit))
    for low, data, compressed in entries:
        index += b''.join(
            struct.pack('<I', value) for bit, value in enumerate(_FIELDS) if not flags & (1 << bit))
        mem_size = 3 if compressed == 0xFFFF else len(data)
        index += struct.pack('<4I2H', low, 96 + len(body),
                             len(data) | 0x80000000, mem_size, compressed, 1)
        body += data
    header = struct.pack('<4sII24xI4xI16xI', b'DBPF', 2, 0, len(entries), len(index),
                         96 + len(body))
    return header.ljust(96, b'\0') + body + index


def _sims3pack(package: bytes) -> bytes:
    xml = (f'<Sims3Package><PackagedFile><Name>../evil.package</Name><Length>{len(package)}'
           '</Length><Offset>0</Offset></PackagedFile><PackagedFile><Name>t.png</Name>'
           f'<Length>2</Length><Offset>{len(package)}</Offset></PackagedFile>'
           '</Sims3Package>').encode() + bytes(8)
    return struct.pack('<I7sHI', 7, b'TS3Pack', 0x101, len(xml)) + xml + package + b'PN'


@pytest.mark.parametrize('flags', range(8))
def test_read_package(flags: int) -> None:
    resources = list(read_package(_package(flags)))
    assert [(r.type_, r.group, r.instance, r.data)
            for r in resources] == [(0x0333406C, 7, (1 << 32) | 2, b'raw!'),
                                    (0x0333406C, 7, (1 << 32) | 3, b'abc')]


@pytest.mark.parametrize('data', [
    b'', b'XXXX' + bytes(92),
    _package()[:100],
    _package().replace(_COMPRESSED, b'\x10\xfb\x00\x00\x03\x00\x00\x00\x00')
])
def test_read_package_invalid(data: bytes) -> None:
    with pytest.raises(InvalidFormatError):
        list(read_package(data))


@pytest.mark.parametrize(('type_', 'expected'),
                         [(0x2E75C764, '2E75C764_00000007_0000000100000002.png'),
                          (0x12345678, '12345678_00000007_0000000100000002.bin')])
def test_resource_filename(type_: int, expected: str) -> None:
    assert resource_filename(Resource(data=b'', group=7, instance=(1 << 32) | 2,
                                      type_=type_)) == expected


def test_read_sims3pack() -> None:
    manifest, files = read_sims3pack(_sims3pack(b'pkg'))
    assert manifest.startswith(b'<Sims3Package>')
    assert manifest.endswith(b'</Sims3Package>')
    assert [(f.name, f.data) for f in files] == [('../evil.package', b'pkg'), ('t.png', b'PN')]


@pytest.mark.parametrize('data', [
    b'', b'\x07\0\0\0TS4Pack\x01\x01\0\0\0\0', b'\x07\0\0\0TS3Pack\x01\x01\x03\0\0\0<a>',
    _sims3pack(b'pkg')[:-1],
    b'\x07\0\0\0TS3Pack\x01\x01\x2a\0\0\0<!DOCTYPE a [<!ENTITY e "x">]><a>&e;</a>'
])
def test_read_sims3pack_invalid(data: bytes) -> None:
    with pytest.raises(InvalidFormatError):
        read_sims3pack(data)


def test_extract(runner: CliRunner, tmp_path: Path) -> None:
    source = tmp_path / 'cc.Sims3Pack'
    source.write_bytes(_sims3pack(_package()))
    (tmp_path / 'loose.package').write_bytes(_package())
    out = tmp_path / 'out'
    result = runner.invoke(
        main, ['sims3', 'extract',
               str(source),
               str(tmp_path / 'loose.package'), '-o',
               str(out)])
    assert result.exit_code == 0, result.output
    assert (out / 'cc' / 'manifest.xml').exists()
    assert (out / 'cc' / 't.png').read_bytes() == b'PN'
    assert not (out / 'evil.package').exists()
    assert (out / 'cc' / 'evil.package').read_bytes() == _package()
    assert (out / 'cc' / 'evil' / '0333406C_00000007_0000000100000003.xml').read_bytes() == b'abc'
    assert (out / 'loose' / '0333406C_00000007_0000000100000002.xml').read_bytes() == b'raw!'


def test_extract_invalid(runner: CliRunner, tmp_path: Path) -> None:
    source = tmp_path / 'bad.Sims3Pack'
    source.write_bytes(b'nope')
    result = runner.invoke(main, ['sims3', 'extract', str(source), '-o', str(tmp_path)])
    assert result.exit_code == 1
    assert 'too short' in result.output
