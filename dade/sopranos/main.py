"""Command-line entry points for The Sopranos: Road to Respect asset tools."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING
import functools
import re
import struct

import bascom
import click

from dade.common.exceptions import InvalidFormatError

from .archive import is_disc_image, iter_disc_archives, iter_entries, read_directory
from .audio import convert_bank, convert_stream, convert_voice
from .gltf import write_glb, write_prop_glb, write_skinned_glbs
from .level import extract as extract_level
from .model import write_model
from .olv import Placement, read_placements
from .skeleton import read_clips, read_skeletons
from .texture import convert as convert_texture, convert_geometry

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from .typing import Clip, Skeleton

__all__ = ('archive_directory', 'iter_sources', 'sopranos')

_CONTEXT_SETTINGS = {'help_option_names': ('-h', '--help')}
_ARCHIVE_SUFFIX = '.fs'
_COOKER_SUFFIX = '_p'
_LEVEL_DIRECTORY = re.compile(r'p_.(.+?)(?:_hub)?', re.IGNORECASE)

debug_option = bascom.debug_option({'dade.common': {}, 'dade.sopranos': {}})
"""Attach ``-d/--debug`` to a command and route it through :py:func:`bascom.setup_logging`.

:meta hide-value:
"""


def _prop_libraries(path: Path) -> tuple[tuple[bytes, ...], tuple[Placement, ...]]:
    """
    Find the prop libraries and placements belonging to a geometry file's level.

    A level is split across sibling directories. The ``p_c`` one stores the objects every part of
    the level shares along with the placements for all of them, and the others store variants of the
    geometry, each covering the whole level and including the slice of the cast it needs. A geometry
    file is therefore matched to its level by name, allowing for the ``_hub`` suffix the variants
    take, and then offered its matching library first, the shared one next, and the remaining ones
    last, letting every placed object be drawn wherever its geometry happens to live.

    Parameters
    ----------
    path : Path
        The geometry file being converted.

    Returns
    -------
    tuple[tuple[bytes, ...], tuple[Placement, ...]]
        The libraries' bytes and the placements, both empty when the level records none.
    """
    cooked = path.parent.parent
    for shared in sorted((p for p in cooked.glob('p_c*') if p.is_dir()),
                         key=lambda p: len(p.name),
                         reverse=True):
        level = shared.name[3:]
        if not (path.stem.lower().endswith((level, f'{level}_hub'))):
            continue
        objects = next((p for p in shared.iterdir() if p.suffix.upper() == '.OLV'), None)
        if objects is None:
            continue
        ordered = [
            path.parent, shared,
            *(p for p in sorted(cooked.iterdir()) if p.is_dir() and p.name.endswith(
                (level, f'{level}_hub')) and p not in {path.parent, shared})
        ]
        libraries = tuple(found.read_bytes() for directory in ordered
                          if (found := next((p for p in directory.iterdir()
                                             if p.suffix.upper() == '.SGP2'), None)) is not None)
        return libraries, read_placements(objects.read_bytes())
    return (), ()


@functools.cache
def _skeleton_file(path: Path) -> tuple[Skeleton, ...]:
    """
    Read one ``.SKL2`` file, once however many libraries need it.

    Parameters
    ----------
    path : Path
        The file.

    Returns
    -------
    tuple[Skeleton, ...]
        Its skeletons.
    """
    return read_skeletons(path.read_bytes())


def _rigs(path: Path) -> tuple[tuple[Skeleton, ...], tuple[Clip, ...]]:
    """
    Find the skeletons and clips a ``.SGP2`` library's objects may use.

    A level's directories share a name once the ``p_`` prefix, the one-character variant tag after
    it, and any ``_hub`` suffix are removed, ``p_0satriales_hub`` and ``p_csatriales`` both being
    ``satriales``. The clips are those of every ``.SAM2`` of the level, the first of each name
    winning. The skeletons are those of the library's directory first, then the rest of the
    level, then every other directory beside them, a few objects being skinned to a skeleton only
    another level ships. A library outside a level directory is offered its directory only.

    Parameters
    ----------
    path : Path
        The library.

    Returns
    -------
    tuple[tuple[Skeleton, ...], tuple[Clip, ...]]
        The skeletons, the preferred ones first, and the clips.
    """
    directory = path.parent

    def level(candidate: Path) -> str | None:
        return found[1].lower() if (found := _LEVEL_DIRECTORY.fullmatch(candidate.name)) else None

    if (own := level(directory)) is None:
        others = []
    else:
        others = sorted(p for p in directory.parent.iterdir() if p.is_dir() and p != directory)
    levels = [directory, *(p for p in others if level(p) == own)]
    skeletons = tuple(skeleton for candidate in (*levels, *(p for p in others if p not in levels))
                      for file in sorted(candidate.iterdir()) if file.suffix.lower() == '.skl2'
                      for skeleton in _skeleton_file(file))
    clips: dict[int, Clip] = {}
    for candidate in levels:
        for file in sorted(candidate.iterdir()):
            if file.suffix.lower() == '.sam2':
                for clip in read_clips(file.read_bytes()):
                    clips.setdefault(clip.name_hash, clip)
    return skeletons, tuple(clips.values())


def _expand_level(path: Path) -> int:
    """
    Split one ``.LVL`` container into the directory beside it.

    Parameters
    ----------
    path : Path
        The container.

    Returns
    -------
    int
        The number of sub-assets written.
    """
    return len(extract_level(path, path.with_suffix('')))


def _convert_asset(path: Path) -> int:
    """
    Convert one extracted asset, if it is a kind that is recognised.

    Parameters
    ----------
    path : Path
        The file to convert.

    Returns
    -------
    int
        The number of files written, zero for anything not recognised.
    """
    written = 0
    match path.suffix.lower():
        case '.tex2':
            written += len(convert_texture(path, path.parent))
        case '.egp2':
            written += len(convert_geometry(path, path.parent / f'{path.stem}_textures'))
            written += len(write_model(path, path.parent))
            libraries, placements = _prop_libraries(path)
            written += len(write_glb(path, path.parent, libraries=libraries, placements=placements))
        case '.sgp2':
            written += len(convert_geometry(path, path.parent / f'{path.stem}_textures'))
            written += len(write_skinned_glbs(path, path.parent, *_rigs(path)))
        case '.msh' if (body := path.with_suffix('.msb')).is_file():
            written += len(convert_bank(path, body, path.parent))
        case '.mih' if (body := path.with_suffix('.mib')).is_file():
            written += bool(convert_stream(path, body, path.with_suffix('.wav')))
        case '.vo2':
            written += bool(convert_voice(path, path.with_suffix('.wav')))
    return written


def _guarded(convert: Callable[[Path], int], path: Path, *, ignore_failures: bool) -> int:
    """
    Run one conversion, optionally surviving its failure.

    Parameters
    ----------
    convert : Callable[[Path], int]
        The conversion to run.
    path : Path
        The file to convert.
    ignore_failures : bool
        Log and skip a failure instead of letting it out.

    Returns
    -------
    int
        The number of files written, zero when the conversion failed and was skipped.

    Raises
    ------
    InvalidFormatError
        If the conversion fails and *ignore_failures* is not set.
    OSError
        If the file cannot be read or the output cannot be written, and *ignore_failures* is not
        set.
    struct.error
        If the file ends in the middle of a record, and *ignore_failures* is not set.
    ValueError
        If the file's contents do not make sense, and *ignore_failures* is not set.
    """
    try:
        return convert(path)
    except (InvalidFormatError, OSError, struct.error, ValueError) as e:
        if not ignore_failures:
            raise
        click.echo(f'Skipping {path}: {e}', err=True)
        return 0


def _convert_audio(path: Path, output_dir: Path) -> int:
    """
    Convert one sound bank or music stream to WAV.

    Parameters
    ----------
    path : Path
        The ``.MSH`` or ``.MIH`` header.
    output_dir : Path
        Where the WAV files go.

    Returns
    -------
    int
        The number of files written.

    Raises
    ------
    click.ClickException
        If the file is neither a ``.MSH`` nor a ``.MIH``.
    """
    match path.suffix.lower():
        case '.msh':
            return len(convert_bank(path, path.with_suffix('.msb'), output_dir))
        case '.mih':
            convert_stream(path, path.with_suffix('.mib'), output_dir / f'{path.stem}.wav')
            return 1
        case _:
            msg = f'`{path.name}` is not a .MSH or .MIH file.'
            raise click.ClickException(msg)


def _convert_extracted(root: Path, *, ignore_failures: bool) -> int:
    """
    Convert every recognised asset already extracted under *root*.

    Parameters
    ----------
    root : Path
        Directory with the extracted archive tree.
    ignore_failures : bool
        Log and skip a conversion failure instead of stopping.

    Returns
    -------
    int
        The number of files written.
    """
    # Levels are expanded first, letting the textures inside them be converted by the same pass.
    written = sum(
        _guarded(_expand_level, path, ignore_failures=ignore_failures)
        for path in sorted(root.rglob('*.lvl')))
    return written + sum(
        _guarded(_convert_asset, path, ignore_failures=ignore_failures)
        for path in sorted(root.rglob('*')))


@click.group(context_settings=_CONTEXT_SETTINGS)
def sopranos() -> None:
    """Asset tools for The Sopranos: Road to Respect (PS2)."""


@sopranos.command(name='list')
@click.argument('archive', type=click.Path(dir_okay=False, exists=True, path_type=Path))
@debug_option
def list_(archive: Path) -> None:
    """List the contents of a .FS archive."""  # ruff: ignore[undocumented-raised-exception]
    try:
        entries = read_directory(archive)
    except InvalidFormatError as e:
        raise click.ClickException(str(e)) from e
    for entry in entries:
        click.echo(f'{entry.size:>12}  {entry.offset:>12}  {entry.name}')
    click.echo(f'{len(entries)} file(s).')


def archive_directory(name: str) -> str:
    """
    Give the directory an archive's contents belong in.

    Every archive the cooker writes takes a ``_P`` tag, ``DATA_P.FS`` and so on. It is not a region
    code, the NTSC-U disc ``SLUS-21388`` using it as well, and it establishes nothing about what is
    inside. It is therefore dropped, and ``DATA_P.FS`` unpacks into ``data``. An archive without the
    tag retains its whole stem.

    Parameters
    ----------
    name : str
        The archive's file name.

    Returns
    -------
    str
        A directory name.
    """
    stem = Path(name).stem.lower()
    return stem.removesuffix(_COOKER_SUFFIX)


def iter_sources(paths: Iterable[Path]) -> Iterator[tuple[Path, str, int, int | None]]:
    """
    Expand what the user named into the archives to read.

    A path may be a disc image, in which case every ``.FS`` on it is read in place without being
    copied out first; a directory, searched for archives however they happen to be cased;
    or an archive itself.

    Parameters
    ----------
    paths : Iterable[Path]
        What the user named.

    Yields
    ------
    tuple[Path, str, int, int | None]
        The file to read from, the archive's name, and the byte offset and length of the archive
        within that file.
    """
    for path in paths:
        if path.is_dir():
            found = sorted(child for child in path.rglob('*')
                           if child.is_file() and child.suffix.lower() == _ARCHIVE_SUFFIX)
            for child in found:
                yield child, child.name, 0, None
        elif is_disc_image(path):
            for name, base, length in iter_disc_archives(path):
                yield path, name, base, length
        else:
            yield path, path.name, 0, None


@sopranos.command()
@click.argument('sources', nargs=-1, required=True, type=click.Path(exists=True, path_type=Path))
@debug_option
@click.option('-o',
              '--output-dir',
              type=click.Path(file_okay=False, path_type=Path),
              default=Path(),
              help='Output directory (created if missing).')
@click.option('--convert', is_flag=True, help='Also convert textures and audio after extracting.')
@click.option('--ignore-failures',
              is_flag=True,
              help='Log and skip a conversion failure instead of stopping.')
def unpack(sources: tuple[Path, ...],
           *,
           output_dir: Path,
           convert: bool = False,
           ignore_failures: bool = False) -> None:
    """
    Extract everything from a disc image, a directory of archives, or the archives themselves.

    Each archive lands in a directory titled after it, and unpacking a disc image gives the whole
    game in one command.
    """  # ruff: ignore[undocumented-raised-exception]
    found = list(iter_sources(sources))
    if not found:
        msg = 'Nothing to unpack: no .FS archives were found.'
        raise click.ClickException(msg)
    count = 0
    try:
        for container, name, base, length in found:
            target = output_dir / archive_directory(name)
            for entry, data in iter_entries(container, base, length):
                destination = target / entry.name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(data)
                count += 1
    except InvalidFormatError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f'Extracted {count} file(s) to {output_dir}.')
    if convert:
        click.echo(f'Converted {_convert_extracted(output_dir, ignore_failures=ignore_failures)} '
                   f'file(s).')


@sopranos.command()
@click.argument('files', nargs=-1, type=click.Path(dir_okay=False, exists=True, path_type=Path))
@debug_option
@click.option('-o',
              '--output-dir',
              type=click.Path(file_okay=False, path_type=Path),
              default=None,
              help='Output directory (defaults to a directory beside each input).')
def level(files: tuple[Path, ...], *, output_dir: Path | None = None) -> None:
    """Split .LVL containers into their cooked sub-assets."""  # ruff: ignore[undocumented-raised-exception]
    for path in files:
        try:
            written = extract_level(path, output_dir or path.with_suffix(''))
        except InvalidFormatError as e:
            raise click.ClickException(str(e)) from e
        click.echo(f'{path}: {len(written)} sub-asset(s).')


@sopranos.command()
@click.argument('files', nargs=-1, type=click.Path(dir_okay=False, exists=True, path_type=Path))
@debug_option
@click.option('-o',
              '--output-dir',
              type=click.Path(file_okay=False, path_type=Path),
              default=None,
              help='Output directory (defaults to beside each input).')
def texture(files: tuple[Path, ...], *, output_dir: Path | None = None) -> None:
    """Convert .TEX2 texture banks to PNG."""  # ruff: ignore[undocumented-raised-exception]
    for path in files:
        try:
            written = convert_texture(path, output_dir or path.parent)
        except InvalidFormatError as e:
            raise click.ClickException(str(e)) from e
        click.echo(f'{path}: {len(written)} image(s).')


@sopranos.command()
@click.argument('files', nargs=-1, type=click.Path(dir_okay=False, exists=True, path_type=Path))
@debug_option
@click.option('-o',
              '--output-dir',
              type=click.Path(file_okay=False, path_type=Path),
              default=None,
              help='Output directory (defaults to beside each input).')
def mesh(files: tuple[Path, ...], *, output_dir: Path | None = None) -> None:
    """Convert .SGP2 or .EGP2 geometry to Wavefront OBJ and MTL."""
    for path in files:
        written = write_model(path, output_dir or path.parent)
        click.echo(f'{path}: {len(written)} file(s).')


@sopranos.command()
@click.argument('files', nargs=-1, type=click.Path(dir_okay=False, exists=True, path_type=Path))
@debug_option
@click.option('-o',
              '--output-dir',
              type=click.Path(file_okay=False, path_type=Path),
              default=None,
              help='Output directory (defaults to beside each input).')
def gltf(files: tuple[Path, ...], *, output_dir: Path | None = None) -> None:
    """Convert .EGP2 level geometry or .SGP2 prop libraries to binary glTF."""
    for path in files:
        target = output_dir or path.parent
        if path.suffix.lower() == '.sgp2':
            written = (*write_prop_glb(path, target),
                       *write_skinned_glbs(path, target, *_rigs(path)))
        else:
            written = write_glb(path, target)
        click.echo(f'{path}: {len(written)} file(s).')


@sopranos.command()
@click.argument('headers', nargs=-1, type=click.Path(dir_okay=False, exists=True, path_type=Path))
@debug_option
@click.option('-o',
              '--output-dir',
              type=click.Path(file_okay=False, path_type=Path),
              default=None,
              help='Output directory (defaults to beside each input).')
def audio(headers: tuple[Path, ...], *, output_dir: Path | None = None) -> None:
    """Convert .MSH sound banks or .MIH music streams to WAV."""  # ruff: ignore[undocumented-raised-exception]
    for path in headers:
        target = output_dir or path.parent
        try:
            written = _convert_audio(path, target)
        except (InvalidFormatError, FileNotFoundError) as e:
            raise click.ClickException(str(e)) from e
        click.echo(f'{path}: {written} file(s).')
