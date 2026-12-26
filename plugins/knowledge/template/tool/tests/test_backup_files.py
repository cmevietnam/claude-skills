"""Which files of a folder tools/hooks/knowledge-backup.py takes."""
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = importlib.util.spec_from_file_location("knowledge_backup", os.path.join(ROOT, "tools", "hooks", "knowledge-backup.py"))
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def taken(path, size=10, whole=True):
    return backup.wanted(path, os.path.basename(path), size, whole)


class Files(unittest.TestCase):
    def test_a_document_is_taken_everywhere(self):
        self.assertTrue(taken("notes.md", 5_000_000, whole=False))

    def test_text_needs_a_folder_of_documents_or_the_whole_folder(self):
        for name in ("logo.svg", "page.html", "build.py", "names.tsv"):
            self.assertEqual((False, True, True), (taken("brand/" + name, whole=False), taken("docs/" + name, whole=False), taken("brand/" + name)), name)

    def test_what_is_never_taken(self):
        for name in ("photo.png", "font.ttf", "data.json", "device.log", ".env", ".env.txt", "server.pem.txt"):
            self.assertFalse(taken("docs/" + name), name)
        self.assertFalse(taken("logo.svg", backup.SMALL), "a large text file")


if __name__ == "__main__":
    unittest.main()
