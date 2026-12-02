import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import meme_scanner_cycle as scanner


class AtomicStatePersistenceTests(unittest.TestCase):
    def test_concurrent_state_saves_use_independent_atomic_temp_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original_cwd = Path.cwd()
            barrier = threading.Barrier(2)
            original_write_text = Path.write_text

            def synchronized_write(path, data, *args, **kwargs):
                result = original_write_text(path, data, *args, **kwargs)
                if path.name.endswith(".tmp"):
                    barrier.wait(timeout=5)
                return result

            try:
                os.chdir(root)
                with patch.object(Path, "write_text", synchronized_write):
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        futures = [
                            pool.submit(scanner.save_state, {"equity": 900.0, "marker": "first"}),
                            pool.submit(scanner.save_state, {"equity": 800.0, "marker": "second"}),
                        ]
                        errors = [future.exception(timeout=10) for future in futures]

                self.assertEqual(errors, [None, None])
                saved = json.loads((root / "state.json").read_text(encoding="utf-8"))
                self.assertIn(saved["marker"], {"first", "second"})
                self.assertEqual(list(root.glob("*.tmp")), [])
                self.assertEqual(list(root.glob(".*.tmp")), [])
            finally:
                os.chdir(original_cwd)


if __name__ == "__main__":
    unittest.main()
