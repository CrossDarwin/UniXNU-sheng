#!/usr/bin/env python3
"""Run the fast host-side regression subset for the sheng m2v bot-debug build.

The subset is the pure host checks (no device, no image build, no UniXNU kits or built trees) for the paths a bot-debug hardware
run exercises: boot log and sleep, frame timing, Wi-Fi scan and modem, input, audio and power. The checks that compile C or C++ with
sanitizers or read a built XNU tree are not in the subset; run those through their own scripts when their inputs are present. Running them before a boot package
catches wiring regressions in about a minute instead of a six minute hardware run.

    python3 scripts/run-fast-checks.py            # run the subset in parallel
    python3 scripts/run-fast-checks.py --list     # print the subset
    python3 scripts/run-fast-checks.py --only wifi,gpu
    python3 scripts/run-fast-checks.py --jobs 4 --timeout 180

Each check runs from the device repository root with PYTHONDONTWRITEBYTECODE=1. The exit status is 1 when any check fails or
times out, 2 when a listed script is missing.
"""
import argparse
import concurrent.futures
import os
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# group -> scripts (without .py). Keep each entry cheap and device independent.
SUBSET = {
    'boot': ['check-boot-log-host', 'check-boot-log-prev-host', 'check-sheng-sleep-host', 'check-lid-clamshell-host',
             'check-touch-lid-host'],
    'cpu': ['check-sheng-frame-timing'],
    'wifi': ['check-wifi-scan-policy-host', 'check-wifi-scan-result-host', 'check-qrtr-host', 'check-wn8030-host',
             'check-modem-fw-host'],
    'input': ['check-keyboard-service-host', 'check-keyboard-cover-host', 'check-keyboard-trace-host', 'check-focus-pen-host',
              'check-geni-i2c-host'],
    'audio': ['check-audio-stream-host', 'check-audioreach-host', 'check-cs35l43-host', 'check-gpr-host'],
    'power': ['check-battery-host', 'check-charger-auth-host'],
}


def selected(only):
    names = [group for group in SUBSET if not only or group in only]
    return [(group, script) for group in names for script in SUBSET[group]]


def run(item, timeout):
    group, script = item
    path = ROOT / 'scripts' / f'{script}.py'
    if not path.is_file():
        return group, script, 'MISSING', 0.0, ''
    started = time.monotonic()
    proc = None
    try:
        proc = subprocess.Popen([sys.executable, str(path)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors='replace', start_new_session=True,
                                env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
        out, err = proc.communicate(timeout=timeout)
        state = 'PASS' if proc.returncode == 0 else 'FAIL'
        tail = '\n'.join((out + err).strip().splitlines()[-3:])
    except subprocess.TimeoutExpired:
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.communicate(timeout=2)
            except subprocess.TimeoutExpired:
                for stream in (proc.stdout, proc.stderr):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError:
                            pass
                try:
                    proc.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    pass
        state, tail = 'TIMEOUT', ''
    except OSError as exc:
        state, tail = 'FAIL', str(exc)
    return group, script, state, time.monotonic() - started, tail


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--list', action='store_true', help='print the subset and exit')
    parser.add_argument('--only', default='', help='comma separated groups: ' + ','.join(SUBSET))
    parser.add_argument('--jobs', type=int, default=4)
    parser.add_argument('--timeout', type=int, default=180, help='seconds per check')
    parser.add_argument('--config', default=str(ROOT / 'configs/m2v-bot-debug-fast.toml'),
                        help='fast bot-debug profile config (validated if present)')
    parser.add_argument('--show-hw', action='store_true', help='print streamlined hardware profile settings and exit')
    args = parser.parse_args()
    cfg = {}
    cfg_path = Path(args.config)
    if cfg_path.is_file():
        cfg = tomllib.loads(cfg_path.read_text())
    if args.show_hw:
        hw = cfg.get('hardware', {})
        print(f"profile={hw.get('profile', 'pure-obs')} no_stock_audio={hw.get('no_stock_audio', True)} autoreset={hw.get('autoreset', 360)}")
        return 0
    only = {item for item in args.only.split(',') if item}
    unknown = only - set(SUBSET)
    if unknown:
        parser.error('unknown group: ' + ','.join(sorted(unknown)))
    items = selected(only)
    if args.list:
        for group, script in items:
            print(f'{group:9} {script}')
        return 0
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(lambda item: run(item, args.timeout), items))
    for group, script, state, seconds, tail in results:
        print(f'{state:8} {seconds:6.1f}s {group:9} {script}')
        if state in ('FAIL', 'TIMEOUT') and tail:
            print('\n'.join('           ' + line for line in tail.splitlines()))
    counts = {state: sum(1 for result in results if result[2] == state) for state in ('PASS', 'FAIL', 'TIMEOUT', 'MISSING')}
    print(f'{len(results)} checks in {time.monotonic() - started:.1f}s: ' + ', '.join(f'{n} {s}' for s, n in counts.items() if n))
    if counts['MISSING']:
        return 2
    return 1 if counts['FAIL'] or counts['TIMEOUT'] else 0


if __name__ == '__main__':
    sys.exit(main())
