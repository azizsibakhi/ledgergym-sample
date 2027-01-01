"""LedgerGym sample: 20 accounts payable tasks in a real ERP, with graders.

`python -m ledgergym_sample.cli` needs only the standard library. The
`LedgerGymTaskset` export is the verifiers (Prime Intellect) environment.
"""

__all__ = ["LedgerGymTaskset"]


def __getattr__(name):  # so the command line works without verifiers installed
    if name == "LedgerGymTaskset":
        from .taskset import LedgerGymTaskset
        return LedgerGymTaskset
    raise AttributeError(name)
