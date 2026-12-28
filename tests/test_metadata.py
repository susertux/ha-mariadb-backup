from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.metadata import (  # noqa: E402
    DefinerRecord,
    MetadataError,
    MetadataInventory,
    build_restore_prerequisite_report,
    definers_manifest,
    parse_definer_account,
    parse_inventory,
    parse_target_accounts,
    target_account_query,
    validate_current_user,
    validate_no_active_role,
    validate_data_grants,
    validate_ddl_sql,
)


class MetadataTests(unittest.TestCase):
    def setUp(self) -> None:
        self.inventory = MetadataInventory(
            triggers=("trigger_one",),
            routines=(("PROCEDURE", "procedure_one"),),
            events=("event_one",),
        )
        self.ddl = """
CREATE TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1;
CREATE PROCEDURE `procedure_one` BEGIN SELECT 1; END;
CREATE EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1;
"""

    def test_inventory_hex_parsing(self) -> None:
        self.assertEqual(parse_inventory("triggers", b"trigger_one".hex()), ("trigger_one",))
        self.assertEqual(
            parse_inventory("routines", "PROCEDURE:" + b"procedure_one".hex()),
            (("PROCEDURE", "procedure_one"),),
        )
        self.assertEqual(parse_inventory("events", b"event_one".hex()), ("event_one",))

    def test_data_grants_are_scoped(self) -> None:
        validate_data_grants(
            "GRANT USAGE ON *.* TO 'backup'@'localhost'\n"
            "GRANT SELECT, SHOW VIEW ON `homeassistant`.* TO 'backup'@'localhost'",
            "homeassistant",
        )

    def test_role_grants_and_active_roles_are_rejected(self) -> None:
        with self.assertRaisesRegex(MetadataError, "rollenbasierte Grants"):
            validate_data_grants(
                "GRANT SELECT, SHOW VIEW ON `homeassistant`.* TO `backup`@`localhost`\n"
                "GRANT `writer_role` TO `backup`@`localhost`",
                "homeassistant",
                "backup",
            )
        validate_no_active_role("1\n")
        for output in ("0\n", "writer_role\n", "1\n0\n", ""):
            with self.subTest(output=output), self.assertRaises(MetadataError):
                validate_no_active_role(output)

    def test_missing_and_overbroad_grants_are_rejected(self) -> None:
        with self.assertRaises(MetadataError):
            validate_data_grants("GRANT SELECT ON *.* TO 'backup'@'localhost'", "homeassistant")
        with self.assertRaises(MetadataError):
            validate_data_grants(
                "GRANT ALL PRIVILEGES ON `homeassistant`.* TO 'backup'@'localhost'",
                "homeassistant",
            )

    def test_grant_option_and_wrong_grantee_are_rejected(self) -> None:
        with self.assertRaisesRegex(MetadataError, "WITH GRANT OPTION"):
            validate_data_grants(
                "GRANT SELECT, SHOW VIEW ON `homeassistant`.* "
                "TO 'backup'@'localhost' WITH GRANT OPTION",
                "homeassistant",
                "backup",
            )
        with self.assertRaisesRegex(MetadataError, "konfigurierten Benutzer"):
            validate_data_grants(
                "GRANT SELECT, SHOW VIEW ON `homeassistant`.* TO 'other'@'localhost'",
                "homeassistant",
                "backup",
            )

    def test_current_user_must_match_configuration(self) -> None:
        validate_current_user("'backup'@'localhost'", "backup")
        validate_current_user("backup@localhost", "backup")
        with self.assertRaises(MetadataError):
            validate_current_user("other@localhost", "backup")
        with self.assertRaises(MetadataError):
            validate_current_user("backup@localhost\nother@localhost", "backup")

    def test_backtick_grantee_matches_configured_user(self) -> None:
        validate_current_user("`backup`@`localhost`", "backup")
        validate_data_grants(
            "GRANT USAGE ON *.* TO `backup`@`localhost`\n"
            "GRANT SELECT, SHOW VIEW ON `homeassistant`.* TO `backup`@`localhost`",
            "homeassistant",
            "backup",
        )

    def test_ddl_matches_inventory(self) -> None:
        validate_ddl_sql(self.ddl, self.inventory)

    def test_versioned_definer_ddl_matches_inventory(self) -> None:
        sql = """
/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`localhost`*/ /*!50003 TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1 */;
/*!50003 CREATE*/ /*!50020 DEFINER=`root`@`localhost`*/ /*!50003 PROCEDURE `procedure_one` BEGIN SELECT 1; END */;
/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`localhost`*/ /*!50003 EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1 */;
"""
        validate_ddl_sql(sql, self.inventory)

    def test_missing_or_extra_ddl_is_rejected(self) -> None:
        with self.assertRaises(MetadataError):
            validate_ddl_sql(self.ddl.replace("CREATE EVENT", "-- CREATE EVENT"), self.inventory)
        with self.assertRaises(MetadataError):
            validate_ddl_sql(self.ddl + "CREATE EVENT `unexpected` ON SCHEDULE EVERY 1 DAY DO SELECT 1;", self.inventory)

    def test_procedural_strings_and_body_ddl_are_not_top_level_objects(self) -> None:
        sql = """
DELIMITER ;;
CREATE PROCEDURE `procedure_one`
BEGIN
  SET @sql = 'CREATE TRIGGER `fake_trigger` BEFORE INSERT ON `x` FOR EACH ROW SET @x = 1';
  DROP TABLE `backup_test`;
  IF @x THEN
    SET @x = 1;
  END IF;
END;;
DELIMITER ;
CREATE TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1;
CREATE EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1;
"""
        validate_ddl_sql(sql, self.inventory)

    def test_case_expression_inside_routine_is_accepted(self) -> None:
        sql = """DELIMITER ;;
CREATE PROCEDURE `procedure_one` BEGIN
  SET @x = CASE WHEN 1 THEN 2 ELSE 3 END;
END;;
DELIMITER ;
CREATE TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1;
CREATE EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1;
"""
        validate_ddl_sql(sql, self.inventory)

    def test_unclosed_routine_block_is_rejected(self) -> None:
        with self.assertRaisesRegex(MetadataError, "Routine-Block"):
            validate_ddl_sql(
                "CREATE PROCEDURE `procedure_one` BEGIN SELECT 1;",
                self.inventory,
            )

    def test_table_ddl_in_metadata_section_is_rejected(self) -> None:
        with self.assertRaisesRegex(MetadataError, "Tabellen-DDL"):
            validate_ddl_sql(self.ddl + "DROP TABLE `backup_test`;", self.inventory)

    @staticmethod
    def _definer_row(object_type: str, name: str, account: str) -> str:
        return f"{object_type}\t{name.encode().hex()}\t{account.encode().hex()}"

    def _inventory_with_definers(
        self, user: str = "root", host: str = "localhost"
    ) -> MetadataInventory:
        records = tuple(
            DefinerRecord(object_type, name, user, host)
            for object_type, name in (
                ("TRIGGER", "trigger_one"),
                ("PROCEDURE", "procedure_one"),
                ("EVENT", "event_one"),
            )
        )
        return MetadataInventory(
            triggers=self.inventory.triggers,
            routines=self.inventory.routines,
            events=self.inventory.events,
            definers=records,
        )

    def test_definer_inventory_hex_parsing(self) -> None:
        output = "\n".join(
            (
                self._definer_row("TRIGGER", "trigger_one", "`a``b`@`localhost`"),
                self._definer_row("PROCEDURE", "procedure_one", "'user''quote'@'host'"),
                self._definer_row("FUNCTION", "function_one", "`func@user`@`host`"),
                self._definer_row("EVENT", "event_one", "`root`@`localhost`"),
            )
        )
        records = parse_inventory("definers", output)
        by_type = {record.object_type: record for record in records}
        self.assertEqual(by_type["TRIGGER"].user, "a`b")
        self.assertEqual(by_type["PROCEDURE"].user, "user'quote")
        self.assertEqual(by_type["FUNCTION"].user, "func@user")
        self.assertEqual(by_type["EVENT"].host, "localhost")
        self.assertEqual(parse_definer_account("`user@one`@`host`"), ("user@one", "host"))
        self.assertEqual(
            [record.object_type for record in records],
            ["EVENT", "FUNCTION", "PROCEDURE", "TRIGGER"],
        )

    def test_definer_inventory_rejects_ambiguous_input(self) -> None:
        valid = self._definer_row("PROCEDURE", "procedure_one", "`root`@`localhost`")
        conflicting = self._definer_row("PROCEDURE", "procedure_one", "`other`@`localhost`")
        cases = (
            "PROCEDURE\t00",
            "UNKNOWN\t00\t00",
            "PROCEDURE\t00\tXX",
            self._definer_row("PROCEDURE", "canary", "user@@host"),
            self._definer_row("PROCEDURE", "procedure_one", "`unterminated@host"),
            self._definer_row("PROCEDURE", "procedure_one", "`bad\n`@`host`"),
            valid + "\n" + conflicting,
        )
        for output in cases:
            with self.subTest(output=output), self.assertRaises(MetadataError) as caught:
                parse_inventory("definers", output)
            self.assertNotIn("canary", str(caught.exception))

    def test_definer_ddl_crosscheck(self) -> None:
        inventory = self._inventory_with_definers()
        sql = """CREATE DEFINER=`root`@`localhost` TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1;
CREATE DEFINER=`root`@`localhost` PROCEDURE `procedure_one` BEGIN SELECT 1; END;
CREATE DEFINER=`root`@`localhost` EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1;
"""
        validate_ddl_sql(sql, inventory)
        versioned = """/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`localhost`*/ /*!50003 TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1 */;
/*!50003 CREATE*/ /*!50020 DEFINER=`root`@`localhost`*/ /*!50003 PROCEDURE `procedure_one` BEGIN SELECT 1; END */;
/*!50003 CREATE*/ /*!50017 DEFINER=`root`@`localhost`*/ /*!50003 EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1 */;
"""
        validate_ddl_sql(versioned, inventory)
        mismatches = (
            sql.replace("`root`", "`other`", 1),
            sql.replace("`localhost`", "`otherhost`", 1),
            sql.replace("DEFINER=`root`@`localhost` ", "", 1),
            sql.replace("DEFINER=`root`@`localhost`", "DEFINER=`root`", 1),
        )
        for candidate in mismatches:
            with self.subTest(candidate=candidate), self.assertRaises(MetadataError):
                validate_ddl_sql(candidate, inventory)

    def test_restore_report_missing_present_unknown_and_empty(self) -> None:
        records = (
            DefinerRecord("PROCEDURE", "proc", "app", "host"),
            DefinerRecord("TRIGGER", "trig", "app", "host"),
            DefinerRecord("EVENT", "event", "other", "host"),
        )
        manifest = {"definers": definers_manifest(records)}
        blocked = build_restore_prerequisite_report(manifest, {("other", "host")})
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(
            blocked["missing"],
            [
                {
                    "user": "app",
                    "host": "host",
                    "objects": [
                        {"object_type": "PROCEDURE", "object_name": "proc"},
                        {"object_type": "TRIGGER", "object_name": "trig"},
                    ],
                }
            ],
        )
        present = build_restore_prerequisite_report(
            manifest, {("app", "host"), ("other", "host")}
        )
        self.assertEqual(present["status"], "accounts-present")
        self.assertEqual(
            build_restore_prerequisite_report({}, {("app", "host")})["status"],
            "unknown",
        )
        self.assertEqual(
            build_restore_prerequisite_report(manifest, None)["status"], "unknown"
        )
        self.assertEqual(
            build_restore_prerequisite_report({"definers": []}, {("app", "host")})["status"],
            "no-scoped-definers",
        )
        self.assertEqual(
            build_restore_prerequisite_report(manifest, {("app", "HOST"), ("other", "host")})["status"],
            "blocked",
        )
        with_extra = {
            "definers": [
                {
                    "object_type": "PROCEDURE",
                    "object_name": "proc",
                    "user": "app",
                    "host": "host",
                    "password": "canary",
                }
            ]
        }
        report = build_restore_prerequisite_report(with_extra, {("app", "host")})
        self.assertEqual(report["status"], "accounts-present")
        self.assertNotIn("canary", json.dumps(report))
        malformed = build_restore_prerequisite_report({"definers": [{"user": "canary"}]}, set())
        self.assertEqual(malformed["status"], "unknown")
        self.assertNotIn("canary", json.dumps(malformed))

    def test_target_account_hex_parsing(self) -> None:
        output = f"{b'user'.hex()}\t{b'host'.hex()}\n\t\n"
        accounts = parse_target_accounts(output)
        self.assertIn(("user", "host"), accounts)
        self.assertIn(("", ""), accounts)
        self.assertEqual(
            target_account_query(),
            "SELECT HEX(User), HEX(Host) FROM mysql.user ORDER BY User, Host",
        )
        with self.assertRaises(MetadataError):
            parse_target_accounts(output + f"{b'user'.hex()}\t{b'host'.hex()}\n")


if __name__ == "__main__":
    unittest.main()
