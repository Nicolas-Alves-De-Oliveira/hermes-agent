import unittest

from snapshot import SnapshotError, build_snapshot, parse_snapshot


class SnapshotTests(unittest.TestCase):
    def test_only_selected_profile_fields_are_saved(self):
        profiles = [
            {"name": "default", "is_default": True},
            {"name": "lia", "description": "Planejamento", "model": "auto:smart",
             "provider": "custom", "token": "never-store-me", "has_env": True},
        ]
        result = build_snapshot(profiles, {"lia": "Ajude a planejar"}, lambda s: s)
        self.assertEqual(result, {
            "version": 1,
            "profiles": [{"name": "lia", "description": "Planejamento",
                          "model": "auto:smart", "provider": "custom",
                          "soul": "Ajude a planejar"}],
        })
        self.assertNotIn("never-store-me", str(result))

    def test_secret_detected_in_text_aborts_backup(self):
        with self.assertRaises(SnapshotError):
            build_snapshot([{"name": "lia", "description": "secret"}], {"lia": "hello"},
                           lambda text: "***" if text == "secret" else text)

    def test_rejects_invalid_and_duplicate_names(self):
        for profiles in ([{"name": "../bad"}], [{"name": "lia"}, {"name": "lia"}]):
            with self.assertRaises(SnapshotError):
                build_snapshot(profiles, {}, lambda s: s)

    def test_read_rejects_unknown_fields_and_wrong_version(self):
        for obj in ({"version": 2, "profiles": []},
                    {"version": 1, "profiles": [{"name": "lia", "api_key": "hidden"}]}):
            with self.assertRaises(SnapshotError):
                parse_snapshot(obj)

    def test_read_accepted_snapshot(self):
        value = {"version": 1, "profiles": [{"name": "lia", "description": "",
                 "model": "", "provider": "", "soul": ""}]}
        self.assertEqual(parse_snapshot(value), value)


if __name__ == "__main__":
    unittest.main()

