import scrapling.engines.toolbelt.fingerprints as _fingerprints

# scrapling hardcodes a Chrome version newer than browserforge's fingerprint data covers, crashing any scrapling.fetchers import.
_fingerprints.chromium_version = 139
_fingerprints.chrome_version = 139
