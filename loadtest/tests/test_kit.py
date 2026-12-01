"""Unit tests for the kit's own logic: per-instance state, the ledger, the
agents' environment and the ramp's verdict. Standard library only, no
instance needed:

    python -m unittest discover -s loadtest/tests
"""

from __future__ import annotations

import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "seed"))
sys.path.insert(0, str(HERE.parent / "report"))
sys.path.insert(0, str(HERE.parent / "collect"))
sys.path.insert(0, str(HERE.parent))

import agents  # noqa: E402
import collect  # noqa: E402
import common  # noqa: E402
import gen_logs  # noqa: E402
import production  # noqa: E402
import report  # noqa: E402
import run  # noqa: E402
import seed  # noqa: E402

URL_A = "http://localhost:8080"
URL_B = "http://localhost:8080/other"


class StateTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.env = mock.patch.dict(
            os.environ,
            {
                "LOADTEST_STATE_DIR": self.tmp.name,
                "LOADTEST_BASE_URL": URL_A,
                "LOADTEST_ALLOWED_HOSTS": "localhost",
            },
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def use(self, url: str) -> None:
        os.environ["LOADTEST_BASE_URL"] = url


class InstanceStateTests(StateTestCase):
    def test_normalized_url_makes_the_port_explicit(self) -> None:
        self.assertEqual(common.normalized_url("HTTP://LocalHost/"), "http://localhost:80")
        self.assertEqual(
            common.normalized_url("https://h.example:8443/pt/"), "https://h.example:8443/pt"
        )
        self.assertEqual(common.normalized_url("http://[::1]:8080"), "http://[::1]:8080")

    def test_each_host_and_port_has_its_own_folder(self) -> None:
        self.assertEqual(common.instance_key(URL_A), "localhost-8080")
        self.assertEqual(common.instance_key("http://127.0.0.1:8081"), "127.0.0.1-8081")
        self.assertEqual(common.instance_key("http://[::1]:8080"), "__1-8080")

    def test_state_records_its_url_and_round_trips(self) -> None:
        path = common.write_state("users.json", {"lt-user-001": "x"})
        self.assertEqual(path.parent.name, "localhost-8080")
        self.assertEqual(json.loads(path.read_text())["base_url"], "http://localhost:8080")
        self.assertEqual(common.read_state("users.json"), {"lt-user-001": "x"})

    def test_state_of_another_url_is_refused(self) -> None:
        common.write_state("seeded.json", {"sources": []})
        self.use(URL_B)  # same host and port, so the same folder
        with self.assertRaisesRegex(common.KitError, "another instance's state"):
            common.read_state("seeded.json")
        with self.assertRaisesRegex(common.KitError, "another instance's state"):
            common.write_state("seeded.json", {"sources": []})

    def test_every_command_checks_the_whole_state_first(self) -> None:
        common.write_state("ledger.json", {})
        common.check_state()
        self.use(URL_B)
        with self.assertRaisesRegex(common.KitError, "another instance's state"):
            common.check_state()

    def test_a_file_without_its_url_is_refused(self) -> None:
        folder = common.state_dir()
        (folder / "ledger.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(common.KitError, "doesn't record the instance"):
            common.read_state("ledger.json")

    def test_state_of_the_old_single_instance_layout_is_refused(self) -> None:
        Path(self.tmp.name, "seeded.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(common.KitError, "earlier version of the kit"):
            common.state_dir()

    def test_settings_keep_the_first_original_value_of_each_key(self) -> None:
        client = mock.Mock()
        values = {
            "tail_interval_seconds": 5,
            "explorer_refresh_seconds": 0,
            "concurrency_global": 16,
        }
        client.get.side_effect = lambda path: dict(values)
        common.change_settings(client, {"tail_interval_seconds": 2})
        values["tail_interval_seconds"] = 2
        common.change_settings(client, {"tail_interval_seconds": 3, "concurrency_global": 32})
        self.assertEqual(
            common.read_state(common.SETTINGS_STATE),
            {"tail_interval_seconds": 5, "concurrency_global": 16},
        )
        with self.assertRaisesRegex(common.KitError, "unknown System settings"):
            common.change_settings(client, {"no_such_setting": 1})


class LedgerTests(StateTestCase):
    def test_creates_and_records_a_missing_object(self) -> None:
        ledger = seed.Ledger()
        item, created = seed.claim(
            ledger, "customers", "lt-customer-01", [], lambda: {"id": 7, "name": "lt-customer-01"}
        )
        self.assertTrue(created)
        self.assertEqual(item["id"], 7)
        self.assertEqual(seed.Ledger().owned("customers"), {"lt-customer-01": 7})

    def test_reuses_its_own_object(self) -> None:
        ledger = seed.Ledger()
        ledger.record("users", "lt-user-001", 3)
        current = [{"id": 3, "username": "lt-user-001", "active": False}]
        item, created = seed.claim(ledger, "users", "lt-user-001", current, self.fail)
        self.assertFalse(created)
        self.assertEqual(item["id"], 3)

    def test_never_adopts_an_object_it_did_not_create(self) -> None:
        current = [{"id": 9, "username": "lt-user-001", "active": True}]
        with self.assertRaisesRegex(common.KitError, "never adopts.*LOADTEST_PREFIX"):
            seed.claim(seed.Ledger(), "users", "lt-user-001", current, self.fail)

    def test_refuses_when_its_object_was_renamed(self) -> None:
        ledger = seed.Ledger()
        ledger.record("sources", "lt-ssh-001", 4)
        current = [{"id": 4, "name": "production-ssh"}]
        with self.assertRaisesRegex(common.KitError, "is now named"):
            seed.claim(ledger, "sources", "lt-ssh-001", current, self.fail)

    def test_recreates_an_object_removed_outside_the_kit(self) -> None:
        ledger = seed.Ledger()
        ledger.record("roles", "lt-role", 5)
        item, created = seed.claim(
            ledger, "roles", "lt-role", [], lambda: {"id": 6, "name": "lt-role"}
        )
        self.assertTrue(created)
        self.assertEqual(seed.Ledger().owned("roles"), {"lt-role": 6})

    def test_clean_only_touches_ledger_objects_with_the_exact_name(self) -> None:
        ledger = seed.Ledger()
        ledger.record("sources", "lt-ssh-001", 1)
        ledger.record("sources", "lt-ssh-002", 2)
        ledger.record("sources", "lt-smb-001", 3)
        current = [
            {"id": 1, "name": "lt-ssh-001", "is_system": False},
            {"id": 2, "name": "lt-ssh-002-renamed", "is_system": False},
            {"id": 10, "name": "lt-ssh-003", "is_system": False},  # not the kit's
        ]
        with mock.patch("sys.stderr"):
            owned = seed._owned_items(ledger, "sources", current)
        self.assertEqual([item["id"] for _, item in owned], [1])
        self.assertEqual(seed.Ledger().owned("sources"), {"lt-ssh-001": 1})

    def test_apply_refuses_before_creating_anything(self) -> None:
        profile = {"customers": 1, "folders_per_customer": 1, "users": 2, "sources": {"ssh": 1}}
        ledger = seed.Ledger()
        ledger.record("users", "lt-user-001", 1)
        lists = {
            "/customers": [],
            "/folders": [],
            "/sources": [],
            "/roles": [],
            "/users": [
                {"id": 1, "username": "lt-user-001"},
                {"id": 2, "username": "lt-user-002"},
            ],
            "/alerts": [],
        }
        client = mock.Mock()
        client.get.side_effect = lambda path: lists[path]
        with self.assertRaisesRegex(common.KitError, r"nothing seeded: .*lt-user-002 \(id 2\)"):
            seed.preflight(client, ledger, profile)
        client.post.assert_not_called()
        lists["/users"].pop()
        seed.preflight(client, ledger, profile)  # only its own user: fine

    def test_patterns_are_exact(self) -> None:
        self.assertTrue(seed.patterns()["sources"].match("lt-agent-012"))
        self.assertFalse(seed.patterns()["sources"].match("lt-ssh-01"))
        self.assertFalse(seed.patterns()["sources"].match("lt-ssh-001-prod"))
        self.assertFalse(seed.patterns()["users"].match("lt-user-001x"))
        self.assertFalse(seed.patterns()["roles"].match("lt-roles"))
        with self.assertRaises(common.KitError):
            seed.Ledger().record("users", "lt-admin", 1)


class PrefixTests(StateTestCase):
    def test_the_prefix_names_everything_and_is_checked(self) -> None:
        os.environ["LOADTEST_PREFIX"] = "lt2"
        names = seed.planned_names(
            {"customers": 1, "folders_per_customer": 1, "users": 1, "sources": {"smb": 1}}
        )
        self.assertEqual(
            names,
            {
                "customers": ["lt2-customer-01"],
                "folders": ["lt2-c01-folder-01"],
                "sources": ["lt2-smb-001"],
                "roles": ["lt2-role"],
                "users": ["lt2-user-001"],
                "alerts": [],
            },
        )
        self.assertTrue(seed.patterns()["users"].match("lt2-user-001"))
        self.assertFalse(seed.patterns()["users"].match("lt-user-001"))
        for bad in ("LT", "lt-", "2lt", "lt.x", "a" * 17, ""):
            os.environ["LOADTEST_PREFIX"] = bad
            with self.assertRaisesRegex(common.KitError, "LOADTEST_PREFIX"):
                common.prefix()

    def test_each_prefix_has_its_own_part_of_the_ledger(self) -> None:
        seed.Ledger().record("users", "lt-user-001", 1)
        os.environ["LOADTEST_PREFIX"] = "lt2"
        ledger = seed.Ledger()
        self.assertEqual(ledger.owned("users"), {})
        self.assertEqual(ledger.other_prefixes(), ["lt"])
        ledger.record("users", "lt2-user-001", 7)
        with self.assertRaises(common.KitError):
            ledger.record("users", "lt-user-002", 8)  # not a name of this prefix
        data = common.read_state("ledger.json")
        self.assertEqual(data["lt"]["users"], {"lt-user-001": 1})
        self.assertEqual(data["lt2"]["users"], {"lt2-user-001": 7})

    def test_a_ledger_from_before_prefixes_belongs_to_lt(self) -> None:
        common.write_state("ledger.json", {"users": {"lt-user-001": 3}, "roles": {}})
        self.assertEqual(seed.Ledger().owned("users"), {"lt-user-001": 3})


class FakeApi:
    """Just enough of PerchTail's API for `seed.py clean`: lists, PATCH and
    DELETE, a 409 for a role still held by a user, and failures on demand."""

    NO_ACCESS = 2

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.fail: set[tuple[str, str]] = set()
        self.settings = {"tail_interval_seconds": 2, "source_check_minutes": 1, "theme": "x"}
        self.items = {
            "/customers": [{"id": 1, "name": "lt-customer-01"}, {"id": 9, "name": "prod"}],
            "/folders": [
                {"id": 1, "name": "lt-c01-folder-01", "customer_id": 1, "parent_folder_id": None}
            ],
            "/sources": [
                {"id": 1, "name": "lt-ssh-001", "is_system": False},
                {"id": 2, "name": "lt-ssh-002", "is_system": False},
                {"id": 3, "name": "lt-ssh-003", "is_system": False},  # not the kit's
            ],
            "/roles": [
                {"id": 1, "name": "Super Admin", "is_builtin": True, "is_super_admin": True},
                {"id": 2, "name": "No Access", "is_builtin": True, "is_super_admin": False},
                {"id": 5, "name": "lt-role", "is_builtin": False, "is_super_admin": False},
            ],
            "/users": [
                {"id": 1, "username": "admin", "active": True, "role_id": 1},
                {"id": 11, "username": "lt-user-001", "active": True, "role_id": 5},
                {"id": 12, "username": "lt-user-002", "active": True, "role_id": 5},
            ],
            "/alerts": [],
        }

    def _check(self, method: str, path: str) -> None:
        self.calls.append((method, path))
        if (method, path) in self.fail:
            raise common.ApiError(method, path, 500, "boom")

    def get(self, path: str, **_kw):
        if path == "/system-settings":
            return dict(self.settings)
        if path == "/monitoring/token":
            return {"configured": True}
        return [dict(item) for item in self.items[path]]

    def patch(self, path: str, body: dict, **_kw):
        self._check("PATCH", path)
        if path == "/system-settings":
            self.settings.update(body)
            return dict(self.settings)
        collection, object_id = path.rsplit("/", 1)
        for item in self.items[collection]:
            if item["id"] == int(object_id):
                item.update(body)
                return dict(item)
        raise common.ApiError("PATCH", path, 404, "not found")

    def delete(self, path: str, **_kw):
        self._check("DELETE", path)
        collection, object_id = path.rsplit("/", 1)
        if collection == "/roles" and any(
            u["role_id"] == int(object_id) for u in self.items["/users"]
        ):
            raise common.ApiError("DELETE", path, 409, "role still assigned")
        for item in self.items[collection]:
            if item["id"] == int(object_id):
                if collection == "/users":
                    item["active"] = False  # users are only deactivated
                else:
                    self.items[collection].remove(item)
                return None
        raise common.ApiError("DELETE", path, 404, "not found")


class CleanTests(StateTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.api = FakeApi()
        patcher = mock.patch.object(seed, "admin_client", return_value=self.api)
        patcher.start()
        self.addCleanup(patcher.stop)
        ledger = seed.Ledger()
        for kind, name, object_id in (
            ("customers", "lt-customer-01", 1),
            ("folders", "lt-c01-folder-01", 1),
            ("sources", "lt-ssh-001", 1),
            ("sources", "lt-ssh-002", 2),
            ("roles", "lt-role", 5),
            ("users", "lt-user-001", 11),
            ("users", "lt-user-002", 12),
        ):
            ledger.record(kind, name, object_id)
        common.write_state(
            common.SETTINGS_STATE, {"tail_interval_seconds": 5, "source_check_minutes": 1}
        )
        common.write_state("seeded.json", {"sources": []})
        self.args = mock.Mock(files=False)

    def clean(self) -> None:
        with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            seed.cmd_clean(self.args)

    def test_cleans_only_its_objects_in_order(self) -> None:
        self.clean()
        calls = self.api.calls
        self.assertEqual(
            [c for c in calls if c[0] == "DELETE"],
            [
                ("DELETE", "/sources/1"),
                ("DELETE", "/sources/2"),
                ("DELETE", "/folders/1"),
                ("DELETE", "/customers/1"),
                ("DELETE", "/users/11"),
                ("DELETE", "/users/12"),
                ("DELETE", "/roles/5"),
            ],
        )
        # Users go to No Access before the role they held is deleted.
        self.assertLess(calls.index(("PATCH", "/users/12")), calls.index(("DELETE", "/roles/5")))
        self.assertEqual([s["id"] for s in self.api.items["/sources"]], [3])
        self.assertEqual([c["id"] for c in self.api.items["/customers"]], [9])
        users = {u["username"]: u for u in self.api.items["/users"]}
        self.assertEqual(users["lt-user-001"]["role_id"], FakeApi.NO_ACCESS)
        self.assertFalse(users["lt-user-001"]["active"])
        self.assertTrue(users["admin"]["active"])
        self.assertEqual(self.api.settings["tail_interval_seconds"], 5)
        self.assertEqual(self.api.settings["theme"], "x")
        ledger = seed.Ledger()
        self.assertEqual(ledger.owned("sources"), {})
        self.assertEqual(set(ledger.owned("users")), {"lt-user-001", "lt-user-002"})
        self.assertIsNone(common.read_state("seeded.json"))

    def test_a_failure_is_reported_and_the_rest_goes_on(self) -> None:
        self.api.fail = {("DELETE", "/sources/1"), ("PATCH", "/users/11")}
        with self.assertRaisesRegex(common.KitError, "clean incomplete, 3 problem") as caught:
            self.clean()
        message = str(caught.exception)
        self.assertIn("source 'lt-ssh-001': 500 boom", message)
        self.assertIn("user 'lt-user-001': 500 boom", message)
        # lt-user-001 still holds the role, so PerchTail refuses to delete it.
        self.assertIn("role 'lt-role': 409", message)
        self.assertIn(("DELETE", "/sources/2"), self.api.calls)
        self.assertIn(("DELETE", "/users/12"), self.api.calls)
        self.assertEqual(self.api.settings["tail_interval_seconds"], 5)
        ledger = seed.Ledger()
        self.assertEqual(ledger.owned("sources"), {"lt-ssh-001": 1})
        self.assertEqual(ledger.owned("roles"), {"lt-role": 5})

    def test_removes_the_windows_bundle_with_the_agents_tokens(self) -> None:
        common.write_state("agent-tokens.json", {"lt-agent-001": "secret"})
        bundle = common.state_dir() / seed.WINDOWS_AGENTS_DIR
        bundle.mkdir()
        (bundle / "start-agents.ps1").write_text("$env:PERCHTAIL_AGENT_TOKEN = 'x'", "utf-8")
        self.clean()
        self.assertFalse(bundle.exists())
        self.assertIsNone(common.read_state("agent-tokens.json"))

    def test_removes_a_restore_copy_left_in_the_container(self) -> None:
        common.write_state(
            common.RESTORE_STATE, {"container": "perchtail-1", "dir": "/tmp/lt-restore-Ab12Cd"}
        )
        done = mock.Mock(returncode=0, stderr="")
        with mock.patch.object(seed.subprocess, "run", return_value=done) as run_:
            self.clean()
        command = run_.call_args.args[0]
        self.assertEqual(command[:5], ["docker", "exec", "-u", "perchtail", "perchtail-1"])
        self.assertIn("rm -rf /tmp/lt-restore-Ab12Cd ", command[-1])
        self.assertIsNone(common.read_state(common.RESTORE_STATE))

    def test_never_removes_a_recorded_path_that_isnt_a_restore_copy(self) -> None:
        common.write_state(common.RESTORE_STATE, {"container": "perchtail-1", "dir": "/data"})
        with (
            mock.patch.object(seed.subprocess, "run") as run_,
            self.assertRaisesRegex(common.KitError, "restore copy"),
        ):
            self.clean()
        run_.assert_not_called()

    def test_main_exits_non_zero_when_clean_is_incomplete(self) -> None:
        self.api.fail = {("DELETE", "/sources/2")}
        with (
            mock.patch.object(sys, "argv", ["seed.py", "clean"]),
            mock.patch("sys.stdout"),
            mock.patch("sys.stderr"),
            self.assertRaises(SystemExit) as caught,
        ):
            seed.main()
        self.assertNotEqual(caught.exception.code, 0)


class RestoreCopyTests(StateTestCase):
    """The matrix's restore runs only into a copy the kit made and recorded:
    never over the live database, whatever paths the container sets."""

    COPY = {"container": "perchtail-1", "dir": "/tmp/lt-restore-Ab12Cd"}

    def test_every_path_the_restore_writes_is_inside_the_copy(self) -> None:
        env = common.restore_env("perchtail-1", self.COPY)
        self.assertEqual(env["DATA_DIR"], "/tmp/lt-restore-Ab12Cd")
        self.assertEqual(env["DATABASE_URL"], "sqlite:////tmp/lt-restore-Ab12Cd/perchtail.db")
        self.assertEqual(env["CREDENTIAL_SALT_PATH"], "/tmp/lt-restore-Ab12Cd/credential_salt")
        self.assertEqual(env["SSH_KNOWN_HOSTS_PATH"], "/tmp/lt-restore-Ab12Cd/ssh_known_hosts")
        self.assertTrue(env["BACKUP_DIR"].startswith("/tmp/lt-restore-Ab12Cd"))

    def test_the_copy_is_required(self) -> None:
        with self.assertRaisesRegex(common.KitError, "no restore copy recorded"):
            common.restore_env("perchtail-1", None)
        with self.assertRaisesRegex(common.KitError, "no restore copy recorded"):
            common.restore_env("perchtail-other", self.COPY)
        with self.assertRaisesRegex(common.KitError, "no restore copy recorded"):
            common.restore_env("", {"container": "", "dir": "/tmp/lt-restore-Ab12Cd"})

    def test_a_copy_the_kit_didnt_make_is_refused(self) -> None:
        for path in ("/data", "/data/db", "/tmp/lt-restore", "/tmp/lt-restore-Ab12Cd/../x", ""):
            with self.assertRaisesRegex(common.KitError, "isn't a restore copy"):
                common.restore_env("perchtail-1", {"container": "perchtail-1", "dir": path})
            with self.assertRaises(common.KitError):
                common.restore_cleanup(path)

    def test_the_restore_is_off_unless_asked_for(self) -> None:
        args = mock.Mock(profile="protocol_matrix-mini", pid=None, container="c", db="/d")
        with mock.patch.dict(os.environ, {"LOADTEST_RESTORE_TEST": ""}):
            self.assertNotIn("--restore-test", run.matrix_command(args, Path("out")))
        with mock.patch.dict(os.environ, {"LOADTEST_RESTORE_TEST": "1"}):
            self.assertIn("--restore-test", run.matrix_command(args, Path("out")))


class SettingsTests(StateTestCase):
    def test_restore_puts_back_only_the_keys_that_differ(self) -> None:
        common.write_state(common.SETTINGS_STATE, {"a": 1, "b": 2})
        client = mock.Mock()
        client.get.return_value = {"a": 5, "b": 2, "c": 9}
        with mock.patch("sys.stdout"):
            seed.restore_settings(client)
        client.patch.assert_called_once_with("/system-settings", {"a": 1})
        self.assertIsNone(common.read_state(common.SETTINGS_STATE))

    def test_saved_values_stay_when_the_restore_fails(self) -> None:
        common.write_state(common.SETTINGS_STATE, {"a": 1})
        client = mock.Mock()
        client.get.return_value = {"a": 5}
        client.patch.side_effect = common.ApiError("PATCH", "/system-settings", 500, "boom")
        with self.assertRaises(common.ApiError):
            seed.restore_settings(client)
        self.assertEqual(common.read_state(common.SETTINGS_STATE), {"a": 1})

    def test_a_phase_setting_goes_back_for_the_phases_after_it(self) -> None:
        profile = {
            "settings": {"tail_interval_seconds": 2},
            "phases": [
                {"name": "a", "settings": {"concurrency_global": 32}},
                {"name": "b"},
                {"name": "c", "settings": {"tail_interval_seconds": 5}},
            ],
        }
        common.write_state(
            common.SETTINGS_STATE, {"tail_interval_seconds": 3, "concurrency_global": 16}
        )
        phases = profile["phases"]
        self.assertEqual(
            run.phase_settings(profile, phases[0]),
            {"tail_interval_seconds": 2, "concurrency_global": 32},
        )
        self.assertEqual(
            run.phase_settings(profile, phases[1]),
            {"tail_interval_seconds": 2, "concurrency_global": 16},
        )
        self.assertEqual(
            run.phase_settings(profile, phases[2]),
            {"tail_interval_seconds": 5, "concurrency_global": 16},
        )
        self.assertEqual(
            run.phase_settings(profile, {}),
            {"tail_interval_seconds": 2, "concurrency_global": 16},
        )


class AlertsApi(FakeApi):
    """FakeApi with POST /alerts, refused (409) while alerts are off, as
    PerchTail does from 1.0."""

    def __init__(self, alerts_enabled: bool) -> None:
        super().__init__()
        self.settings["alerts_enabled"] = alerts_enabled

    def post(self, path: str, body: dict, **_kw):
        self._check("POST", path)
        if path == "/alerts" and not self.settings["alerts_enabled"]:
            raise common.ApiError("POST", path, 409, "Alerts are turned off.")
        item = {"id": 100 + len(self.items[path]), **body}
        self.items[path].append(item)
        return dict(item)


class AlertsSwitchTests(StateTestCase):
    PROFILE = {"production": {"alerts": 2}}
    SOURCES = [
        {"id": 1, "name": "lt-ssh-001", "protocol": "ssh"},
        {"id": 2, "name": "lt-ssh-002", "protocol": "ssh"},
    ]

    def setUp(self) -> None:
        super().setUp()
        os.environ["LOADTEST_ALERT_WEBHOOK_URL"] = "https://hooks.example.com/lt"

    def apply_alerts(self, api: AlertsApi, profile: dict) -> dict:
        with mock.patch("sys.stdout"):
            return seed.ensure_alerts(api, seed.Ledger(), profile, self.SOURCES)

    def test_alerts_are_turned_on_to_create_them_and_clean_turns_them_off(self) -> None:
        api = AlertsApi(alerts_enabled=False)
        self.assertEqual(self.apply_alerts(api, self.PROFILE), {"created": 2})
        self.assertEqual([a["name"] for a in api.items["/alerts"]], ["lt-alert-01", "lt-alert-02"])
        self.assertTrue(api.settings["alerts_enabled"])
        self.assertEqual(common.read_state(common.SETTINGS_STATE), {"alerts_enabled": False})
        with mock.patch("sys.stdout"):
            seed.restore_settings(api)
        self.assertFalse(api.settings["alerts_enabled"])
        self.assertIsNone(common.read_state(common.SETTINGS_STATE))

    def test_alerts_already_on_are_left_alone(self) -> None:
        api = AlertsApi(alerts_enabled=True)
        self.assertEqual(self.apply_alerts(api, self.PROFILE), {"created": 2})
        self.assertNotIn(("PATCH", "/system-settings"), api.calls)
        self.assertIsNone(common.read_state(common.SETTINGS_STATE))

    def test_a_profile_without_alerts_doesnt_touch_the_setting(self) -> None:
        api = AlertsApi(alerts_enabled=False)
        self.assertEqual(self.apply_alerts(api, {"production": {}}), {"created": 0})
        self.assertFalse(api.settings["alerts_enabled"])
        self.assertNotIn(("PATCH", "/system-settings"), api.calls)

    def test_no_webhook_means_no_alerts_and_no_change(self) -> None:
        del os.environ["LOADTEST_ALERT_WEBHOOK_URL"]
        api = AlertsApi(alerts_enabled=False)
        self.assertEqual(self.apply_alerts(api, self.PROFILE)["created"], 0)
        self.assertFalse(api.settings["alerts_enabled"])


class SourceHostTests(StateTestCase):
    def test_sources_are_spread_over_the_hosts_round_robin(self) -> None:
        os.environ["LOADTEST_SSH_HOSTS"] = "ssh-a, ssh-b:2222"
        specs = [seed.source_spec({}, "ssh", i) for i in range(3)]
        self.assertEqual(
            [(s["host"], s["port"]) for s in specs], [("ssh-a", 22), ("ssh-b", 2222), ("ssh-a", 22)]
        )

    def test_profile_hosts_apply_when_the_variable_is_unset(self) -> None:
        profile = {"hosts": {"smb": ["smb-a", "[fd00::5]:1445"]}}
        specs = [seed.source_spec(profile, "smb", i) for i in range(2)]
        self.assertEqual(
            [(s["host"], s["port"]) for s in specs], [("smb-a", 445), ("fd00::5", 1445)]
        )

    def test_default_is_the_local_test_server(self) -> None:
        self.assertEqual(seed.source_spec({}, "ssh", 5)["host"], "lt-ssh")


class LogFilesTests(StateTestCase):
    def test_clean_files_needs_the_marker_and_keeps_other_files(self) -> None:
        root = common.logs_dir()
        (root / "shared").mkdir()
        (root / "mine.txt").write_text("keep", encoding="utf-8")
        with mock.patch("sys.stderr"):
            seed.clean_files()
        self.assertTrue((root / "shared").exists())
        (root / seed.LOGS_MARKER).write_text("x", encoding="utf-8")
        seed.clean_files()
        self.assertFalse((root / "shared").exists())
        self.assertTrue((root / "mine.txt").exists())

    def _small_profile(self) -> Path:
        path = Path(self.tmp.name) / "small-test.json"
        path.write_text(
            json.dumps(
                {
                    "name": "small-test",
                    "files": {"sizes_kb": [1, 2], "gz": 1, "zip": 1, "growing": 1},
                    "agents": {"running": 1, "stopped": 0},
                }
            ),
            encoding="utf-8",
        )
        return path

    def test_generate_out_needs_no_instance(self) -> None:
        profile = self._small_profile()
        out = Path(self.tmp.name) / "served"
        del os.environ["LOADTEST_BASE_URL"]
        del os.environ["LOADTEST_ALLOWED_HOSTS"]
        argv = ["gen_logs.py", "generate", "--profile", str(profile), "--out", str(out)]
        with mock.patch.object(sys, "argv", argv), mock.patch("sys.stdout"):
            gen_logs.main()
        self.assertTrue((out / "app-01" / "service-1k-1.log").exists())
        self.assertTrue((out / "live" / "live-1.log").exists())
        self.assertFalse(list(Path(self.tmp.name).rglob("catalog.json")))
        self.assertFalse((common.logs_dir() / gen_logs.LOGS_MARKER).exists())

    def test_generate_without_out_and_catalog_still_need_the_instance(self) -> None:
        profile = self._small_profile()
        del os.environ["LOADTEST_BASE_URL"]
        for command in (["generate"], ["catalog"]):
            argv = ["gen_logs.py", *command, "--profile", str(profile)]
            with (
                self.subTest(command=command[0]),
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(gen_logs, "fail", side_effect=SystemExit(1)) as failed,
                self.assertRaises(SystemExit),
            ):
                gen_logs.main()
            self.assertIn("LOADTEST_BASE_URL is required", failed.call_args.args[0])


class ProtocolFilterTests(StateTestCase):
    """--protocols on generate and write: a test server gets only the trees
    of the protocols it serves."""

    def setUp(self) -> None:
        super().setUp()
        self.profile_path = Path(self.tmp.name) / "prod-test.json"
        self.profile_path.write_text(
            json.dumps(
                {
                    "name": "prod-test",
                    "sources": {"ssh": 2, "smb": 1, "local": 0, "winrm": 2},
                    "agents": {"running": 1, "stopped": 0, "windows": 0},
                    "files": {"sizes_kb": [1], "growing": 0},
                    "production": {
                        "tree": {
                            "app_folders": 1,
                            "rotated": 1,
                            "rotated_kb": [1],
                            "large_every": 2,
                            "large_mb": 0.01,
                        },
                        "rate_classes": {
                            "calm": {"share": 0.7, "kb_s": [2, 8], "rotate_mb": 1},
                            "moving": {"share": 0.25, "kb_s": [100, 300], "rotate_mb": 1},
                            "intense": {"share": 0.05, "daily_size_gb": 0.001},
                        },
                    },
                    "phases": [
                        {"name": "production", "duration": "1m", "scenarios": ["production"]}
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.profile = common.load_profile(str(self.profile_path))
        self.sources = gen_logs.production_sources(self.profile)
        self.out = Path(self.tmp.name) / "served"

    def names(self, *protocols: str) -> set[str]:
        return {s["name"] for s in self.sources if s["protocol"] in protocols}

    def run_main(self, *extra: str) -> mock.MagicMock:
        argv = ["gen_logs.py", *extra, "--profile", str(self.profile_path), "--out", str(self.out)]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch("sys.stdout"),
            mock.patch.object(gen_logs, "_check_disk") as check_disk,
        ):
            gen_logs.main()
        return check_disk

    def written_trees(self) -> set[str]:
        return {p.name for p in (self.out / "prod").iterdir()}

    def writer_trees(self, *extra: str) -> set[str]:
        argv = [
            "gen_logs.py",
            "write",
            "--profile",
            str(self.profile_path),
            "--phase",
            "production",
            "--out",
            str(self.out),
            *extra,
        ]
        with (
            mock.patch.object(sys, "argv", argv),
            mock.patch("sys.stdout"),
            mock.patch.object(gen_logs.growing_files, "run_writer") as run_writer,
        ):
            gen_logs.main()
        return {e["tree"] for e in run_writer.call_args.args[0]}

    def test_generate_writes_only_the_chosen_protocols_trees(self) -> None:
        check_disk = self.run_main("generate", "--protocols", "winrm")
        self.assertEqual(self.written_trees(), self.names("winrm"))
        self.assertEqual(check_disk.call_args.args[1], {"winrm"})
        # Among the sources the writer grows on a test server, as it rates them.
        self.assertEqual(
            check_disk.call_args.args[2], [s for s in self.sources if s["protocol"] != "agent"]
        )

    def test_generate_without_protocols_writes_every_server_tree(self) -> None:
        check_disk = self.run_main("generate")
        self.assertEqual(self.written_trees(), self.names("ssh", "smb", "winrm"))
        self.assertIsNone(check_disk.call_args.args[1])
        self.assertIsNone(check_disk.call_args.args[2])

    def test_check_disk_counts_only_the_chosen_protocols(self) -> None:
        winrm = production.disk_needed(self.profile, self.sources, {"winrm"})
        everything = production.disk_needed(self.profile, self.sources)
        self.assertGreater(winrm, 0)
        self.assertLess(winrm, everything)
        # Each source's share is the same as among all of them: the parts add up.
        parts = sum(
            production.disk_needed(self.profile, self.sources, {p})
            for p in ("ssh", "smb", "winrm", "agent")
        )
        self.assertEqual(parts, everything)
        for protocols, needed in ((None, everything), ({"winrm"}, winrm)):
            with (
                self.subTest(protocols=protocols),
                mock.patch.object(gen_logs.growing_files, "disk_needed", return_value=0),
                mock.patch.object(gen_logs.shutil, "disk_usage") as usage,
                mock.patch("sys.stdout"),
                self.assertRaises(common.KitError) as raised,
            ):
                usage.return_value.free = 0
                gen_logs._check_disk(self.profile, protocols)
            self.assertIn(f"{needed / 1024**3:.1f} GiB", str(raised.exception))

    def test_write_grows_only_the_chosen_protocols_logs(self) -> None:
        self.assertEqual(self.writer_trees("--protocols", "ssh,smb"), self.names("ssh", "smb"))
        self.assertEqual(self.writer_trees(), self.names("ssh", "smb", "winrm"))

    def test_write_keeps_each_sources_rate_when_filtered(self) -> None:
        shared, agents_dir = self.out, Path(self.tmp.name) / "agents"
        servers = [s for s in self.sources if s["protocol"] != "agent"]
        kinds = {
            e["tree"]: e["kind"]
            for e in production.writer_entries(self.profile, servers, shared, agents_dir)
        }
        filtered = production.writer_entries(self.profile, servers, shared, agents_dir, {"smb"})
        self.assertEqual({e["tree"] for e in filtered}, self.names("smb"))
        for entry in filtered:
            self.assertEqual(entry["kind"], kinds[entry["tree"]])

    def test_a_protocol_the_profile_lacks_is_a_clear_error(self) -> None:
        for command in (["generate"], ["write", "--phase", "production"]):
            argv = [
                "gen_logs.py",
                *command,
                "--profile",
                str(self.profile_path),
                "--out",
                str(self.out),
                "--protocols",
                "ssh,ftp",
            ]
            with (
                self.subTest(command=command[0]),
                mock.patch.object(sys, "argv", argv),
                mock.patch.object(gen_logs, "fail", side_effect=SystemExit(1)) as failed,
                self.assertRaises(SystemExit),
            ):
                gen_logs.main()
            message = failed.call_args.args[0]
            self.assertIn("no ftp sources", message)
            self.assertIn("agent, smb, ssh, winrm", message)
            self.assertFalse(self.out.exists())

    def test_protocols_needs_a_profile_with_production_trees(self) -> None:
        path = Path(self.tmp.name) / "plain.json"
        path.write_text(
            json.dumps({"name": "plain", "sources": {"ssh": 1}, "files": {"sizes_kb": [1]}}),
            encoding="utf-8",
        )
        argv = ["gen_logs.py", "generate", "--profile", str(path), "--out", str(self.out)]
        with (
            mock.patch.object(sys, "argv", [*argv, "--protocols", "ssh"]),
            mock.patch.object(gen_logs, "fail", side_effect=SystemExit(1)) as failed,
            self.assertRaises(SystemExit),
        ):
            gen_logs.main()
        self.assertIn("has none", failed.call_args.args[0])


class _Handler(http.server.BaseHTTPRequestHandler):
    """Answers like the test sets it up, and records what it was sent."""

    def do_GET(self) -> None:  # noqa: N802
        server = self.server
        server.seen.append(self.headers.get("Authorization"))  # type: ignore[attr-defined]
        status, headers, body = server.reply  # type: ignore[attr-defined]
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


class CollectorHealthTests(unittest.TestCase):
    def _server(self, status: int, headers: dict, body: bytes = b"") -> str:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        server.seen, server.reply = [], (status, headers, body)  # type: ignore[attr-defined]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.servers = getattr(self, "servers", []) + [server]
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_reads_the_health_report_with_the_token(self) -> None:
        url = self._server(200, {"Content-Type": "application/json"}, b'{"status": "ok"}')
        self.assertEqual(collect.read_health(url, "tok"), {"status": "ok"})
        self.assertEqual(self.servers[0].seen, ["Bearer tok"])

    def test_a_redirect_is_an_error_and_the_token_stays_put(self) -> None:
        other = self._server(200, {"Content-Type": "application/json"}, b'{"status": "ok"}')
        url = self._server(302, {"Location": f"{other}/monitoring/health"})
        with self.assertRaisesRegex(common.KitError, r"redirect \(HTTP 302 to http://127"):
            collect.read_health(url, "tok")
        self.assertEqual(self.servers[1].seen, ["Bearer tok"])
        self.assertEqual(self.servers[0].seen, [])

    def test_other_errors_read_as_unreachable(self) -> None:
        url = self._server(401, {})
        self.assertIsNone(collect.read_health(url, "tok"))
        self.assertEqual(collect.health_fields(None)["health_status"], "unreachable")


MEMORY_STAT_V2 = """anon 314572800
file 1073741824
kernel 20971520
shmem 4096
file_mapped 1048576
active_anon 209715200
inactive_anon 104857600
active_file 805306368
inactive_file 268435456
"""

MEMORY_STAT_V1 = """cache 1073741824
rss 314572800
shmem 4096
active_file 805306368
inactive_file 268435456
total_cache 2147483648
total_rss 629145600
total_shmem 8192
total_active_file 1610612736
total_inactive_file 536870912
"""

PROC_STATUS = """Name:\tuvicorn
Pid:\t1
VmRSS:\t  250000 kB
RssAnon:\t  200000 kB
RssFile:\t   49000 kB
RssShmem:\t    1000 kB
Threads:\t42
"""


class CollectorMemoryTests(unittest.TestCase):
    def test_cgroup_v2_memory_stat(self) -> None:
        self.assertEqual(
            collect.parse_memory_stat(MEMORY_STAT_V2),
            {
                "mem_anon_bytes": 300 * 1024**2,
                "mem_file_bytes": 1024**3,
                "mem_active_file_bytes": 768 * 1024**2,
                "mem_inactive_file_bytes": 256 * 1024**2,
                "mem_shmem_bytes": 4096,
            },
        )

    def test_cgroup_v1_memory_stat_takes_the_hierarchys_totals(self) -> None:
        self.assertEqual(
            collect.parse_memory_stat(MEMORY_STAT_V1),
            {
                "mem_anon_bytes": 600 * 1024**2,
                "mem_file_bytes": 2 * 1024**3,
                "mem_active_file_bytes": 1536 * 1024**2,
                "mem_inactive_file_bytes": 512 * 1024**2,
                "mem_shmem_bytes": 8192,
            },
        )
        own = "\n".join(line for line in MEMORY_STAT_V1.splitlines() if "total_" not in line)
        self.assertEqual(collect.parse_memory_stat(own)["mem_anon_bytes"], 300 * 1024**2)

    def test_missing_memory_stat_leaves_the_columns_empty(self) -> None:
        self.assertEqual(set(collect.parse_memory_stat("").values()), {None})
        self.assertEqual(
            collect.parse_proc_status(""), {"rss_anon_bytes": None, "rss_file_bytes": None}
        )

    def test_proc_status(self) -> None:
        self.assertEqual(
            collect.parse_proc_status(PROC_STATUS),
            {"rss_anon_bytes": 200000 * 1024, "rss_file_bytes": 49000 * 1024},
        )

    def test_the_containers_script_output(self) -> None:
        out = (
            "1048576\n4096\n8192\n42\n@@memory.stat\n"
            + MEMORY_STAT_V2
            + "@@status\n"
            + PROC_STATUS
        )
        row = collect.parse_disk_output(out)
        self.assertEqual(
            (row["scratch_bytes"], row["db_bytes"], row["wal_bytes"], row["audit_rows"]),
            (1048576, 4096, 8192, 42),
        )
        self.assertEqual(row["mem_anon_bytes"], 300 * 1024**2)
        self.assertEqual(row["rss_anon_bytes"], 200000 * 1024)
        # No database, no cgroup file: empty columns, not a failed sample.
        row = collect.parse_disk_output("1048576\n\n\n\n@@memory.stat\n@@status\n")
        self.assertEqual(
            (row["db_bytes"], row["mem_anon_bytes"], row["rss_anon_bytes"]), (None, None, None)
        )
        sampler = collect.DockerSampler("perchtail", "/data/scratch", "/data/db/perchtail.db")
        with mock.patch.object(collect.subprocess, "run") as run_:
            run_.return_value = mock.Mock(stdout=out)
            self.assertEqual(sampler.disk()["rss_file_bytes"], 49000 * 1024)
        script = run_.call_args.args[0][-1]
        self.assertIn("/sys/fs/cgroup/memory.stat", script)
        self.assertIn("/sys/fs/cgroup/memory/memory.stat", script)
        self.assertIn("/proc/1/status", script)
        self.assertTrue(set(row) <= set(collect.FIELDS))

    def test_the_k6_container(self) -> None:
        line = json.dumps(
            {
                "CPUPerc": "187.5%",
                "MemUsage": "1.5GiB / 18GiB",
                "NetIO": "1MB / 2MB",
                "PIDs": "30",
            }
        )
        with mock.patch.object(collect.subprocess, "run") as run_:
            run_.return_value = mock.Mock(stdout=line + "\n")
            self.assertEqual(
                collect.k6_fields("lt-k6"),
                {"k6_cpu_percent": 187.5, "k6_mem_bytes": int(1.5 * 1024**3)},
            )
            # Before it starts and after it ends, docker stats prints nothing.
            run_.return_value = mock.Mock(stdout="")
            self.assertEqual(collect.k6_fields("lt-k6"), {})
        self.assertIn("k6_cpu_percent", collect.FIELDS)
        self.assertIn("k6_mem_bytes", collect.FIELDS)

    def test_k6_gets_a_tighter_garbage_collector_unless_one_is_set(self) -> None:
        with (
            mock.patch.object(run, "state_dir", return_value=Path("/state")),
            mock.patch.object(run, "allowed_hosts", return_value={"localhost"}),
            mock.patch.dict(os.environ, {}, clear=False),
        ):
            os.environ.pop("GOGC", None)
            for mode in ("docker", "native"):
                cmd, env = run.k6_command(
                    mode,
                    "http://localhost:8080",
                    run.HERE / "profiles" / "tiny.json",
                    "daily_log",
                    Path("/results"),
                )
                self.assertEqual(env["GOGC"], "25")
                if mode == "docker":
                    # Passed by name, from the environment run.py gives docker.
                    self.assertIn(["-e", "GOGC"], [cmd[i : i + 2] for i in range(len(cmd))])
            os.environ["GOGC"] = "80"
            _cmd, env = run.k6_command(
                "native",
                "http://localhost:8080",
                run.HERE / "profiles" / "tiny.json",
                "daily_log",
                Path("/results"),
            )
            self.assertEqual(env["GOGC"], "80")

    def test_run_names_the_k6_container(self) -> None:
        name = run.k6_container_name("mixed index/off")
        self.assertRegex(name, r"^perchtail-loadtest-k6-\d+-mixed-index-off$")
        with (
            mock.patch.object(run, "state_dir", return_value=Path("/state")),
            mock.patch.object(run, "allowed_hosts", return_value={"localhost"}),
        ):
            cmd, _env = run.k6_command(
                "docker",
                "http://localhost:8080",
                run.HERE / "profiles" / "tiny.json",
                "mixed",
                Path("/results"),
                name,
            )
            self.assertEqual(cmd[cmd.index("--name") + 1], name)
            cmd, _env = run.k6_command(
                "native",
                "http://localhost:8080",
                run.HERE / "profiles" / "tiny.json",
                "mixed",
                Path("/results"),
            )
            self.assertNotIn("--name", cmd)


def _k6_log(*lines: tuple[str, dict]) -> str:
    return "".join(
        f'time="2026-11-26T20:45:06Z" level=warning msg={json.dumps(kind + " " + json.dumps(r))} '
        "source=console\n"
        for kind, r in lines
    )


class FailureReportTests(unittest.TestCase):
    def test_timeouts_and_failed_requests_are_grouped(self) -> None:
        timeout = {
            "scenario": "incident",
            "persona": "incident",
            "suite": "production",
            "op": "download-zip",
            "protocol": "ssh",
            "source": "lt-ssh-005",
            "path": "app-2",
            "name": "GET download-zip",
            "status": 0,
            "error": "request timeout",
        }
        busy = {
            "scenario": "incident",
            "persona": "incident",
            "name": "GET follow",
            "status": 503,
            "error_code": "busy",
            "scope": "source",
        }
        login = {
            "scenario": "production",
            "persona": "admin",
            "username": "lt-user-004",
            "status": 429,
            "error_code": None,
        }
        integrity = {"suite": "production", "op": "open", "error": "missing lines"}
        closed = {
            "scenario": "incident",
            "persona": "incident",
            "name": "GET download-zip",
            "status": 0,
            "error": "EOF",
        }
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "k6.log"
            log.write_text(
                'time="2026-11-26T20:43:23Z" level=warning msg="Request Failed" error="EOF"\n'
                + _k6_log(
                    ("TIMEOUT", timeout),
                    ("FAILED", busy),
                    ("FAILED", closed),
                    ("FAILED", busy),
                    ("TIMEOUT", timeout),
                    ("TIMEOUT", timeout),
                    ("LOGIN_FAILED", login),
                    ("INTEGRITY", integrity),
                ),
                encoding="utf-8",
            )
            rows = report.failure_groups(log)
            text = "\n".join(report.failures_markdown("production", Path(tmp)))
            self.assertEqual(report.integrity_failures(log), [integrity])
        self.assertEqual(
            [(r["kind"], r["name"], r["status"], r["why"], r["count"]) for r in rows],
            [
                ("TIMEOUT", "GET download-zip", 0, "request timeout", 3),
                # No answer without k6's timeout: a FAILED row of its own,
                # before the error answers even when it is less frequent.
                ("FAILED", "GET download-zip", 0, "EOF", 1),
                ("FAILED", "GET follow", 503, "busy/source", 2),
                ("LOGIN_FAILED", "POST /auth/login", 429, "–", 1),
            ],
        )
        self.assertIn("| TIMEOUT | incident | GET download-zip | 0 | request timeout | 3 |", text)
        self.assertIn("| FAILED | incident | GET download-zip | 0 | EOF | 1 |", text)
        self.assertIn("| FAILED | incident | GET follow | 503 | busy/source | 2 |", text)
        self.assertNotIn("lt-user-004", text)  # grouped, not listed per user

    def test_nothing_logged_adds_no_section(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(report.failures_markdown("mixed", Path(tmp)), [])

    def test_growing_summary_counts_timeouts_apart(self) -> None:
        summary = {
            "metrics": {
                "integrity_errors{suite:growing_files}": {"values": {"count": 0}},
                "transfer_timeouts{suite:growing_files}": {"values": {"count": 4}},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            text = "\n".join(
                report.growing_markdown("growing_files", "growing_files", summary, Path(tmp))
            )
        self.assertIn("Integrity errors: **0**; transfer timeouts (k6 gave up", text)
        self.assertIn("integrity errors): 4;", text)


class MemoryReportTests(unittest.TestCase):
    def rows(self, minutes: int = 120) -> list[dict]:
        # docker stats' figure climbs with the page cache, the process's
        # anonymous memory stays level.
        return [
            {
                "timestamp": f"2026-11-26T{10 + m // 60:02d}:{m % 60:02d}:00Z",
                "mem_bytes": str(200 * MIB + m * 2 * MIB),
                "mem_anon_bytes": str(150 * MIB + m * MIB // 10),
                "rss_anon_bytes": str(120 * MIB),
                "cpu_percent": "50",
                "k6_cpu_percent": "300" if 60 <= m < 70 else "20",
                "k6_mem_bytes": str(2 * 1024**3),
            }
            for m in range(minutes)
        ]

    def test_each_memory_column_has_its_trend(self) -> None:
        rows = self.rows()
        def slope(name: str) -> float:
            return report.memory_trend(rows, name)["slope"] / MIB

        self.assertAlmostEqual(slope("mem_bytes"), 120, delta=1)
        self.assertAlmostEqual(slope("mem_anon_bytes"), 6, delta=1)
        self.assertAlmostEqual(slope("rss_anon_bytes"), 0, delta=0.01)

    def test_a_leak_is_judged_by_the_process_anonymous_memory(self) -> None:
        rows = self.rows()
        trend = report.leak_trend(rows)
        self.assertEqual(trend["column"], "rss_anon_bytes")
        self.assertEqual(report.production_verdict({"metrics": {}}, trend, 0), [])
        # The same run judged by docker stats' figure would call a leak.
        self.assertTrue(
            any(
                "possible leak" in p and "`mem_bytes`" in p
                for p in report.production_verdict(
                    {"metrics": {}}, report.memory_trend(rows), 0
                )
            )
        )
        # A run from before the new columns still gets a trend.
        old = [{"timestamp": r["timestamp"], "mem_bytes": r["mem_bytes"]} for r in rows]
        self.assertEqual(report.leak_trend(old)["column"], "mem_bytes")
        lines = "\n".join(report.memory_trend_lines(rows, trend))
        self.assertIn("`rss_anon_bytes`", lines)
        self.assertIn("`mem_anon_bytes`", lines)
        self.assertIn("`mem_bytes`", lines)
        self.assertIn("the verdict judges a leak by its steady part", lines)

    def series(self, steady_mib_per_minute: float) -> list[dict]:
        # Two hours as in the production profile: the anonymous memory rises
        # from 150 to 340 MiB while users arrive (minutes 0 to 31, the plan's
        # peak), then grows by `steady_mib_per_minute`.
        rows = []
        for m in range(121):
            if m < 31:
                mib = 150 + 190 * m / 31
            else:
                mib = 340 + steady_mib_per_minute * (m - 31)
            rows.append(
                {
                    "timestamp": f"2026-11-28T{10 + m // 60:02d}:{m % 60:02d}:00Z",
                    "mem_bytes": str(int(mib * 1.5 * MIB)),
                    "rss_anon_bytes": str(int(mib * MIB)),
                }
            )
        return rows

    PLAN = {"peak": [31 * 60, 91 * 60], "duration": 121 * 60}

    def test_the_rise_of_users_is_not_a_leak(self) -> None:
        rows = self.series(0)
        start = report.steady_start(self.PLAN, 120 * 60)
        self.assertEqual(start, 31 * 60)
        # Over the whole run the climb looks like a leak...
        self.assertTrue(
            any(
                "possible leak" in p
                for p in report.production_verdict(
                    {"metrics": {}}, report.memory_trend(rows, "rss_anon_bytes"), 0
                )
            )
        )
        # ...but the steady part, which the verdict judges, is flat.
        trend = report.leak_trend(rows, start)
        self.assertEqual(trend["column"], "rss_anon_bytes")
        self.assertAlmostEqual(trend["slope"] / MIB, 0, delta=0.01)
        self.assertEqual((trend["from_minute"], trend["to_minute"]), (31, 120))
        self.assertEqual(report.production_verdict({"metrics": {}}, trend, 0), [])
        lines = "\n".join(report.memory_trend_lines(rows, trend, start))
        self.assertIn("whole run, +", lines)
        self.assertIn("steady part, minute 31 to 120: +0.0 MiB per hour", lines)
        self.assertNotIn("too short", lines)

    def test_a_climb_in_the_steady_part_is_a_leak(self) -> None:
        rows = self.series(0.5)  # 30 MiB per hour, about 8 % of its median
        trend = report.leak_trend(rows, report.steady_start(self.PLAN, 120 * 60))
        self.assertAlmostEqual(trend["slope"] / MIB, 30, delta=0.1)
        problems = report.production_verdict({"metrics": {}}, trend, 0)
        self.assertEqual(len(problems), 1)
        self.assertIn("from minute 31 to 120", problems[0])
        self.assertIn("possible leak", problems[0])

    def test_a_short_steady_part_is_not_judged(self) -> None:
        # The steady part is 29 minutes long: no verdict, even with a climb.
        rows = self.series(2)[:61]
        trend = report.leak_trend(rows, 31 * 60)
        self.assertGreater(trend["share"], report.LEAK_SHARE_PER_HOUR)
        self.assertEqual(report.production_verdict({"metrics": {}}, trend, 0), [])
        lines = "\n".join(report.memory_trend_lines(rows, trend, 31 * 60))
        self.assertIn("29 minutes long, under 30 minutes: too short to judge a leak", lines)
        # Exactly 30 minutes is enough.
        enough = report.leak_trend(self.series(2)[:62], 31 * 60)
        self.assertTrue(report.production_verdict({"metrics": {}}, enough, 0))

    def test_without_a_peak_the_first_fifth_is_left_out(self) -> None:
        self.assertEqual(report.steady_start({}, 100 * 60), 20 * 60)
        self.assertEqual(report.steady_start({"duration": 50 * 60}, 100 * 60), 10 * 60)
        self.assertEqual(report.steady_start({"peak": [0, 0]}, 100 * 60), 20 * 60)

    def test_the_incident_window_shows_k6_next_to_perchtail(self) -> None:
        run_info = {"phases": [{"name": "production", "started": "2026-11-26T10:00:00Z"}]}
        incident = {"start": 3600, "duration": 600}
        lines = report.incident_lines(self.rows(), run_info, "production", incident)
        self.assertEqual(len(lines), 1)
        self.assertIn("PerchTail CPU avg 50 %", lines[0])
        self.assertIn("k6 CPU avg 300 %, peak 300 %, memory peak 2,048.0 MiB", lines[0])
        self.assertIn("process 120.0 MiB", lines[0])
        old = [{k: v for k, v in r.items() if not k.startswith("k6_")} for r in self.rows()]
        lines = report.incident_lines(old, run_info, "production", incident)
        self.assertIn("k6 not measured", lines[0])


MIB = 1024 * 1024


class AgentTests(StateTestCase):
    def test_agents_get_only_what_they_need(self) -> None:
        os.environ["LOADTEST_ADMIN_PASSWORD"] = "secret"
        os.environ["LOADTEST_SSH_PASSWORD"] = "secret"
        os.environ["PATH"] = os.environ.get("PATH", "/usr/bin")
        env = agents.agent_env("ws://localhost:8080/agent/connect", "tok", Path("/x"))
        self.assertNotIn("LOADTEST_ADMIN_PASSWORD", env)
        self.assertNotIn("LOADTEST_SSH_PASSWORD", env)
        self.assertEqual(env["PERCHTAIL_AGENT_TOKEN"], "tok")
        self.assertEqual(env["PERCHTAIL_ALLOW_INSECURE"], "true")
        self.assertIn("PATH", env)

    def test_a_pid_running_the_kit_binary_is_the_kit_agent(self) -> None:
        # This test's own process stands in for an agent: point the kit's
        # binary path at the program it runs.
        with mock.patch.object(agents, "binary_path", return_value=Path(sys.executable)):
            self.assertTrue(agents._is_kit_agent(os.getpid()))

    def test_a_pid_running_another_program_is_not_the_kit_agent(self) -> None:
        self.assertFalse(agents._is_kit_agent(os.getpid()))  # this Python
        self.assertTrue(agents._alive(os.getpid()))


class RampVerdictTests(unittest.TestCase):
    PROFILE = {
        "scenarios": {
            "ramp": {
                "start_vus": 2,
                "step_vus": 2,
                "steps": 3,
                "step_seconds": 40,
                "warmup_seconds": 15,
                "min_requests": 20,
                "thresholds": {"p95_ms": 1000, "error_rate": 0.01},
            }
        }
    }

    @staticmethod
    def summary(run_seconds: float, steps: dict[int, tuple[int, float, float]]) -> dict:
        metrics = {}
        for n, (count, p95, rate) in steps.items():
            metrics[f"http_req_duration{{scenario:ramp,step:{n},stage:steady,flow:ui}}"] = {
                "values": {"count": count, "p(95)": p95}
            }
            metrics[f"http_req_failed{{scenario:ramp,step:{n},stage:steady}}"] = {
                "values": {"rate": rate}
            }
        return {"metrics": metrics, "state": {"testRunDurationMs": run_seconds * 1000}}

    def verdict(self, data: dict) -> str:
        return "\n".join(report.ramp_markdown("ramp", data, self.PROFILE))

    def test_a_step_past_a_limit_breaks_even_with_too_few_requests(self) -> None:
        # The server collapses at step 2: requests hang, few complete, and
        # those that do are slow or fail. That is the breaking point, not a
        # step to skip on the way to "not reached".
        data = self.summary(150, {1: (50, 300, 0), 2: (5, 5000, 0.5), 3: (60, 300, 0)})
        rows = report.ramp_rows(data, self.PROFILE)
        self.assertEqual([r["breaks"] for r in rows], [False, True, False])
        text = self.verdict(data)
        self.assertIn("too few requests, and past a limit", text)
        self.assertIn("Breaking point: step 2, 4 concurrent users", text)
        self.assertNotIn("not reached", text)

    def test_fewer_requests_than_the_step_before_breaks(self) -> None:
        # Within the limits, but step 2 completed fewer requests than step 1
        # with more users: the server stopped keeping up.
        data = self.summary(150, {1: (50, 300, 0), 2: (12, 400, 0), 3: (60, 300, 0)})
        rows = report.ramp_rows(data, self.PROFILE)
        self.assertEqual([r["dropped"] for r in rows], [False, True, False])
        text = self.verdict(data)
        self.assertIn("fewer than the step before's 50", text)
        self.assertIn("Breaking point: step 2, 4 concurrent users", text)
        self.assertNotIn("not reached", text)

    def test_the_first_counted_step_past_a_limit_is_the_breaking_point(self) -> None:
        data = self.summary(150, {1: (50, 300, 0), 2: (90, 1500, 0), 3: (120, 2500, 0)})
        text = self.verdict(data)
        self.assertIn("Breaking point: step 2, 4 concurrent users", text)

    def test_too_few_requests_within_limits_and_growing_is_skipped(self) -> None:
        data = self.summary(150, {1: (10, 300, 0), 2: (15, 300, 0), 3: (60, 300, 0)})
        rows = report.ramp_rows(data, self.PROFILE)
        self.assertEqual([r["skipped"] for r in rows], [True, True, False])
        text = self.verdict(data)
        self.assertIn("too few requests to judge", text)
        self.assertIn("not reached: within limits up to 6 concurrent users", text)

    def test_a_step_cut_short_does_not_count(self) -> None:
        data = self.summary(120, {1: (50, 300, 0), 2: (50, 300, 0), 3: (50, 9000, 0)})
        rows = report.ramp_rows(data, self.PROFILE)
        self.assertEqual([r["complete"] for r in rows], [True, True, False])
        text = "\n".join(report.ramp_markdown("ramp", data, self.PROFILE))
        self.assertIn("not reached: within limits up to 4 concurrent users", text)


if __name__ == "__main__":
    unittest.main()
