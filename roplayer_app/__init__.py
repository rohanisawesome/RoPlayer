"""RoPlayer - a desktop music player for Linux built with PyQt6."""
import os

# Work around a known upstream bug (protobuf issue #22067): protobuf's
# compiled "upb" C extension (_message.abi3.so) can segfault during
# CPython's own interpreter shutdown/GC on Python 3.13+, completely
# independent of whether it was ever actually used for anything. pychromecast
# pulls in protobuf just by being imported below, so this must be set before
# that import happens. Forcing the pure-Python implementation avoids loading
# the buggy extension at all - encode/decode is a hair slower, but at the
# tiny message volume a Cast connection uses, that's not noticeable.
os.environ.setdefault("PROTOCOL_BUFFERS_PYTHON_IMPLEMENTATION", "python")
