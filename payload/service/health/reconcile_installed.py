#!/usr/bin/env python3
"""Reconcile installed health artifacts from recorded owner choices.

No onboarding, consent writes or program migrations run here. HK passes can
run with partial consent: the ingestion engine skips each unapproved kind.
Owner-retired routine labels always win over the saved link answer.
"""
import argparse
import os
from pathlib import Path
import sqlite3
import subprocess

HK_PASSES = (("hk-ingest-early", "04:50"),
             ("hk-ingest-morning", "09:00"),
             ("hk-ingest-preretro", "20:55"))
HK_SCRIPT = "routines/bundle/hk-ingest.sh"


def outcome(artifact, status, detail=""):
    print("RECONCILE\t%s\t%s\t%s" % (
        artifact, status, str(detail).replace("\n", " ")), flush=True)


def hk_enabled(root):
    from health_link import LINK_KINDS

    db = root / "database/kit_life.db"
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        answer = conn.execute("SELECT value FROM config WHERE key='health_link'").fetchone()
        if not answer or answer[0] not in ("linked", "pending"):
            return False
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                            "AND name='ingest_consent'").fetchone():
            return False
        active = {r[0] for r in conn.execute(
            "SELECT kind FROM ingest_consent WHERE source='healthkit' "
            "AND revoked_at IS NULL")}
        return bool(active.intersection(LINK_KINDS))


def retired_labels(root):
    path = root / ".telegram_bot/retired-routines.tsv"
    try:
        return {line.split("\t", 1)[0] for line in path.read_text().splitlines()}
    except FileNotFoundError:
        return set()


def reconcile_schedulers(root, dry_run=False):
    try:
        from session_start_action import instance_owner

        enabled = hk_enabled(root)
        owner = instance_owner(root)
        retired = retired_labels(root)
    except (ImportError, OSError, ValueError, sqlite3.Error) as exc:
        outcome("HK_STATE", "failed", exc)
        return False
    ctl = os.environ.get("ROUTINE_CTL_SH") or root / "routines/lib/routine-ctl.sh"
    env = dict(os.environ, PROJECT_ROOT=str(root), ROUTINE_CTL_RETIRE_RECORD="0")
    ok = True
    for name, at in HK_PASSES:
        label = "com.telegram-skill-bot.%s.%s" % (owner, name)
        is_retired = label in retired
        desired = enabled and not is_retired
        detail = at if desired else ("owner-retired" if is_retired else "not linked or no active consent")
        if dry_run:
            outcome(name, "would-enable" if desired else "would-disable", detail)
            continue
        args = ["bash", str(ctl), "enable", name, HK_SCRIPT, at] if desired else [
            "bash", str(ctl), "disable", name]
        try:
            result = subprocess.run(args, cwd=root, env=env, capture_output=True,
                                    text=True, timeout=120)
            if result.returncode:
                outcome(name, "failed", "rc=%s %s %s" % (
                    result.returncode, result.stdout, result.stderr))
                ok = False
            else:
                outcome(name, "enabled" if desired else "off", detail)
        except (OSError, subprocess.TimeoutExpired) as exc:
            outcome(name, "failed", exc)
            ok = False
    return ok


def reconcile_lazy_steps(root, dry_run=False):
    args = ["bash", str(root / "routines/bundle/health-install-ensure.sh"), "--reconcile"]
    if dry_run:
        args.append("--dry-run")
    try:
        result = subprocess.run(args, cwd=root, env=dict(os.environ, PROJECT_ROOT=str(root)),
                                timeout=300)
        if result.returncode:
            outcome("INSTALL_ENSURE", "failed", "rc=%s; see artifact lines above" % result.returncode)
            return False
    except (OSError, subprocess.TimeoutExpired) as exc:
        outcome("INSTALL_ENSURE", "failed", exc)
        return False
    return True


def reconcile_rx_store(dry_run=False):
    """AHLT-175: a session open across this install gets its stored
    prescription filled before the install returns, so its next set tap does
    not compute it (a detached fill left a window where that tap computed). Never fails the install: a missing store only costs that
    tap a recompute."""
    if dry_run:
        return
    try:
        import rx_snapshot
        started = rx_snapshot.prefill_open(wait=True)
        outcome("RX_STORE", "prefill", ",".join(started) or "-")
    except Exception as exc:  # noqa: BLE001
        outcome("RX_STORE", "skipped", exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    schedulers_ok = reconcile_schedulers(root, args.dry_run)
    lazy_ok = reconcile_lazy_steps(root, args.dry_run)
    reconcile_rx_store(args.dry_run)
    return 0 if schedulers_ok and lazy_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
