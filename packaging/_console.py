"""Keep standalone packaging scripts usable in legacy Windows consoles."""
import os
import sys


def safe_console() -> None:
    if os.name == 'nt':
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, 'reconfigure'):
                stream.reconfigure(encoding='utf-8', errors='replace')
