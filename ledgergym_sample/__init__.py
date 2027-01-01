"""Ledgergym sample: 20 accounts payable tasks in a real ERP, with graders.

`python -m ledgergym_sample.cli` needs only the standard library. The
`LedgergymTaskset` export is the verifiers (Prime Intellect) environment.
"""

__all__ = ["LedgergymTaskset"]


def __getattr__(name):  # so the command line works without verifiers installed
    if name == "LedgergymTaskset":
        from .taskset import LedgergymTaskset
        return LedgergymTaskset
    raise AttributeError(name)
