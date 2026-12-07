#!/usr/bin/env python3
"""Pack-owned health reminder lifecycle. No selection, rendering, or delivery here."""
import argparse
import os
from pathlib import Path
import plistlib
import re
import subprocess
import sys

ROOT = Path(__file__).absolute().parents[2]
NAME = 'remind-5min'


def config(path):
    values = {}
    for line in path.read_text().splitlines():
        key, sep, value = line.partition('=')
        if sep and not key.lstrip().startswith('#'):
            values[key.strip()] = value.strip().strip('"\'')
    return values


def preflight():
    conf = config(ROOT / '.instance.conf')
    agent = conf.get('DOGANY_AGENT_NAME', '')
    if not re.fullmatch('[a-z][a-z0-9-]*', agent) or conf.get('DOGANY_AGENT_CLASS') != 'domain':
        raise ValueError('health reminders require a named domain instance')
    versions = [v.partition('@')[2] for v in conf.get('DOGANY_PACKS', '').split(',')
                if v.partition('@')[0] == 'kit_life']
    # The framework range gate in older installers prefix-parses prereleases.
    # Check the dev floor here too, before creating any scheduler artifact.
    if len(versions) != 1:
        raise ValueError('kit_life installation version is missing or ambiguous')
    match = re.fullmatch(r'(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?', versions[0])
    if not match:
        raise ValueError('cannot verify installed kit_life version')
    core = tuple(map(int, match.group(1, 2, 3)))
    pre = match.group(4)
    good = (2, 46, 0) <= core < (3, 0, 0)
    if core == (2, 46, 0) and pre:
        identifiers = pre.split('.')
        if any(not re.fullmatch(r'[0-9A-Za-z-]+', v) or
               (v.isdigit() and len(v) > 1 and v[0] == '0') for v in identifiers):
            good = False
        else:
            # SemVer prerelease precedence: numeric identifiers sort before text.
            order = lambda v: (0, int(v)) if v.isdigit() else (1, v)
            good = tuple(map(order, identifiers)) >= ((1, 'dev'), (0, 57))
    if not good:
        raise ValueError('kit_life >=2.46.0-dev.57 <3.0.0 required; found ' + versions[0])
    shell = ROOT / 'routines/remind.sh'
    if '# remind-owner-v1:' not in shell.read_text():
        raise ValueError('shared routines/remind.sh lacks owner forwarding; update the framework')
    if not (ROOT / 'database/reminder_owner.py').is_file():
        raise ValueError('kit reminder ownership routing is missing')
    selector = ROOT / 'database/remind_select.py'
    result = subprocess.run([sys.executable, str(selector), '--help'],
                            capture_output=True, text=True, check=True)
    if '--owner' not in result.stdout:
        raise ValueError('kit selector lacks --owner health')
    # This remains a macOS shipped-unit load, through the framework primitive.
    if os.environ.get('ROUTINE_CTL_OS', os.uname().sysname) != 'Darwin':
        raise ValueError('health reminder shipped-unit activation currently requires macOS')
    for rel in ('routines/lib/routine-ctl.sh', 'routines/cron-guard.sh',
                'routines/bundle/health-remind.sh', 'routines/push.sh'):
        if not (ROOT / rel).is_file():
            raise ValueError('required reminder file missing: ' + rel)
    return agent


def inherit_sent_markers():
    """Carry over the main sender's already-delivered plain keys at handoff.

    Interactive cards already use shared kit keys. Plain sent files are local;
    without this read-only import an update inside a due window could re-send.
    All main-sender keys are safe to inherit: health selection stays constrained.
    Never modify another instance or the shared database.
    """
    registry = (ROOT / 'database/kit_life.db').resolve().parent / 'crew.conf'
    if not registry.is_file():
        return
    for line in registry.read_text().splitlines():
        if not line.startswith('member='):
            continue
        member = Path(line.partition('=')[2].strip())
        if not member.is_absolute() or member.resolve() == ROOT.resolve():
            continue
        conf_path = member / '.instance.conf'
        if not conf_path.is_file() or config(conf_path).get('DOGANY_AGENT_CLASS', 'main') != 'main':
            continue
        for source in (member / '.remind_sent').glob('????-??-??.sent'):
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}\.sent', source.name):
                continue
            delivered = set(source.read_text().splitlines()) - {''}
            target = ROOT / '.remind_sent' / source.name
            existing = set(target.read_text().splitlines()) - {''} if target.is_file() else set()
            if delivered - existing:
                target.parent.mkdir(parents=True, exist_ok=True)
                # Union with the health sender's own state; explicit on/update
                # never erase keys from earlier health deliveries.
                with target.open('a') as stream:
                    stream.write('\n'.join(sorted(delivered - existing)) + '\n')


def unit(agent):
    label = 'com.telegram-skill-bot.' + agent + '.' + NAME
    log = str(ROOT / '.telegram_bot/logs/health-remind')
    return label, {
        'Label': label,
        'ProgramArguments': ['/bin/bash', str(ROOT / 'routines/cron-guard.sh'),
                             '--label', label, '--log', log + '.stdout.log', '--',
                             '/bin/bash', str(ROOT / 'routines/bundle/health-remind.sh')],
        'WorkingDirectory': str(ROOT), 'StartInterval': 300, 'RunAtLoad': False,
        'StandardOutPath': log + '.stdout.log', 'StandardErrorPath': log + '.stderr.log',
        'EnvironmentVariables': {'HOME': str(Path.home()),
                                'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                'LIFEKIT_INSTANCE_ROOT': str(ROOT)},
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('command', choices=('activate', 'on', 'off', 'uninstall', 'check'))
    args = ap.parse_args()
    if args.command in ('off', 'uninstall'):
        # Teardown must still work after a kit downgrade or broken install.
        conf = config(ROOT / '.instance.conf')
        agent = conf.get('DOGANY_AGENT_NAME', '')
        if not re.fullmatch('[a-z][a-z0-9-]*', agent) or conf.get('DOGANY_AGENT_CLASS') != 'domain':
            raise ValueError('health reminder teardown requires a named domain instance')
        label, _ = unit(agent)
        subprocess.run(['/bin/bash', str(ROOT / 'routines/lib/routine-ctl.sh'),
                        'disable', NAME], check=True)
        (ROOT / 'routines' / (label + '.plist')).unlink(missing_ok=True)
        return
    if args.command == 'activate':
        agent = config(ROOT / '.instance.conf').get('DOGANY_AGENT_NAME', '')
        retired = ROOT / '.telegram_bot/retired-routines.tsv'
        label = 'com.telegram-skill-bot.' + agent + '.' + NAME
        if retired.is_file() and any(row.split('\t', 1)[0] == label
                                     for row in retired.read_text().splitlines()):
            print('[health-reminder] intentionally off; keeping retirement record')
            return
    agent = preflight()
    if args.command == 'check':
        return
    inherit_sent_markers()
    label, data = unit(agent)
    path = ROOT / 'routines' / (label + '.plist')
    tmp = path.with_suffix('.plist.tmp')
    tmp.write_bytes(plistlib.dumps(data))
    tmp.replace(path)
    subprocess.run(['/bin/bash', str(ROOT / 'routines/lib/routine-ctl.sh'),
                    'load', NAME], check=True)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print('[health-reminder] ' + str(exc), file=sys.stderr)
        sys.exit(1)
