"""Command-line interface for The Sims 3 extractor."""
from __future__ import annotations

from pathlib import Path
import logging

import bascom
import click

from dade.common.exceptions import InvalidFormatError

from .package import read_package, read_sims3pack, resource_filename

__all__ = ('sims3',)

log = logging.getLogger(__name__)

_CONTEXT_SETTINGS = {'help_option_names': ('-h', '--help')}

debug_option = bascom.debug_option({'dade.sims3': {}})
"""Attach ``-d/--debug`` to a command and route it through :py:func:`bascom.setup_logging`.

:meta hide-value:
"""


def _extract_package(data: bytes, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for resource in read_package(data):
        (output_dir / resource_filename(resource)).write_bytes(resource.data)
        count += 1
    log.debug('Wrote %d resources to `%s`.', count, output_dir)


def _extract_source(source: Path, target: Path) -> None:
    data = source.read_bytes()
    if source.suffix.lower() == '.package':
        _extract_package(data, target)
        return
    manifest, files = read_sims3pack(data)
    target.mkdir(parents=True, exist_ok=True)
    (target / 'manifest.xml').write_bytes(manifest)
    for packaged in files:
        path = target / Path(packaged.name).name
        path.write_bytes(packaged.data)
        if path.suffix.lower() == '.package':
            _extract_package(packaged.data, path.with_suffix(''))


@click.group(context_settings=_CONTEXT_SETTINGS)
def sims3() -> None:
    """Unpack The Sims 3 custom content and packages."""


@sims3.command(context_settings=_CONTEXT_SETTINGS)
@click.argument('sources',
                nargs=-1,
                required=True,
                type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option('-o',
              '--output-dir',
              default=Path(),
              type=click.Path(file_okay=False, path_type=Path),
              help='Directory to write to.')
@debug_option
def extract(sources: tuple[Path, ...], output_dir: Path) -> None:
    """
    Unpack Sims3Pack files and the resources of their packages.

    Each SOURCE is a .Sims3Pack or a .package. A Sims3Pack is written to a directory named after
    it, with its manifest, every file it stores, and a directory of resources for each package.
    """  # ruff: ignore[undocumented-raised-exception]
    for source in sources:
        try:
            _extract_source(source, output_dir / source.stem)
        except InvalidFormatError as e:
            click.echo(f'{source}: {e}', err=True)
            raise click.Abort from e
