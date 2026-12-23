import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


import winsteam.login as login


# steamid64 = account id + this, so the test ids actually convert.
STEAMID_BASE = 76561197960265728


def steamid_for(account_id):
    return str(STEAMID_BASE + account_id)


# State changes as the client writes them, one start each: (state before, new state, result).
ACCEPTED_START = [("None", "WaitingForNetwork", "OK"),
                  ("WaitingForNetwork", "WaitingForServerResponse", "OK"),
                  ("WaitingForServerResponse", "WaitingForLibraryReady", "OK"),
                  ("WaitingForLibraryReady", "Success", "OK")]
REFUSED_START = [("None", "WaitingForNetwork", "OK"),
                 ("WaitingForNetwork", "WaitingForServerResponse", "OK"),
                 ("WaitingForServerResponse", "WaitingForCredentials", "Access Denied")]
FIRST_START = [("None", "WaitingForCredentials", "OK")]
SIGN_IN_AT_THE_PAGE = [("WaitingForCredentials", "WaitingForServerResponse", "OK"),
                       ("WaitingForServerResponse", "WaitingForLibraryReady", "OK"),
                       ("WaitingForLibraryReady", "Success", "OK")]
STAMP = "[2026-01-02 03:04:05] "


def login_log(*starts):
    """The text of the client's login log after these starts, in its own line endings."""
    lines = []
    for changes in starts:
        lines += ["", STAMP + "Client version: 1796257707"]
        for before, state, result in changes:
            if before == "None":
                lines.append(STAMP + "[ None ] Starting login")
            lines.append(f"{STAMP}[ {before} ] SetLoginState: {state} - {result}")
    return "".join(line + "\r\n" for line in lines)


