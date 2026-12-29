"""Explicit offline conversion. No Docker, provider calls, or source writes."""
from datetime import datetime, timezone
from pathlib import Path
import json
import os
import tempfile
import time

from .reader import read_evidence
from .hierarchy import resolve_hierarchy
from .assembler import assemble_atif
from .provenance import provenance, ensure_unchanged
from .validation import validate_export
from .contracts import ExportResult


def build_export(directory, *, adapters=None, allow_incomplete=False, run=None, source=None):
    """Compile a closed archive or one immutable prefix with the same reader and adapters."""
    from .contracts import EvidenceBundle
    from .attempt import target_adapters
    bundle = (directory if isinstance(directory, EvidenceBundle) else
              read_evidence(directory, allow_incomplete=allow_incomplete, include_network=False,
                            run=run, source=source))
    if bundle is None:
        return None, None
    if adapters is None:
        adapters = target_adapters(bundle.target)
    graph = resolve_hierarchy(bundle, adapters=adapters)
    metadata = ({"builder_version": bundle.builder_version,
                 "agent_revision": (bundle.target.get("architecture") or {}).get("source_revision")}
                if bundle.streaming else provenance(bundle))
    document = assemble_atif(bundle, graph, metadata)
    if bundle.streaming:
        return ExportResult(document, {}, {"status": "in_progress"}, metadata), bundle
    association, report = validate_export(bundle, graph, document)
    ensure_unchanged(bundle)
    return ExportResult(document, association, report, metadata), bundle


def save_json(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     prefix=".atif-", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # On Windows a reader that has the document open blocks the swap for a moment.
                if attempt == 4:
                    raise
                time.sleep(0.02 * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def export_run(directory, output, *, adapters=(), allow_incomplete=False):
    source, destination = Path(directory).resolve(strict=True), Path(output).resolve()
    if destination == source or destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError("Export directory must be separate from source evidence")
    if Path(output).is_symlink() or destination.exists() and any(destination.iterdir()):
        raise ValueError("Export directory must be new or empty")
    destination.mkdir(parents=True, exist_ok=True)
    try:
        result, bundle = build_export(source, adapters=adapters, allow_incomplete=allow_incomplete)
        manifest = {**result.manifest, "adapters": list(adapters), "allow_incomplete": allow_incomplete,
                    "exported_at": datetime.now(timezone.utc).isoformat()}
        save_json(destination / "export-manifest.json", manifest)
        save_json(destination / "association-report.json", result.association)
        save_json(destination / "validation-report.json", result.validation)
        ensure_unchanged(bundle)
        # Publish the ATIF document last. Reports alone never signify success.
        from .slim import stored_document
        save_json(destination / "trajectory.atif.json",
                  stored_document(result.document, source, media_root=destination))
        return result
    except Exception as exc:
        save_json(destination / "validation-report.json", {"status": "failed", "error_type": type(exc).__name__, "error": str(exc)})
        raise
