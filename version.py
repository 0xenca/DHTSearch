"""DHT Search version. Bumped on EVERY change that gets deployed (MAJOR.MINOR.PATCH):
   MINOR = feature or behaviour change · PATCH = fixes · MAJOR = incompatible data format.
The web shows only the number (header); /api/version and /api/stats return it. The version history lives in
CHANGELOG.md, which is NOT published by the web (keep its first entry in step with __version__)."""

__version__ = "4.10.2"
VERSION_DATE = "2026-12-14"


def info():
    return {"version": __version__}