class LoginCase(unittest.TestCase):
    """A throwaway prefix, so nothing here reads the real one."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.prefix = root / "pfx"
        self.steam_dir = (self.prefix / "drive_c" / "Program Files (x86)"
                          / "Steam")
        (self.steam_dir / "config").mkdir(parents=True)
        self.enterContext(patch.object(
            login, "env",
            SimpleNamespace(prefix=self.prefix, steam_dir=self.steam_dir),
        ))

    def install_client(self, name="steam.exe"):
        (self.steam_dir / name).write_bytes(b"MZ")

    def write_loginusers(self, accounts, body=None):
        """accounts is [(steamid, account_name, persona_name)]."""
        if body is None:
            blocks = "".join(
                f'\t"{steamid}"\n\t{{\n'
                f'\t\t"AccountName"\t\t"{account}"\n'
                f'\t\t"PersonaName"\t\t"{persona}"\n'
                f'\t\t"RememberPassword"\t\t"1"\n'
                f'\t}}\n'
                for steamid, account, persona in accounts
            )
            body = '"users"\n{\n' + blocks + "}\n"
        (self.steam_dir / "config" / "loginusers.vdf").write_text(body)

    def write_localconfig(self, account_id):
        directory = self.steam_dir / "userdata" / str(account_id) / "config"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "localconfig.vdf").write_text(
            '"UserLocalConfigStore"\n{\n}\n'
        )

    def write_user_reg(self, active_user, key="ActiveUser"):
        (self.prefix / "user.reg").write_text(
            "WINE REGISTRY Version 2\n\n"
            "[Software\\\\Valve\\\\Steam] 1700000000\n"
            f'"{key}"=dword:{active_user:08x}\n'
        )

    def write_login_log(self, text):
        (self.steam_dir / "logs").mkdir(exist_ok=True)
        (self.steam_dir / "logs" / "steamui_login.txt").write_text(text, newline="")

    def signed_in_setup(self, account_id=1234567, account="player",
                        persona="Player One", active=True):
        self.install_client()
        self.write_loginusers([(steamid_for(account_id), account, persona)])
        self.write_localconfig(account_id)
        if active:
            self.write_user_reg(account_id)
        return account_id


class LoginAccountsTests(LoginCase):
    def test_an_account_that_has_logged_in_is_listed_with_both_its_names(self):
        self.write_loginusers([(steamid_for(42), "player", "Player One")])

        self.assertEqual(
            login.login_accounts(),
            [{"steamid": steamid_for(42), "account": "player",
              "persona": "Player One"}],
        )

    def test_a_missing_file_means_nobody_has_ever_logged_in(self):
        self.assertEqual(login.login_accounts(), [])

    def test_an_empty_file_means_nobody_has_ever_logged_in(self):
        self.write_loginusers([], body="")

        self.assertEqual(login.login_accounts(), [])

    def test_several_accounts_are_all_listed_in_order(self):
        self.write_loginusers([
            (steamid_for(1), "first", "First"),
            (steamid_for(2), "second", "Second"),
        ])
        accounts = login.login_accounts()

        self.assertEqual([a["account"] for a in accounts], ["first", "second"])
        self.assertEqual([a["steamid"] for a in accounts],
                         [steamid_for(1), steamid_for(2)])

    def test_each_accounts_names_stay_with_that_account(self):
        self.write_loginusers([
            (steamid_for(1), "alpha", "Alpha"),
            (steamid_for(2), "beta", "Beta"),
        ])
        accounts = {a["account"]: a["persona"] for a in login.login_accounts()}

        self.assertEqual(accounts, {"alpha": "Alpha", "beta": "Beta"})

    def test_an_account_missing_a_persona_still_reports_its_login_name(self):
        self.write_loginusers([], body=(
            '"users"\n{\n\t"%s"\n\t{\n\t\t"AccountName"\t\t"player"\n\t}\n}\n'
            % steamid_for(42)
        ))
        accounts = login.login_accounts()

        self.assertEqual(accounts[0]["account"], "player")
        self.assertEqual(accounts[0]["persona"], "")

    def test_names_with_spaces_and_other_alphabets_survive(self):
        self.write_loginusers([(steamid_for(42), "player", "Ünïcode Näme ☃")])

        self.assertEqual(login.login_accounts()[0]["persona"], "Ünïcode Näme ☃")

    def test_an_empty_persona_is_reported_as_empty(self):
        self.write_loginusers([(steamid_for(42), "player", "")])

        self.assertEqual(login.login_accounts()[0]["persona"], "")

    def test_a_key_that_is_not_a_steamid_does_not_open_an_account(self):
        self.write_loginusers([], body=(
            '"users"\n{\n\t"12345"\n\t{\n\t\t"AccountName"\t\t"short"\n\t}\n}\n'
        ))

        self.assertEqual(login.login_accounts(), [])

    def test_undecodable_bytes_do_not_stop_the_file_being_read(self):
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        path = self.steam_dir / "config" / "loginusers.vdf"
        path.write_bytes(path.read_bytes().replace(b"player", b"pl\xffayer"))

        self.assertEqual(len(login.login_accounts()), 1)


class ActiveUserTests(LoginCase):
    def test_the_signed_in_account_id_is_read_from_the_registry(self):
        self.write_user_reg(1234567)

        self.assertEqual(login.active_user(), 1234567)

    def test_the_value_is_read_as_hexadecimal(self):
        (self.prefix / "user.reg").write_text('"ActiveUser"=dword:0000002a\n')

        self.assertEqual(login.active_user(), 42)

    def test_zero_means_the_account_signed_out(self):
        self.write_user_reg(0)

        self.assertEqual(login.active_user(), 0)

    def test_a_prefix_with_no_registry_yet_reports_nothing_known(self):
        # Distinct from zero: nothing was read, rather than a logout recorded.
        self.assertIsNone(login.active_user())

    def test_a_registry_without_the_key_reports_nothing_known(self):
        (self.prefix / "user.reg").write_text(
            "WINE REGISTRY Version 2\n\n[Software\\\\Valve\\\\Steam] 1\n"
            '"Language"="english"\n'
        )

        self.assertIsNone(login.active_user())

    def test_a_similarly_named_key_is_not_mistaken_for_it(self):
        self.write_user_reg(7, key="LastActiveUser")

        self.assertIsNone(login.active_user())


    def test_a_left_over_redirected_copy_does_not_win(self):
        # An older client leaves a copy under Wow6432Node; the current client writes the plain key.
        (self.prefix / "user.reg").write_text(
            "WINE REGISTRY Version 2\n\n"
            "[Software\\\\Wow6432Node\\\\Valve\\\\Steam] 1\n"
            '"ActiveUser"=dword:00000000\n\n'
            "[Software\\\\Valve\\\\Steam] 2\n"
            '"ActiveUser"=dword:0000002a\n'
        )

        self.assertEqual(login.active_user(), 42)

    def test_a_signed_in_id_beats_a_zeroed_one_wherever_it_sits(self):
        (self.prefix / "user.reg").write_text(
            "WINE REGISTRY Version 2\n\n"
            "[Software\\\\Wow6432Node\\\\Valve\\\\Steam] 1\n"
            '"ActiveUser"=dword:0000002a\n\n'
            "[Software\\\\Wow6432Node\\\\Valve\\\\Steam\\\\Old] 2\n"
            '"ActiveUser"=dword:00000000\n'
        )

        self.assertEqual(login.active_user(), 42)


class AccountIdsWithConfigTests(LoginCase):
    def test_an_account_the_client_has_written_config_for_is_listed(self):
        self.write_localconfig(1234567)

        self.assertEqual(login.account_ids_with_config(), ["1234567"])

    def test_a_userdata_folder_alone_is_not_proof_of_a_login(self):
        # Migrating controller layouts creates this folder before anyone has signed in.
        (self.steam_dir / "userdata" / "1234567" / "config").mkdir(parents=True)

        self.assertEqual(login.account_ids_with_config(), [])

    def test_no_userdata_folder_at_all_lists_nothing(self):
        self.assertEqual(login.account_ids_with_config(), [])

    def test_folders_that_are_not_account_ids_are_ignored(self):
        self.write_localconfig(1234567)
        for name in ("anonymous", "ac_0"):
            directory = self.steam_dir / "userdata" / name / "config"
            directory.mkdir(parents=True)
            (directory / "localconfig.vdf").write_text("{}")
        (self.steam_dir / "userdata" / "readme.txt").write_text("x")

        self.assertEqual(login.account_ids_with_config(), ["1234567"])

    def test_several_accounts_are_all_listed(self):
        self.write_localconfig(1)
        self.write_localconfig(2)

        self.assertEqual(sorted(login.account_ids_with_config()), ["1", "2"])

    def test_a_localconfig_that_is_a_directory_does_not_count(self):
        (self.steam_dir / "userdata" / "1234567" / "config"
         / "localconfig.vdf").mkdir(parents=True)

        self.assertEqual(login.account_ids_with_config(), [])


class ClientLoginStateTests(LoginCase):
    def test_a_client_that_wrote_no_log_says_nothing(self):
        self.assertIsNone(login.client_login_state())

    def test_an_accepted_login_ends_in_success(self):
        self.write_login_log(login_log(ACCEPTED_START))

        self.assertEqual(login.client_login_state(), "Success")

    def test_a_saved_login_the_client_refuses_ends_at_the_sign_in_page(self):
        self.write_login_log(login_log(REFUSED_START))

        self.assertEqual(login.client_login_state(), "WaitingForCredentials")

    def test_a_client_nobody_has_signed_in_to_starts_at_the_sign_in_page(self):
        self.write_login_log(login_log(FIRST_START))

        self.assertEqual(login.client_login_state(), "WaitingForCredentials")

    def test_the_newest_change_is_the_one_that_counts(self):
        for starts, state in (
                ((ACCEPTED_START, REFUSED_START), "WaitingForCredentials"),
                ((REFUSED_START, ACCEPTED_START), "Success"),
                ((REFUSED_START + SIGN_IN_AT_THE_PAGE,), "Success"),
                ((ACCEPTED_START, REFUSED_START[:2]), "WaitingForServerResponse")):
            with self.subTest(state=state, starts=len(starts)):
                self.write_login_log(login_log(*starts))
                self.assertEqual(login.client_login_state(), state)

    def test_a_line_that_only_names_a_state_is_not_a_change_to_it(self):
        self.write_login_log(
            login_log(ACCEPTED_START)
            + STAMP + "[ Success ] Received post-logon callback: L=0,P=0\r\n"
            + STAMP + "[ WaitingForCredentials ] UI Request: connect\r\n")

        self.assertEqual(login.client_login_state(), "Success")

    def test_a_log_without_a_state_change_says_nothing(self):
        for text in ("", "\r\n" + STAMP + "Client version: 1796257707\r\n",
                     STAMP + "[ None ] Starting login\r\n"):
            with self.subTest(text=text):
                self.write_login_log(text)
                self.assertIsNone(login.client_login_state())

    def test_undecodable_bytes_do_not_stop_the_log_being_read(self):
        self.write_login_log(login_log(REFUSED_START))
        path = self.steam_dir / "logs" / "steamui_login.txt"
        path.write_bytes(b"\xff\xfe junk\r\n" + path.read_bytes())

        self.assertEqual(login.client_login_state(), "WaitingForCredentials")

    def test_a_log_that_cannot_be_read_says_nothing(self):
        (self.steam_dir / "logs" / "steamui_login.txt").mkdir(parents=True)

        self.assertIsNone(login.client_login_state())


class StatusTests(LoginCase):
    def test_a_saved_login_the_client_refuses_is_not_signed_in(self):
        # The files of an earlier login stay behind when the client stops accepting it.
        account_id = self.signed_in_setup()
        self.write_login_log(login_log(ACCEPTED_START, REFUSED_START))
        state = login.status()

        self.assertFalse(state["signed_in"])
        self.assertEqual(state["client_state"], "WaitingForCredentials")
        self.assertEqual(state["matched"][0]["steamid"], steamid_for(account_id))
        self.assertEqual(state["active_user"], account_id)

    def test_an_account_that_signed_out_is_not_signed_in(self):
        self.signed_in_setup()
        self.write_login_log(login_log(ACCEPTED_START, FIRST_START))

        self.assertFalse(login.status()["signed_in"])

    def test_a_login_the_client_accepted_is_signed_in(self):
        self.signed_in_setup()
        for starts in ((ACCEPTED_START,), (REFUSED_START + SIGN_IN_AT_THE_PAGE,)):
            with self.subTest(starts=starts):
                self.write_login_log(login_log(*starts))
                state = login.status()
                self.assertTrue(state["signed_in"])
                self.assertEqual(state["client_state"], "Success")

    def test_without_the_clients_word_the_files_decide(self):
        self.signed_in_setup()
        for text, said in ((None, None), ("", None),
                           (login_log(ACCEPTED_START[:2]), "WaitingForServerResponse")):
            with self.subTest(said=said, text=text):
                if text is not None:
                    self.write_login_log(text)
                state = login.status()
                self.assertTrue(state["signed_in"])
                self.assertEqual(state["client_state"], said)

    def test_the_clients_word_alone_is_not_a_login(self):
        # A log copied in with a prefix says nothing about whose config is here.
        self.install_client()
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        self.write_login_log(login_log(ACCEPTED_START))
        state = login.status()

        self.assertFalse(state["signed_in"])
        self.assertEqual(state["client_state"], "Success")

    def test_a_logged_in_account_with_its_config_written_is_signed_in(self):
        account_id = self.signed_in_setup()
        state = login.status()

        self.assertTrue(state["signed_in"])
        self.assertEqual(len(state["matched"]), 1)
        self.assertEqual(state["matched"][0]["steamid"],
                         steamid_for(account_id))
        self.assertEqual(state["configured_ids"], [str(account_id)])

    def test_a_login_without_the_clients_config_is_not_signed_in_yet(self):
        self.install_client()
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        state = login.status()

        self.assertFalse(state["signed_in"])
        self.assertEqual(len(state["accounts"]), 1)
        self.assertEqual(state["matched"], [])

    def test_a_userdata_folder_alone_is_never_taken_as_a_login(self):
        self.install_client()
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        (self.steam_dir / "userdata" / "42" / "config").mkdir(parents=True)

        self.assertFalse(login.status()["signed_in"])

    def test_a_fresh_prefix_is_not_signed_in(self):
        state = login.status()

        self.assertFalse(state["signed_in"])
        self.assertEqual(state["accounts"], [])
        self.assertEqual(state["configured_ids"], [])
        self.assertIsNone(state["active_user"])
        self.assertFalse(state["client_installed"])

    def test_config_belonging_to_a_different_account_does_not_count(self):
        self.install_client()
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        self.write_localconfig(99)

        self.assertFalse(login.status()["signed_in"])

    def test_the_matched_account_is_the_one_whose_config_exists(self):
        self.install_client()
        self.write_loginusers([
            (steamid_for(1), "first", "First"),
            (steamid_for(2), "second", "Second"),
        ])
        self.write_localconfig(2)
        state = login.status()

        self.assertTrue(state["signed_in"])
        self.assertEqual([a["account"] for a in state["matched"]], ["second"])
        self.assertEqual(len(state["accounts"]), 2)

    def test_the_registry_is_reported_but_is_not_required(self):
        # Wine flushes the registry lazily, so a fresh login missing from it is not "not signed in".
        self.signed_in_setup(active=False)
        state = login.status()

        self.assertTrue(state["signed_in"])
        self.assertIsNone(state["active_user"])

    def test_a_signed_out_registry_does_not_by_itself_undo_a_login(self):
        account_id = self.signed_in_setup(active=False)
        self.write_user_reg(0)
        state = login.status()

        self.assertTrue(state["signed_in"])
        self.assertEqual(state["active_user"], 0)
        self.assertEqual(state["matched"][0]["steamid"],
                         steamid_for(account_id))

    def test_the_client_is_recognised_under_either_capitalisation(self):
        for name in ("steam.exe", "Steam.exe"):
            with self.subTest(name=name):
                (self.steam_dir / name).write_bytes(b"MZ")
                self.assertTrue(login.status()["client_installed"])
                (self.steam_dir / name).unlink()

    def test_a_directory_named_like_the_client_is_not_the_client(self):
        (self.steam_dir / "steam.exe").mkdir()

        self.assertFalse(login.status()["client_installed"])

    def test_the_answer_always_carries_every_field_the_wizard_reads(self):
        keys = {"signed_in", "accounts", "configured_ids", "active_user",
                "matched", "client_installed", "client_state"}
        for prepare in (lambda: None, self.signed_in_setup):
            with self.subTest(prepare=prepare):
                prepare()
                state = login.status()
                self.assertEqual(set(state), keys)
                self.assertIsInstance(state["signed_in"], bool)
                self.assertIsInstance(state["accounts"], list)
                self.assertIsInstance(state["matched"], list)
                self.assertIsInstance(state["client_installed"], bool)

    def test_the_answer_can_be_sent_over_a_pipe_as_json(self):
        self.signed_in_setup()

        self.assertEqual(
            json.loads(json.dumps(login.status()))["signed_in"], True
        )

    def test_a_signed_in_account_is_never_reported_without_a_match(self):
        for prepare in (lambda: None, self.signed_in_setup,
                        lambda: self.write_loginusers(
                            [(steamid_for(42), "p", "P")])):
            with self.subTest(prepare=prepare):
                prepare()
                state = login.status()
                self.assertEqual(state["signed_in"], bool(state["matched"]))
                for account in state["matched"]:
                    self.assertIn(account, state["accounts"])


class MainTests(LoginCase):
    def run_main(self, argv=()):
        stdout = io.StringIO()
        with patch.object(login.sys, "stdout", stdout):
            code = login.main(["winsteam_login.py"] + list(argv))
        return code, stdout.getvalue()

    def test_a_signed_in_account_succeeds_and_is_named(self):
        account_id = self.signed_in_setup(account="player",
                                          persona="Player One")
        code, output = self.run_main()

        self.assertEqual(code, 0)
        self.assertIn("signed in as Player One", output)
        self.assertIn("player", output)
        self.assertIn(steamid_for(account_id), output)

    def test_an_account_without_a_persona_is_named_by_its_login(self):
        self.signed_in_setup(account="player", persona="")
        _code, output = self.run_main()

        self.assertIn("signed in as player", output)

    def test_a_stale_registry_is_mentioned_but_does_not_fail_the_check(self):
        self.signed_in_setup(active=False)
        self.write_user_reg(0)
        code, output = self.run_main()

        self.assertEqual(code, 0)
        self.assertIn("ActiveUser is 0", output)

    def test_a_current_registry_produces_no_such_note(self):
        self.signed_in_setup()
        _code, output = self.run_main()

        self.assertNotIn("ActiveUser", output)

    def test_the_json_form_gives_the_same_answers_as_the_human_one(self):
        # A --json caller must tell "no client yet" from "client up, nobody signed in".
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        code, output = self.run_main(["--json"])

        self.assertEqual(code, 2)
        self.assertIn('"client_installed": false', output)

    def test_the_json_form_still_reports_a_signed_in_account_as_success(self):
        self.signed_in_setup()

        self.assertEqual(self.run_main(["--json"])[0], 0)

    def test_the_json_form_reports_an_installed_client_with_nobody_in(self):
        self.install_client()

        self.assertEqual(self.run_main(["--json"])[0], 1)

    def test_a_missing_client_is_its_own_answer(self):
        # Setup needs to tell "no client yet" apart from "client up, nobody in".
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        code, output = self.run_main()

        self.assertEqual(code, 2)
        self.assertIn("not installed", output)

    def test_a_saved_login_the_client_refuses_fails_and_says_why(self):
        self.signed_in_setup(account="player", persona="Player One")
        self.write_login_log(login_log(REFUSED_START))
        code, output = self.run_main()

        self.assertEqual(code, 1)
        self.assertIn("Player One", output)
        self.assertIn("asking for a sign-in", output)
        self.assertNotIn("signed in as", output)
        self.assertNotIn("has not written", output)

    def test_the_json_form_fails_for_a_login_the_client_refuses(self):
        self.signed_in_setup()
        self.write_login_log(login_log(REFUSED_START))
        code, output = self.run_main(["--json"])
        result = json.loads(output)

        self.assertEqual(code, 1)
        self.assertFalse(result["signed_in"])
        self.assertEqual(result["client_state"], "WaitingForCredentials")
        self.assertEqual(len(result["matched"]), 1)

    def test_a_login_whose_config_is_not_written_yet_says_to_wait(self):
        self.install_client()
        self.write_loginusers([(steamid_for(42), "player", "Player")])
        code, output = self.run_main()

        self.assertEqual(code, 1)
        self.assertIn("has not written", output)

    def test_nobody_signed_in_at_all_says_exactly_that(self):
        self.install_client()
        code, output = self.run_main()

        self.assertEqual(code, 1)
        self.assertIn("no account is signed in", output)

    def test_json_mode_emits_the_whole_status(self):
        self.signed_in_setup()
        code, output = self.run_main(["--json"])
        result = json.loads(output)

        self.assertEqual(code, 0)
        self.assertEqual(result, login.status())

    def test_json_mode_fails_when_nobody_is_signed_in(self):
        self.install_client()
        code, output = self.run_main(["--json"])

        self.assertEqual(code, 1)
        self.assertFalse(json.loads(output)["signed_in"])

    def test_a_persona_holding_quotes_still_produces_readable_json(self):
        # The wizard parses this output, so an awkward display name must not break it.
        self.signed_in_setup(persona='He said "hi"')
        _code, output = self.run_main(["--json"])
        result = json.loads(output)

        self.assertTrue(result["signed_in"])
        self.assertIn("hi", result["matched"][0]["persona"])
        self.assertEqual(result["matched"][0]["account"], "player")


if __name__ == "__main__":
    unittest.main()
