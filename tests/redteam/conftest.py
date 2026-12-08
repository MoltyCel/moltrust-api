"""Fixtures for the red-team suite (ops REDTEAM-1), defined in plugin.py.

Every test under tests/redteam runs with the egress guard on and the chain
stubbed, whether it asks for them or not. A red-team test that can reach the
production API or a real RPC node is the one thing this suite must never be.
"""
from tests.redteam.plugin import _sealed, _startup_schema, chain, lab, pool  # noqa: F401
