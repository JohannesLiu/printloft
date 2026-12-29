"""Runs once, before everything else (service "keys" in compose.yaml).

Makes the key the site shows to the Print tab. The Print tab has no sign-in of its own: it answers only to requests that carry
this key. An existing key is kept. The value is never printed.
"""
import os
import pathlib
import secrets

SITE = 568  # the user PrintFloor runs as in its image


def main(keys=pathlib.Path("/keys"), boot=pathlib.Path("/boot"), chown=os.chown):
    gate = keys / "gate.key"
    have = gate.read_text(encoding="ascii").strip() if gate.exists() else ""
    if len(have) < 32:
        new = keys / "gate.key.new"
        new.write_text(secrets.token_hex(32), encoding="ascii")
        new.chmod(0o444)  # only the site, the Print tab and the setup step mount this volume
        new.replace(gate)
    boot.chmod(0o700)  # the site writes its start-up key here; the setup step reads it
    chown(boot, SITE, SITE)
    print("keys: kept" if len(have) >= 32 else "keys: made")


if __name__ == "__main__":
    main()
