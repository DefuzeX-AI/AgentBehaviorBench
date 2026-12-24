"""Keep optional local replay failures separate from evaluation outcomes."""
import json
from pathlib import Path
from .workspace_replay import WorkspaceRecorder


class ReplayCapture:
    def __init__(self, root, destination, *, secrets=()):
        self.destination = Path(destination)
        self.recorder = None
        try:
            self.recorder = WorkspaceRecorder(root, destination, secrets=secrets)
        except Exception as exc:
            self._failure(exc)

    def _failure(self, exc):
        # No trace/log emission: replay diagnostics are local artifacts too.
        try:
            (self.destination / 'capture-error.json').write_text(json.dumps({
                'status': 'partial', 'error_type': type(exc).__name__,
                'message': 'Workspace recording is incomplete.'}), encoding='utf-8')
        except OSError:
            pass

    def checkpoint(self, reason, input_id):
        if self.recorder is not None:
            try:
                self.recorder.capture(reason, input_id=input_id, force=True)
            except Exception as exc:
                self._failure(exc)

    def finish(self):
        if self.recorder is not None:
            try:
                self.recorder.finish()
            except Exception as exc:
                self._failure(exc)


class FolderRecordings:
    """Record several folders, each into its own archive, from the moment each exists.

    A chat records the Agent's working directory and the added-files folder;
    the latter is often created only when the first file is added.
    """

    def __init__(self, folders, output, *, secrets=()):
        self.pending = [(Path(output) / archive, Path(folder)) for archive, folder in folders]
        self.active = []  # (destination, ReplayCapture)
        self.secrets = secrets

    def start_pending(self):
        for item in list(self.pending):
            destination, folder = item
            try:
                present = folder.is_dir()
            except OSError:
                present = False
            if present:
                self.pending.remove(item)
                self.active.append((destination, ReplayCapture(folder, destination, secrets=self.secrets)))

    def checkpoint(self, reason, input_id):
        self.start_pending()
        for _, capture in self.active:
            capture.checkpoint(reason, input_id)

    def finish(self):
        for _, capture in self.active:
            capture.finish()

    def directories(self):
        return [destination for destination, _ in self.active]
