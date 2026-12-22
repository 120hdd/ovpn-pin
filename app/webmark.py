"""Take the browser's download mark off Relay's own files.

The desktop release is a zip. Downloaded with a browser and unpacked with
Explorer, every file in it carries a Zone.Identifier stream saying it came
from the internet, and .NET Framework will not load an assembly marked that
way: pythonnet fails with "Failed to resolve Python.Runtime.Loader.Initialize
from ...\\Python.Runtime.dll" and the window never opens (issue #22). An
unpacker that does not copy the mark (7-Zip, Expand-Archive) never hit it,
which is why it worked here and not for the person who reported it.

So the frozen app removes the mark from its own folder before pywebview
imports clr. That is the same thing as Properties > Unblock, done on files
the person already chose to run, and only on those.
"""

import os

STREAM = ':Zone.Identifier'


def strip(root):
    """Remove the mark from every file under root. Returns how many had one.

    A file without the stream, a read-only folder, a file in use: each is
    skipped, never raised - the worst case is the state we started in.
    """
    taken = 0
    for folder, _dirs, files in os.walk(root):
        for name in files:
            try:
                os.remove(os.path.join(folder, name) + STREAM)
                taken += 1
            except OSError:
                pass
    return taken
