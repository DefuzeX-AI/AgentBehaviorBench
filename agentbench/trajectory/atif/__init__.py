"""Host-side ATIF derivation; importing ABB does not import Harbor."""

BUILDER_VERSION = 37
SCHEMA_VERSION = "ATIF-v1.8"
HARBOR_COMMIT = "ec6aeab7fe0eb51df52b4e72c524daf5ea9cc5f4"


def generate_trajectory(trace, **options):
    """Return a detached ATIF 1.8 dictionary without writing any artifacts.

    Accept a run directory, normalized EvidenceBundle or TraceBuffer. An
    empty buffer has no valid ATIF step yet and returns None.
    """
    from .export import build_export
    from .slim import stored_document
    result, bundle = build_export(trace, **options)
    if result is None:
        return None
    if bundle.streaming:
        return stored_document(result.document, None)
    return stored_document(result.document, bundle.root)


def __getattr__(name):
    if name == "TraceBuffer":
        from .reader import TraceBuffer
        return TraceBuffer
    raise AttributeError(name)
