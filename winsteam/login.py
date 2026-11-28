#!/usr/bin/env python3
"""
winsteam_login.py: is anyone signed in to the Windows Steam client?

WHY
---
The last step of setup has to wait for a human: the client must download,
start, and have an account signed in before per-account data (launch options,
cloud settings) has anywhere to go. So setup needs to *ask*, and needs to be
able to tell the difference between "signed in" and "the window is open but
nobody logged in yet".

WHAT COUNTS AS SIGNED IN
------------------------
Not the presence of userdata/. That directory is created by anything that
writes into it -- migrating controller layouts creates it before any login has
happened -- so treating it as proof produces a false positive at exactly the
moment this check exists to catch.

Three signals, all written by the client itself:

  config/loginusers.vdf                     an account has completed a login
  userdata/<id>/config/localconfig.vdf      the client wrote that account's
                                            config -- and this is precisely the
                                            file launch-option migration needs
  user.reg  ActiveUser=dword:<nonzero>      an account is currently active;
                                            the client sets it to 0 on logout

The first two are required. ActiveUser is reported but not required: wine
flushes the registry lazily, so a fresh login may not be in user.reg yet.

Usage:
    winsteam_login.py            human-readable, exit 0 if signed in
    winsteam_login.py --json
"""
import json
import re
import sys
from typing import TypedDict

from winsteam.env import env


class LoginAccount(TypedDict):
    """One account loginusers.vdf lists."""
    steamid: str
    account: str
    persona: str


class LoginStatus(TypedDict):
    """What status() reports about the client's sign-in."""
    signed_in: bool
    accounts: list[LoginAccount]
    configured_ids: list[str]
    active_user: int | None
    matched: list[LoginAccount]
    client_installed: bool


def login_accounts() -> list[LoginAccount]:
    """[(steamid, account_name, persona)] from loginusers.vdf."""
    f = env.steam_dir / "config" / "loginusers.vdf"
    try:
        text = f.read_text(errors="replace")
    except OSError:
        return []
    out: list[LoginAccount] = []
    cur: LoginAccount | None = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r'^"(\d{17})"$', s)
        if m:
            cur = {"steamid": m.group(1), "account": "", "persona": ""}
            out.append(cur)
            continue
        if cur is None:
            continue
        m = re.match(r'^"AccountName"\s+"(.*)"$', s)
        if m:
            cur["account"] = m.group(1)
        m = re.match(r'^"PersonaName"\s+"(.*)"$', s)
        if m:
            cur["persona"] = m.group(1)
    return out


def active_user() -> int | None:
    """The ActiveUser dword from the prefix registry, or None if unreadable.

    Steam writes the 32-bit account id here and zeroes it on logout.

    The key can appear more than once: an older client leaves a copy under
    Wow6432Node, and taking whichever came first in the file reported a
    logged-out account as signed in, or the other way round. The plain key is
    the one the current client writes, and a real id beats a zeroed one.
    """
    reg = env.prefix / "user.reg"
    try:
        text = reg.read_text(errors="replace")
    except OSError:
        return None
    found: list[tuple[bool, int]] = []
    section = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            section = s.lower()
            continue
        m = re.match(r'"ActiveUser"=dword:([0-9a-fA-F]+)', s)
        if m:
            found.append(("wow6432node" in section, int(m.group(1), 16)))
    if not found:
        return None
    found.sort(key=lambda f: (f[0], f[1] == 0))
    return found[0][1]


def account_ids_with_config() -> list[str]:
    """Account ids the client has actually written a localconfig.vdf for."""
    out: list[str] = []
    try:
        for d in (env.steam_dir / "userdata").iterdir():
            if d.is_dir() and d.name.isdigit() and \
               (d / "config" / "localconfig.vdf").is_file():
                out.append(d.name)
    except OSError:
        pass
    return out


def status() -> LoginStatus:
    accounts = login_accounts()
    configured = account_ids_with_config()
    act = active_user()

    # steamid64 -> 32-bit account id, so the two lists can be compared.
    def acct_id(steamid: str) -> str:
        return str(int(steamid) - 76561197960265728)

    matched = [a for a in accounts if acct_id(a["steamid"]) in configured]
    signed_in = bool(matched)

    return {
        "signed_in": signed_in,
        "accounts": accounts,
        "configured_ids": configured,
        "active_user": act,
        "matched": matched,
        "client_installed": any((env.steam_dir / n).is_file()
                                for n in ("steam.exe", "Steam.exe")),
    }


def main(argv: list[str]) -> int:
    st = status()
    if "--json" in argv:
        json.dump(st, sys.stdout, indent=1)
        print()
        # The same three answers the human form gives, so that a caller can
        # tell "the client is not installed" from "nobody is signed in".
        if not st["client_installed"]:
            return 2
        return 0 if st["signed_in"] else 1
    if not st["client_installed"]:
        print("the Windows Steam client is not installed yet")
        return 2
    if st["signed_in"]:
        a = st["matched"][0]
        print(f"signed in as {a['persona'] or a['account']} "
              f"({a['account']}, {a['steamid']})")
        if st["active_user"] == 0:
            print("note: ActiveUser is 0: the account may have signed out "
                  "since its config was written")
        return 0
    if st["accounts"]:
        print("an account has logged in before, but the client has not written "
              "its config yet, give it a moment after signing in")
    else:
        print("no account is signed in")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
