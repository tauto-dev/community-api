"""Encryption helpers with no dependency on the rest of ``shared.security``.

Models import these, so importing them must not pull in the auth stack (and
with it the database configuration) at model-import time.
"""
