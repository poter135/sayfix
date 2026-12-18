import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from sayfix import dotenv  # noqa: E402


class DotenvTest(unittest.TestCase):
    def test_save_load_and_env_wins(self):
        path = os.path.join(tempfile.mkdtemp(), ".env")
        dotenv.save("SAYFIX_T_A", "one", path)
        dotenv.save("SAYFIX_T_B", "two", path)
        dotenv.save("SAYFIX_T_A", "uno", path)
        self.assertEqual(dotenv.read(path), {"SAYFIX_T_A": "uno", "SAYFIX_T_B": "two"})
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        os.environ["SAYFIX_T_B"] = "from-env"
        os.environ.pop("SAYFIX_T_A", None)
        dotenv.load(path)
        self.assertEqual(os.environ["SAYFIX_T_A"], "uno")
        self.assertEqual(os.environ["SAYFIX_T_B"], "from-env")


if __name__ == "__main__":
    unittest.main()
