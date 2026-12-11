"""KubePulse core library: snapshots, context graph, pre-change analyzer, runtime, remediation, service.

This module must stay standard-library only: `testbed/snapshot.py` imports `kubepulse.snapshot`
with a plain Python interpreter by putting `core/` on `sys.path`.
"""

__version__ = "0.1.0.dev0"
