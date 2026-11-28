"""Explicit assembled product profile. Source-only tests keep their own transport."""
import json
from .config import ROOT


def installed():
    try:
        value = json.loads((ROOT / 'product-build.json').read_text(encoding='utf-8'))
        return value.get('edition') == 'xiaofeiyu' and value.get('live_gateway') is True
    except (OSError, ValueError, AttributeError):
        return False
