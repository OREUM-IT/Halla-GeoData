"""Windows runner files (*.cmd): every script they start must exist under the name written in the file.

RUN_TRAIN.cmd was once written through a Python string in which "\\a" and "\\t" turned into the BEL and TAB
characters, so the weekly training never found train_residual_model.py / apply_residual_model.py.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RunnerFileTests(unittest.TestCase):
    def test_cmd_files_have_no_control_characters_and_name_existing_scripts(self):
        runners = sorted((ROOT / "Geo Data Analyst" / "scripts").glob("*.cmd"))
        self.assertGreaterEqual(len(runners), 3)
        for path in runners:
            data = path.read_bytes()
            self.assertEqual([b for b in data if b < 32 and b not in (10, 13)], [], f"{path.name} holds control characters")
            self.assertNotIn(b"\r\r\n", data, f"{path.name} has doubled carriage returns")
            scripts = re.findall(r"((?:Geo Data Analyst|work)\\[\w\\ ]+?\.py)", data.decode("utf-8"))
            self.assertTrue(scripts, f"{path.name} starts no script")
            for name in scripts:
                self.assertTrue((ROOT / name.replace("\\", "/")).is_file(), f"{path.name}: {name} does not exist")


if __name__ == "__main__":
    unittest.main()
