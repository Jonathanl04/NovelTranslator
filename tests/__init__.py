"""Keep the test suite out of the real data folder.

novel_translator.settings reads these paths once, at import. Pointing them at a
throwaway folder here, before any test imports the app, means a test that does
not patch a path itself (or a worker thread that outlives a failed test) writes
there instead of into data/ next to the user's library and logs.

`python -m unittest discover -s tests` loads the test modules as top-level
modules, so it never imports this package on its own. Each test module
therefore starts with `import tests`, which runs this file however the suite
is started.
"""

import atexit
import os
import shutil
import tempfile

_TEST_DATA_DIR = tempfile.mkdtemp(prefix="novel-translator-tests-")
atexit.register(shutil.rmtree, _TEST_DATA_DIR, ignore_errors=True)

for _name in (
    "NOVEL_TRANSLATOR_DATA_DIR",
    "NOVEL_TRANSLATOR_OUTPUT_ROOT",
    "NOVEL_TRANSLATOR_TRANSLATED_ROOT",
    "NOVEL_TRANSLATOR_GLOSSARY_ROOT",
):
    os.environ[_name] = _TEST_DATA_DIR
os.environ["NOVEL_TRANSLATOR_CONFIG_PATH"] = os.path.join(_TEST_DATA_DIR, "translator_config.json")
os.environ["NOVEL_TRANSLATOR_GLOSSARY_PATH"] = os.path.join(_TEST_DATA_DIR, "glossary.json")
os.environ["NOVEL_TRANSLATOR_FAILURE_LOG"] = os.path.join(_TEST_DATA_DIR, "logs", "llm_failures.jsonl")
os.environ["NOVEL_TRANSLATOR_ACTIVITY_LOG"] = os.path.join(_TEST_DATA_DIR, "logs", "activity.jsonl")
