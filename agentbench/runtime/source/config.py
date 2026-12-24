"""Explicit opt-in to Git acquisition; existing units remain bundled."""
from dataclasses import dataclass
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class GitSource:
    repository: str
    revision: str
    # Export only the superproject tree; submodule contents are left out.
    omit_submodules: bool = False
    copy_file_links: bool = False


@dataclass(frozen=True)
class InstallSource:
    """Checked-in installation inputs, materialized into agent/ before SDK use."""
    directory: str = 'install'


def source_spec(manifest):
    source = manifest.get('source', {})
    if not isinstance(source, dict):
        raise ValueError('source must be a table')
    method = source.get('method', 'bundled')
    if method == 'bundled':
        return None
    if method not in {'git', 'install'}:
        raise ValueError('source.method must be bundled, git or install')
    if manifest.get('runtime', {}).get('type') != 'docker':
        raise ValueError('Source preparation currently requires Docker runtime')
    if method == 'install':
        return InstallSource()
    return git_source_spec(source.get('repository', ''), source.get('revision', ''),
                           copy_file_links=source.get('copy_file_links', False))


def git_source_spec(repository, revision, *, copy_file_links=False):
    """Validate a pinned Git source independently of runtime preparation."""
    if not isinstance(repository, str):
        raise ValueError('source.repository must be an HTTPS repository URL')
    url = urlsplit(repository)
    if (url.scheme != 'https' or not url.hostname or not url.path.strip('/')
            or url.username or url.password or url.query or url.fragment):
        raise ValueError('source.repository must be an HTTPS repository URL without credentials')
    if not isinstance(revision, str) or not re.fullmatch(r'[0-9a-fA-F]{40}', revision):
        raise ValueError('source.revision must be a full 40-character commit SHA')
    if not isinstance(copy_file_links, bool):
        raise ValueError('source.copy_file_links must be a boolean')
    return GitSource(repository, revision.lower(), copy_file_links=copy_file_links)
