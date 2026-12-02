"""Shared vendor/model adapter for the product process.

The authoritative preset and capability data lives in the controller folder so
the CLI, the managed chat and every background task resolve the same vendor and
model. This module only bridges that folder onto the import path; it never
duplicates the capability table.
"""
import sys

from .config import ROOT


def modules():
    folder = ROOT / 'controller'
    if not folder.is_dir():
        folder = ROOT.parent / 'controller'
    path = str(folder)
    if path not in sys.path:
        sys.path.insert(0, path)
    import provider_profiles
    import model_client
    return provider_profiles, model_client


def connection(values=None, purpose='chat', require_key=False):
    provider_profiles, _ = modules()
    from .config import settings
    return provider_profiles.resolve(values if isinstance(values, dict) else settings(),
                                     purpose=purpose, require_key=require_key)


def profile_status(values=None):
    provider_profiles, _ = modules()
    from .config import settings
    return provider_profiles.profile_status(values if isinstance(values, dict) else settings())


def presets():
    provider_profiles, _ = modules()
    return provider_profiles.presets()


def capabilities(profile, model):
    provider_profiles, _ = modules()
    return provider_profiles.capabilities(profile, model)


def build_body(connection_value, messages, **kwargs):
    _, model_client = modules()
    return model_client.build_body(connection_value, messages, **kwargs)


def parse_completion(body):
    _, model_client = modules()
    return model_client.parse_completion(body)


def usage_fields(usage):
    _, model_client = modules()
    return model_client.usage_fields(usage)


def chat_url(base):
    provider_profiles, _ = modules()
    return provider_profiles.chat_url(base)


def auth_headers(connection_value, key=None):
    provider_profiles, _ = modules()
    return provider_profiles.auth_headers(connection_value, key=key)


def persona_core():
    modules()
    import persona_core
    return persona_core


def output_budget(connection_value, requested):
    """Reasoning models need room for thought plus the visible answer."""
    caps = (connection_value or {}).get('capabilities') or {}
    requested = int(requested or 0)
    if caps.get('thinking') == 'forced' or caps.get('default_thinking'):
        return max(requested, 2048)
    return requested
