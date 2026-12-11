"""Select studio-owned files from an operator-supplied media catalog."""

from difflib import SequenceMatcher
import json
import os
from pathlib import Path


def available():
    setting = os.getenv('CUTMARK_MEDIA_LIBRARY')
    return bool(setting and Path(setting).is_file())


def read():
    if not available():
        return []
    manifest = Path(os.environ['CUTMARK_MEDIA_LIBRARY']).resolve()
    try:
        catalog = json.loads(manifest.read_text(encoding='utf-8'))
        if not isinstance(catalog, list):
            raise ValueError
        entries = []
        for row in catalog:
            path = (manifest.parent / row['file']).resolve()
            if not path.is_relative_to(manifest.parent) or not path.is_file():
                continue
            if row.get('kind') in ('scene', 'track', 'intro') and row.get('cleared') is True:
                entries.append({**row, 'path': path, 'label': str(row.get('title') or path.name)[:100]})
        return entries
    except (OSError, ValueError, TypeError, KeyError):
        raise ValueError('Каталог материалов студии настроен некорректно.') from None


def for_character(entries, kind, character):
    normalized = character.strip().casefold()
    return [(row['path'], row['label']) for row in entries if row['kind'] == kind
            and normalized in {str(name).strip().casefold() for name in row.get('characters', [])}
            and row.get('clean') is True]


def tracks(entries, title, style):
    target = title.casefold()
    # An inspected independent recording can be used; a reference audio rip cannot.
    candidates = [row for row in entries if row['kind'] == 'track' and row.get('clean') is True]
    candidates.sort(key=lambda row: (
        SequenceMatcher(None, target, row['label'].casefold()).ratio() if target else 0,
        style in row.get('styles', []),
    ), reverse=True)
    return [(row['path'], row['label']) for row in candidates[:6]]
