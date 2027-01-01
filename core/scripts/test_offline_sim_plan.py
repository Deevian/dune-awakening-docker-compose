"""offline_sim_plan.py against a real game build (set DUNE_SERVER_BINARY to run).

    DUNE_SERVER_BINARY=/path/to/DuneSandboxServer-Linux-Shipping python3 -m unittest test_offline_sim_plan
"""
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import offline_sim_plan as P  # noqa: E402

BIN = os.environ.get("DUNE_SERVER_BINARY", "")


class NotTheGame(unittest.TestCase):
    def test_refuses_a_non_elf_and_removes_a_stale_plan(self):
        with tempfile.TemporaryDirectory() as d:
            junk, out = os.path.join(d, "bin"), os.path.join(d, "plan")
            with open(junk, "wb") as fh:
                fh.write(b"\x7fELF" + b"\0" * 100)
            with open(out, "w") as fh:
                fh.write("build=old\n")
            self.assertEqual(P.main([junk, out]), 2)
            self.assertFalse(os.path.exists(out))


@unittest.skipUnless(BIN and os.path.isfile(BIN), "DUNE_SERVER_BINARY not set")
class RealBuild(unittest.TestCase):
    def test_plan_shape_and_cache(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "plan")
            self.assertEqual(P.main([BIN, out]), 0)
            text = open(out).read()
            self.assertEqual(len(re.findall(r"^patch=0x[0-9a-f]+:(74..|0f84.{8}):(6690|660f1f440000)$", text, re.M)), 9)  # 3 checks x 3 exits
            # the load callback and W's inline copy of it
            self.assertEqual(len(re.findall(r"(?m)^hook=0x[0-9a-f]+:[0-9a-f]{16,18}:\d+$", text)), 2)
            self.assertRegex(text, r"(?m)^error=0x[0-9a-f]+:0x[0-9a-f]+$")
            self.assertRegex(text, r"(?m)^get=0x[0-9a-f]+:0x[0-9a-f]+$")
            self.assertRegex(text, r"(?m)^set=0x[0-9a-f]+:0x[0-9a-f]+$")
            self.assertIn("result=0x50:0x58:0x60\n", text)
            mtime = os.path.getmtime(out)
            self.assertEqual(P.main([BIN, out]), 0)         # same build: kept
            self.assertEqual(os.path.getmtime(out), mtime)


if __name__ == "__main__":
    unittest.main()
