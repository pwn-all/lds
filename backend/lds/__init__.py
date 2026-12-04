import sys

__version__ = "0.1.0"

if sys.platform == "win32":  # a reset connection must not hang a server's shutdown (lds.platform.proactor)
    from lds.platform import proactor

    proactor.install()
