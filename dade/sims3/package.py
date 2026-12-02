"""
Readers for ``.Sims3Pack`` containers and the DBPF 2.0 ``.package`` files they include.

A Sims3Pack opens with a length-prefixed ``TS3Pack`` magic, a version, and an XML manifest. Each
``PackagedFile`` element of the manifest records a file's name, length, and offset, the offset
counted from the end of the manifest.

A package is DBPF 2.0. The index opens with a flags word, and each set bit (type, group, high half
of the instance) moves the matching field out of the entries into a single value after the flags. A
resource whose ``compressed`` field is ``0xFFFF`` is RefPack-compressed.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple
import struct

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import ParseError, fromstring

from dade.common.exceptions import InvalidFormatError
from dade.monopoly08.refpack import decompress

if TYPE_CHECKING:
    from collections.abc import Iterator

__all__ = ('PackagedFile', 'Resource', 'read_package', 'read_sims3pack', 'resource_filename')

_DBPF_HEADER = struct.Struct('<4sII24xI4xI16xI')
_DBPF_HEADER_SIZE = 96
_DBPF_VERSION = 2
_DELETED = 0xFFFE
_EXTENSIONS = {
    0x00B2D882: '.dds',
    0x0333406C: '.xml',
    0x2E75C764: '.png',
    0x2E75C765: '.png',
    0x2E75C766: '.png',
    0x2E75C767: '.png',
}
"""File name suffixes for resource types whose payload is a common format.

:meta hide-value:
"""
_REFPACK = 0xFFFF
_SIMS3PACK_HEADER = struct.Struct('<I7sHI')
_SIMS3PACK_MAGIC = b'TS3Pack'


class PackagedFile(NamedTuple):
    """A file stored in a Sims3Pack."""

    data: bytes
    """Contents of the file."""
    name: str
    """File name recorded by the manifest."""


class Resource(NamedTuple):
    """A resource of a DBPF package, decompressed."""

    data: bytes
    """Contents of the resource."""
    group: int
    """Resource group."""
    instance: int
    """64-bit resource instance."""
    type_: int
    """Resource type."""


def read_sims3pack(data: bytes) -> tuple[bytes, list[PackagedFile]]:
    """
    Split a Sims3Pack into its manifest and its files.

    Parameters
    ----------
    data : bytes
        Contents of the ``.Sims3Pack`` file.

    Returns
    -------
    tuple[bytes, list[PackagedFile]]
        The XML manifest and every file it lists.

    Raises
    ------
    InvalidFormatError
        If the data is too short for the header, the magic is wrong, the manifest is not valid
        XML, or a file lies outside the data.
    """
    if len(data) < _SIMS3PACK_HEADER.size:
        msg = 'File is too short for a Sims3Pack header.'
        raise InvalidFormatError(msg)
    magic_len, magic, _, xml_len = _SIMS3PACK_HEADER.unpack_from(data)
    if magic_len != len(_SIMS3PACK_MAGIC) or magic != _SIMS3PACK_MAGIC:
        msg = 'Not a Sims3Pack.'
        raise InvalidFormatError(msg)
    xml_end = _SIMS3PACK_HEADER.size + xml_len
    manifest = data[_SIMS3PACK_HEADER.size:xml_end].rstrip(b'\0')
    try:
        root = fromstring(manifest)
    except (DefusedXmlException, ParseError) as e:
        msg = 'The Sims3Pack manifest is not valid XML.'
        raise InvalidFormatError(msg) from e
    files = []
    for element in root.iter('PackagedFile'):
        offset = xml_end + int(element.findtext('Offset', '0'))
        length = int(element.findtext('Length', '0'))
        if offset + length > len(data):
            msg = f'Packaged file at {offset} with length {length} is truncated.'
            raise InvalidFormatError(msg)
        files.append(
            PackagedFile(data=data[offset:offset + length],
                         name=element.findtext('Name', f'{offset:08X}.bin')))
    return manifest, files


def read_package(data: bytes) -> Iterator[Resource]:
    """
    Read every resource of a DBPF 2.0 package.

    Deleted entries are skipped.

    Parameters
    ----------
    data : bytes
        Contents of the ``.package`` file.

    Yields
    ------
    Resource
        Each resource, decompressed.

    Raises
    ------
    InvalidFormatError
        If the header or the index is malformed, or a resource is not valid RefPack.
    """
    if len(data) < _DBPF_HEADER_SIZE:
        msg = 'File is too short for a DBPF header.'
        raise InvalidFormatError(msg)
    magic, major, _, count, _, index_offset = _DBPF_HEADER.unpack_from(data)
    if magic != b'DBPF' or major != _DBPF_VERSION:
        msg = f'Not a DBPF 2.0 package (magic {magic!r}, version {major}).'
        raise InvalidFormatError(msg)
    flags = int.from_bytes(data[index_offset:index_offset + 4], 'little')
    constant_count = (flags & 7).bit_count()
    entry = struct.Struct(f'<{3 - constant_count}I4IH2x')
    start = index_offset + 4 + 4 * constant_count
    index = data[start:start + count * entry.size]
    if len(index) != count * entry.size:
        msg = 'The DBPF index is truncated.'
        raise InvalidFormatError(msg)
    constants = iter(struct.unpack_from(f'<{constant_count}I', data, index_offset + 4))
    template = tuple(next(constants) if flags & (1 << bit) else None for bit in range(3))
    for *varying, instance_low, offset, file_size, _, compressed in entry.iter_unpack(index):
        if compressed == _DELETED:
            continue
        values = iter(varying)
        type_, group, instance_high = (next(values) if c is None else c for c in template)
        raw = data[offset:offset + (file_size & 0x7FFFFFFF)]
        yield Resource(data=_decompress(raw, offset) if compressed == _REFPACK else raw,
                       group=group,
                       instance=(instance_high << 32) | instance_low,
                       type_=type_)


def _decompress(raw: bytes, offset: int) -> bytes:
    try:
        return decompress(raw)[0]
    except (IndexError, ValueError) as e:
        msg = f'Resource at {offset} is not valid RefPack.'
        raise InvalidFormatError(msg) from e


def resource_filename(resource: Resource) -> str:
    """
    Build the file name a resource is written under.

    Parameters
    ----------
    resource : Resource
        The resource.

    Returns
    -------
    str
        ``TTTTTTTT_GGGGGGGG_IIIIIIIIIIIIIIII`` in hexadecimal, with a suffix for known types.
    """
    suffix = _EXTENSIONS.get(resource.type_, '.bin')
    return f'{resource.type_:08X}_{resource.group:08X}_{resource.instance:016X}{suffix}'
