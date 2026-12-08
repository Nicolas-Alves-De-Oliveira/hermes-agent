import os
import tempfile
import unittest
from pathlib import Path

from credentials import derived_profile_key, ensure_profile_key


class CredentialsTests(unittest.TestCase):
    def test_keys_are_stable_per_profile_and_not_the_root_key(self):
        key = "root-secret-for-testing-only"
        self.assertEqual(derived_profile_key(key, "lia"), derived_profile_key(key, "lia"))
        self.assertNotEqual(derived_profile_key(key, "lia"), derived_profile_key(key, "other"))
        self.assertNotEqual(derived_profile_key(key, "lia"), key)

    def test_persists_only_derived_key_and_preserves_other_values(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            profile = home / "profiles" / "lia"
            profile.mkdir(parents=True)
            (profile / ".env").write_text("OTHER=value\nAPI_SERVER_KEY=old\n", encoding="utf-8")
            ensure_profile_key(home, "lia", "root-secret-for-testing-only")
            text = (profile / ".env").read_text(encoding="utf-8")
            self.assertIn("OTHER=value", text)
            self.assertIn(derived_profile_key("root-secret-for-testing-only", "lia"), text)
            self.assertNotIn("root-secret-for-testing-only", text)
            self.assertNotIn("API_SERVER_KEY=old", text)
            if os.name != "nt":
                self.assertEqual((profile / ".env").stat().st_mode & 0o077, 0)

    def test_rejects_invalid_profile_and_missing_directories(self):
        with tempfile.TemporaryDirectory() as temp:
            for name in ("../bad", "default", "missing"):
                with self.assertRaises(ValueError):
                    ensure_profile_key(Path(temp), name, "root-secret-for-testing-only")


if __name__ == "__main__":
    unittest.main()

