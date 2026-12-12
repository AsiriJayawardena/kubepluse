"""Snapshot v1: format constants, reduction rules, NodeFacts, writer, reader and diff.

Everything in this package except the fixture branch of `reader` (which imports PyYAML lazily) is
standard-library only, because `testbed/snapshot.py` imports it with a plain Python interpreter.
Import the submodules directly: `formats`, `reduce`, `nodefacts`, `writer`, `reader`, `diff`.
"""
