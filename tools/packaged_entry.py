"""PyInstaller entry point: a packaged app is the Qt editor only."""
import sys

if len(sys.argv) > 1 and sys.argv[1] == '--trace-bake-worker':
    import os
    proto_in = os.fdopen(os.dup(0), 'rb')
    proto_out = os.fdopen(os.dup(1), 'wb')
    os.dup2(2, 1)
    sys.stdout = sys.stderr or os.fdopen(os.dup(2), 'w')
    from phosphor.engine.trace_bake import worker_main
    worker_main(proto_in, proto_out)
    sys.exit(0)

# Before Qt loads: the crash log and its Qt logging settings must be in place first.
from phosphor.storage import crash_log
crash_log.start()

from phosphor.editor.qt_app import main  # noqa: E402

sys.exit(main())
