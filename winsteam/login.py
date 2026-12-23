"""Tell whether an account is signed in to the Windows Steam client."""
import json
import re
import sys
from typing import TypedDict

from winsteam.env import env, steam_client_in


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
    client_state: str | None


# The state the client's login log names while its sign-in page is up.
ASKING_FOR_ACCOUNT = "WaitingForCredentials"


def login_accounts() -> list[LoginAccount]:
    """The accounts in loginusers.vdf, as LoginAccount records."""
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
    """The ActiveUser dword from the prefix registry, or None; the plain key beats Wow6432Node's."""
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


def client_login_state() -> str | None:
    """The login state the client last wrote to its own log, or None when it wrote none."""
    log = env.steam_dir / "logs" / "steamui_login.txt"
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return None
    for line in reversed(text.splitlines()):
        m = re.search(r"SetLoginState: (\w+)", line)
        if m:
            return m.group(1)
    return None


def status() -> LoginStatus:
    accounts = login_accounts()
    configured = account_ids_with_config()
    act = active_user()

    # steamid64 -> 32-bit account id, so the two lists can be compared.
    def acct_id(steamid: str) -> str:
        return str(int(steamid) - 76561197960265728)

    matched = [a for a in accounts if acct_id(a["steamid"]) in configured]
    said = client_login_state()
    # The files of a login outlive it, so a client back at its sign-in page overrules them.
    signed_in = bool(matched) and said != ASKING_FOR_ACCOUNT

    return {
        "signed_in": signed_in,
        "accounts": accounts,
        "configured_ids": configured,
        "active_user": act,
        "matched": matched,
        "client_installed": steam_client_in(env.steam_dir),
        "client_state": said,
    }


def main(argv: list[str]) -> int:
    st = status()
    if "--json" in argv:
        json.dump(st, sys.stdout, indent=1)
        print()
        # Exit codes match the human-readable form: 2 not installed, 1 nobody signed in.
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
    if st["matched"]:
        a = st["matched"][0]
        print(f"{a['persona'] or a['account']} has signed in here before, but "
              "the client is asking for a sign-in again")
        return 1
    if st["accounts"]:
        print("an account has logged in before, but the client has not written "
              "its config yet, give it a moment after signing in")
    else:
        print("no account is signed in")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
