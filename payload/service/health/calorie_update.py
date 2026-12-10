#!/usr/bin/env python3
"""Update old back-solved calorie mirrors from recorded choices, with undo.

No schema changes: archive rows live in the existing config key/value store.
The archive and every repaired value commit in one SQLite transaction.
"""
import argparse
import datetime
import hashlib
import json
import math
from pathlib import Path
import sqlite3
import sys

import calorie_band as rules

MIGRATION = 'calorie-forward-v1'
ARCHIVE_PREFIX = 'calorie_migration_archive:' + MIGRATION + ':'


def migrate(conn, day, stats, *, dry_run=False):
    # Savepoints preserve caller transactions and make the archive/mirror
    # atomic. The no-op path creates neither an archive nor a marker row.
    conn.execute('SAVEPOINT calorie_update')
    try:
        cfg = dict(conn.execute('SELECT key,value FROM config'))
        if not cfg.get('calorie_target_kcal'):
            return 'absent'
        if rules.chosen_terms(conn)['override']:
            return 'owner-override'
        phase, metric = rules.goal_selection(conn)
        if not phase or rules.chosen_pace(conn, phase, metric) is None:
            return 'missing-pace'
        try:
            bmr = float(cfg['calorie_bmr'])
            if not math.isfinite(bmr) or bmr <= 0:
                raise ValueError('bmr')
            for key in ('weight_kg', 'height_cm'):
                if not math.isfinite(float(stats[key])) or float(stats[key]) <= 0:
                    raise ValueError(key)
        except (KeyError, TypeError, ValueError):
            return 'missing-body'
        t = rules.forward_terms(conn, day, stats, bmr)
        # Never write seed steps or invent an unrecorded job answer.
        if not t['steps_known'] or cfg.get('activity_job') not in rules.JOBS:
            return 'missing-activity'
        if rules.invariant(t, t['food']['deficit'], where='update forward terms'):
            return 'invalid'
        activity = t['activity']
        after = {k: str(v) for k, v in dict(
            deficit_kcal=t['deficit'], surplus_kcal=t['surplus'],
            calorie_chosen_deficit_kcal=t['deficit'], calorie_chosen_surplus_kcal=t['surplus'],
            calorie_goal_pace_kcal=t['food']['pace'],
            avg_steps=activity['steps'], other_neat_kcal=t['other_neat'],
            neat_steps_source=activity['source'], neat_steps_days=activity['days'],
            maintenance_low=t['maintenance'], maintenance_mid=t['maintenance'],
            maintenance_high=t['maintenance'], maintenance_activity_policy=rules.ACTIVITY_POLICY,
            maintenance_basis='start_estimate', maintenance_pal_mid='',
            maintenance_pal_other_required='', maintenance_mismatch='',
            calorie_target_kcal=t['target']).items()}
        # Any independent-term mismatch (including an in-band remainder plug)
        # is repaired. Metadata alone does not migrate a correct current card.
        numeric = ('deficit_kcal', 'surplus_kcal', 'other_neat_kcal',
                   'maintenance_mid', 'calorie_target_kcal')
        def differs(key):
            try:
                return float(cfg[key]) != float(after[key])
            except (KeyError, ValueError, TypeError):
                return True
        if not any(differs(key) for key in numeric):
            return 'present'
        if dry_run:
            return 'pending'
        before = {key: cfg.get(key) for key in after}
        # Nutrition constraints precede config in subsequent consults. Repair
        # their values too; preserve every other source/anchor/status column.
        constraints = []
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ledger_constraint'").fetchone():
            constraints = [dict(id=row[0], key=row[1], before=row[2], after=after[row[1]])
                for row in conn.execute("SELECT id,key,value FROM ledger_constraint "
                    "WHERE class='nutrition' AND status='active' "
                    "AND key IN ('deficit_kcal','surplus_kcal')")]
        record = dict(migration=MIGRATION, at=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      day=str(day), goal_signature=rules.goal_signature(conn),
                      provenance=dict(pace=t['food']['pace'], phase=phase, metric=metric,
                                      activity=activity, job=t['job'], bmr=bmr,
                                      weight_kg=stats['weight_kg'], height_cm=stats['height_cm']),
                      before=before, after=after, constraints=constraints)
        key = ARCHIVE_PREFIX + hashlib.sha256(json.dumps(
            [before, after, constraints, record['at']], sort_keys=True).encode()).hexdigest()
        conn.execute('INSERT INTO config(key,value) VALUES(?,?)',
                     (key, json.dumps(record, ensure_ascii=False, sort_keys=True)))
        for row in constraints:
            conn.execute('UPDATE ledger_constraint SET value=? WHERE id=?', (row['after'], row['id']))
        conn.executemany('INSERT INTO config(key,value) VALUES(?,?) '
                         'ON CONFLICT(key) DO UPDATE SET value=excluded.value', after.items())
        return 'changed'
    except Exception:
        conn.execute('ROLLBACK TO calorie_update')
        raise
    finally:
        conn.execute('RELEASE calorie_update')


def restore(conn, key):
    """Explicit developer undo; refuse to overwrite intervening owner edits."""
    with conn:
        row = conn.execute('SELECT value FROM config WHERE key=?', (key,)).fetchone()
        if not key.startswith(ARCHIVE_PREFIX) or not row:
            raise ValueError('unknown calorie archive')
        record = json.loads(row[0])
        if (rules.chosen_terms(conn)['override'] or
                rules.goal_signature(conn) != record['goal_signature']):
            raise ValueError('owner goal/override changed since migration')
        cfg = dict(conn.execute('SELECT key,value FROM config'))
        if any(cfg.get(k) != v for k, v in record['after'].items()):
            raise ValueError('calorie values changed since migration')
        for item in record['constraints']:
            current = conn.execute('SELECT value FROM ledger_constraint WHERE id=?', (item['id'],)).fetchone()
            if not current or str(current[0]) != item['after']:
                raise ValueError('nutrition constraint changed since migration')
        for k, value in record['before'].items():
            if value is None:
                conn.execute('DELETE FROM config WHERE key=?', (k,))
            else:
                conn.execute('UPDATE config SET value=? WHERE key=?', (value, k))
        for item in record['constraints']:
            conn.execute('UPDATE ledger_constraint SET value=? WHERE id=?', (item['before'], item['id']))
        # Keep the archive and distinguish it from an applied migration.
        conn.execute('UPDATE config SET key=? WHERE key=?', (key + ':restored:' +
                     datetime.datetime.now(datetime.timezone.utc).isoformat(), key))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).absolute().parents[2])
    parser.add_argument('--today', default=datetime.date.today().isoformat())
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--restore', help='archive config key to undo')
    args = parser.parse_args()
    args.root = args.root.resolve()
    db = args.root / 'database/kit_life.db'
    if not db.is_file():
        print('CALORIE_UPDATE status=absent')
        return
    sys.path.insert(0, str(args.root / 'database'))
    import kit_life as life
    with sqlite3.connect(db.as_uri() + ('?mode=ro' if args.dry_run else '?mode=rw'), uri=True) as conn:
        if args.restore:
            if args.dry_run:
                raise ValueError('restore cannot use dry-run')
            restore(conn, args.restore)
            status = 'restored'
        else:
            status = migrate(conn, args.today, life.body_stats_for_conn(conn), dry_run=args.dry_run)
    print('CALORIE_UPDATE status=' + status)
    if status == 'invalid':
        raise SystemExit(1)


if __name__ == '__main__':
    main()
