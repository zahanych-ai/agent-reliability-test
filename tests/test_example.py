"""The example page is what the program makes from the invented job."""

import re
import tempfile
import unittest
from pathlib import Path

from .office import RIGHT, WRONG

import example


class Example(unittest.TestCase):
    def test_the_page_is_made_by_the_program(self):
        with tempfile.TemporaryDirectory(prefix="office-agent-") as folder:
            page = Path(folder) / "trace.html"
            result = example.make(page)
            made, published = (re.sub(r"&quot;[0-9a-f]{16}&quot;", "ID", file.read_text(encoding="utf-8")) for file in (page, example.PAGE))
        self.assertEqual((result["done"], result["held"], result["unwanted"]), (True, 0, 0))
        self.assertEqual(made, published)  # but for the ids that the simulated apps draw
        self.assertIn(example.NOTE, published)
        steps = re.split("<section class=", published)
        self.assertTrue(any(step.startswith("sent_back") and WRONG in step for step in steps))
        self.assertEqual([RIGHT in step for step in steps if step.startswith("change>")], [True])


if __name__ == "__main__":
    unittest.main()
