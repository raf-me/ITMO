"""Run your Python solver locally and validate its JSON output."""

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

from validate import VALIDATORS, read_json, unique_keys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('instance', type=Path)
    parser.add_argument('solver', type=Path)
    args = parser.parse_args()
    try:
        instance = read_json(args.instance)
        validate = VALIDATORS[instance['task']]
        started = time.monotonic()
        timed_out = False
        data = args.instance.read_bytes()
        # JSON may come from an editor that adds a UTF-8 byte order mark.
        data = data.removeprefix(b'\xef\xbb\xbf')
        try:
            run = subprocess.run([sys.executable, '-u', str(args.solver)], input=data,
                                 stdout=subprocess.PIPE, timeout=10, check=False)
            output, exit_code = run.stdout, run.returncode
        except subprocess.TimeoutExpired as error:
            timed_out = True
            output, exit_code = error.stdout or b'', None
    except (OSError, KeyError, ValueError) as error:
        print(error, file=sys.stderr)
        return 2

    elapsed = time.monotonic() - started
    costs = []
    errors = []
    for line in output[:2 * 1024 * 1024].splitlines()[:256]:
        if len(line) > 128 * 1024:
            break
        try:
            parts = validate(instance, json.loads(line, object_pairs_hook=unique_keys))
            costs.append(sum(parts.values()))
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            errors.append(str(error))
    report = {'valid_candidates': len(costs), 'best_cost': min(costs, default=None),
              'elapsed_s': round(elapsed, 3), 'timeout': timed_out, 'exit_code': exit_code}
    if errors:
        report['first_problem'] = errors[0]
    print(json.dumps(report, ensure_ascii=False))
    return 0 if costs else 1


if __name__ == '__main__':
    raise SystemExit(main())
