"""Snapshot v1: format constants, reduction rules, NodeFacts, writer and reader (Phase 0; diff in Phase 1).

Everything in this package except the fixture branch of `reader` (which imports PyYAML lazily) is
standard-library only, because `testbed/snapshot.py` imports it with a plain Python interpreter.
Import the submodules directly: `format`, `reduce`, `nodefacts`, `writer`, `reader`.
"""
