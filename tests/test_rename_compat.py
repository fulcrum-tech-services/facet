#!/usr/bin/env python3
"""The project was renamed Solo RPG -> Facet. New installs get the new names; anything set up before the rename
keeps working: SOLORPG_* settings, an HTTP server's data/solorpg.db, and per-player solorpg_user_*.db files."""
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASS = FAIL = 0


def check(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", msg)


def run(code, env_extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("FACET_", "SOLORPG_"))}
    env.update(env_extra)
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)
    if r.returncode:
        print(r.stderr[-2000:])
    return r.stdout.strip()


tmp = tempfile.mkdtemp(prefix="facet_rename_test_")

# 1. An old SOLORPG_* setting still reaches the engine as its FACET_* name.
legacy_db = os.path.join(tmp, "old-setting.db")
out = run("import db; print(db.DB_PATH)", {"SOLORPG_DB_PATH": legacy_db})
check(out == legacy_db, f"SOLORPG_DB_PATH honored (got {out!r})")

# 2. The new name wins when both are set.
new_db = os.path.join(tmp, "new-setting.db")
out = run("import db; print(db.DB_PATH)", {"SOLORPG_DB_PATH": legacy_db, "FACET_DB_PATH": new_db})
check(out == new_db, f"FACET_DB_PATH beats SOLORPG_DB_PATH (got {out!r})")

# 3. Local mode: new installs use the facet-rpg folder; the old SOLORPG_DATA_DIR still overrides it.
xdg = os.path.join(tmp, "xdg")
out = run("import server; print(server.local_data_dir())", {"XDG_DATA_HOME": xdg, "FACET_DB_PATH": new_db,
                                                             "APPDATA": os.path.join(tmp, "appdata")})
check(out.endswith("facet-rpg"), f"default data folder is facet-rpg (got {out!r})")
out = run("import server; print(server.local_data_dir())", {"SOLORPG_DATA_DIR": os.path.join(tmp, "olddir"),
                                                             "FACET_DB_PATH": new_db})
check(out == os.path.join(tmp, "olddir"), f"SOLORPG_DATA_DIR honored (got {out!r})")

# 4. HTTP mode's shared database: facet.db for a new server, solorpg.db if that's what's already there.
probe = ("import db, os, sys; d = sys.argv[1]; db._DATA_DIR = d; print(os.path.basename(db._default_db_path()))")
fresh, old = os.path.join(tmp, "fresh"), os.path.join(tmp, "old")
os.makedirs(fresh)
os.makedirs(old)
open(os.path.join(old, "solorpg.db"), "w").close()
for folder, want in ((fresh, "facet.db"), (old, "solorpg.db")):
    r = subprocess.run([sys.executable, "-c", probe, folder], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "FACET_DB_PATH": new_db})
    check(r.stdout.strip() == want, f"default shared DB in {os.path.basename(folder)} is {want} (got {r.stdout.strip()!r})")

# 5. Per-player databases: an existing solorpg_user_<id>.db is kept; a new player gets facet_user_<id>.db.
shared = os.path.join(tmp, "players", "facet.db")
os.makedirs(os.path.dirname(shared))
open(os.path.join(os.path.dirname(shared), "solorpg_user_alice.db"), "w").close()
out = run("import db, os\n"
          "for uid in ('alice', 'bob'):\n"
          "    t = db.set_current_user_id(uid); print(os.path.basename(db._resolve_db_path())); db.reset_current_user_id(t)",
          {"FACET_DB_PATH": shared})
check(out.split() == ["solorpg_user_alice.db", "facet_user_bob.db"], f"per-player files (got {out.split()!r})")

print(f"{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
