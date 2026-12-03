"""Offline Drivee log evaluator. See methodology.md for evidence contracts."""
import argparse
from collections import Counter
import csv
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import sys
import time
import unittest

COLUMNS = 'ts speaker order_id action bid text real_ts'.split()
ORDER = re.compile(r'(?:[0-9]+|market|theatre)')
WORDS = re.compile(r'[^\W_]+(?:[-‐‑][^\W_]+)*', re.UNICODE)
ACTIONS = {'assistant': {'announce', 'recommend', 'info'}, 'driver': {'command'}}
CSV_FIELD = r'(?:[^",\r\n]*|"(?:""|[^"])*")'


def timestamp(value, real=False):
    pattern = (r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}(?:Z|[+-]\d\d:\d\d)'
               if real else r'\d{4}-\d\d-\d\d \d\d:\d\d:\d\d')
    if not re.fullmatch(pattern, value):
        raise ValueError('timestamp format')
    return datetime.fromisoformat(value)


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def read_csv(path, columns):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        lines = []
        def capture():
            for line in stream:
                lines.append(line)
                yield line
        reader = csv.reader(capture(), strict=True)
        if next(reader, None) != columns:
            raise ValueError(f'{path.name}: expected header {",".join(columns)}')
        record_pattern = re.compile(','.join([CSV_FIELD]*len(columns)))
        if not record_pattern.fullmatch(''.join(lines).rstrip('\r\n')):
            raise ValueError(f'{path.name}: malformed header')
        lines.clear()
        for index, row in enumerate(reader, 1):
            if len(row) != len(columns):
                raise ValueError(f'{path.name}: record {index}: wrong field count')
            if not record_pattern.fullmatch(''.join(lines).rstrip('\r\n')):
                raise ValueError(f'{path.name}: record {index}: malformed quoting')
            lines.clear()
            yield index, dict(zip(columns, row))


def stat(hist):
    size = hist.total()
    if not size:
        return dict(n=0, mean=None, median=None, min=None, max=None, p95=None, p99=None)
    ranks = [(size+1)//2, size//2+1, (95*size+99)//100, (99*size+99)//100]
    values = sorted(hist)
    picked = []
    count = 0
    for value in values:
        count += hist[value]
        while len(picked) < len(ranks) and ranks[len(picked)] <= count:
            picked.append(value)
    return dict(n=size, mean=sum(k*v for k,v in hist.items())/size,
                median=(picked[0]+picked[1])/2, min=values[0], max=values[-1],
                p95=picked[2], p99=picked[3])


def speed(ms):
    return next((points for limit, points in [(1000,20),(1500,16),(2000,12),(3000,6)]
                 if ms <= limit), 0)


def criterion(maximum, score, missing, **metrics):
    return dict(maximum=maximum, score=score,
                status='NOT_EVALUABLE' if score is None else 'COMPLETE',
                missing=missing, **metrics)


def read_evidence(paths, manifest):
    if not any(paths.values()):
        return {}
    if not manifest.get('session_id') or not manifest.get('log_sha256'):
        raise ValueError('Evidence requires manifest session_id and log_sha256')
    evidence = {}
    schemas = {'labels': 'session_id order_id useful', 'timing': 'session_id driver_row assistant_row',
               'acoustic': 'session_id driver_row assistant_row speech_end_ms answer_start_ms evidence',
               'lifecycle': 'session_id row order_id ts available evidence'}
    for name, path in paths.items():
        if path is None:
            continue
        if name == 'commands':
            with path.open(encoding='utf-8-sig') as source:
                rows = [json.loads(line) for line in source if line.strip()]
        else:
            rows = [row for _, row in read_csv(path, schemas[name].split())]
        if any(row['session_id'] != manifest['session_id'] for row in rows):
            raise ValueError(f'{name}: session mismatch')
        indexed = {}
        for row in rows:
            key = row[{'labels':'order_id','commands':'case_id','timing':'driver_row',
                       'acoustic':'driver_row','lifecycle':'row'}[name]]
            if name in ('timing','acoustic','lifecycle'):
                key = int(key)
                if key < 1:
                    raise ValueError(f'{name}: invalid row number')
            if not key or key in indexed:
                raise ValueError(f'{name}: empty or duplicate key')
            if name == 'labels' and (not ORDER.fullmatch(key) or row['useful'] not in ('0','1')):
                raise ValueError('labels: invalid order or useful flag')
            indexed[key] = row
        evidence[name] = indexed
    return evidence


def command_score(commands, transcripts):
    successes = observed = 0
    missing = []
    used = set()
    for case, row in commands.items():
        turn = row.get('driver_row')
        if type(turn) is not int or turn not in transcripts or turn in used:
            raise ValueError(f'{case}: invalid or reused driver row')
        used.add(turn)
        if 'utterance' in row and row['utterance'] != transcripts[turn]:
            raise ValueError(f'{case}: utterance mismatch')
        required = ('expected_action','observed_action','expected_parameters','observed_parameters',
                    'expected_final_state','observed_final_state','attempts','clarification_observed','evidence')
        if any(row.get(field) is None for field in required):
            missing.append(case)
            continue
        if (type(row['attempts']) is not int or row['attempts'] < 1
                or type(row['clarification_observed']) is not bool
                or any(not isinstance(row[k], dict) for k in required[2:6])
                or any(not isinstance(row[k], str) or not row[k].strip()
                       for k in ('expected_action','observed_action','evidence'))):
            raise ValueError(f'{case}: invalid command observation')
        observed += 1
        successes += (row['attempts'] == 1 and not row['clarification_observed']
                      and all(row['expected_'+key] == row['observed_'+key]
                              for key in ('action','parameters','final_state')))
    if len(commands) != 10:
        missing.append('exactly ten command observations')
    return criterion(20, 2*successes if not missing else None, missing,
                     correct=successes, observed=observed, expected=10, formula='2 × correct')


def evaluate(log, manifest, paths, validate_only=False):
    report = dict(rows=0, issues=[], issue_counts=Counter(), criteria={}, total=None)
    def issue(severity, code, row=None, detail=None):
        report['issue_counts'][severity] += 1
        if len(report['issues']) < 50:
            report['issues'].append(dict(severity=severity, code=code, row=row, detail=detail))
    report['log_sha256'] = digest(log)
    if 'log_sha256' in manifest and manifest['log_sha256'] != report['log_sha256']:
        raise ValueError('manifest log hash mismatch')
    evidence = read_evidence(paths, manifest)
    labels = evidence.get('labels', {})
    useful = {key for key, row in labels.items() if row['useful'] == '1'}
    timings = evidence.get('timing', {})
    acoustic = evidence.get('acoustic', {})
    if not set(acoustic).issubset(timings):
        raise ValueError('acoustic: missing timing row for measured pair')
    life = evidence.get('lifecycle', {})
    commands = evidence.get('commands', {})
    relevant_rows = set(timings)
    used_replies = set()
    for row in timings.values():
        reply = row['assistant_row']
        if reply:
            reply = int(reply)
            if reply < 1 or reply in used_replies:
                raise ValueError('timing: invalid or reused assistant row')
            used_replies.add(reply)
            relevant_rows.add(reply)
    command_rows = {row.get('driver_row') for row in commands.values()}
    real_times, transcripts = {}, {}
    lengths, latency, diagnostic_latency = Counter(), Counter(), Counter()
    recommendations, promotions, stale = set(), set(), set()
    unknown_life = repeats = driver_count = 0
    last_real = last_ts = None
    coincident = set()
    seen_life = set()
    try:
        for index, row in read_csv(log, COLUMNS):
            report['rows'] = index
            try:
                local, real = timestamp(row['ts']), timestamp(row['real_ts'], True)
                who, action, order = row['speaker'], row['action'], row['order_id']
                if action not in ACTIONS.get(who, ()) or not row['text'].strip():
                    raise ValueError('speaker/action or missing text')
                if order and not ORDER.fullmatch(order):
                    raise ValueError('invalid order ID')
                if action in ('announce','recommend') and not order:
                    raise ValueError('missing order ID')
                if row['bid'] and (not re.fullmatch(r'[0-9]+', row['bid']) or int(row['bid']) <= 0):
                    raise ValueError('invalid bid')
            except ValueError as exc:
                issue('ERROR','INVALID_RECORD',index,str(exc))
                continue
            if last_real is not None and (real < last_real or local < last_ts):
                issue('ERROR','CHRONOLOGY',index)
            if real != last_real:
                coincident.clear()
            identity = tuple(row.values())
            if identity in coincident:
                issue('WARNING','DUPLICATE',index)
            coincident.add(identity)
            last_real, last_ts = real, local
            if index in relevant_rows:
                real_times[index] = (who, real)
            if who == 'driver':
                driver_count += 1
                if index in command_rows:
                    transcripts[index] = row['text']
            else:
                lengths[len(WORDS.findall(row['text']))] += 1
            if action == 'recommend':
                repeats += order in recommendations
                recommendations.add(order)
            if action in ('announce','recommend'):
                promotions.add(order)
                if order in useful:
                    proof = life.get(index)
                    if proof is None:
                        unknown_life += 1
                    else:
                        seen_life.add(index)
                        if (proof['order_id'] != order or proof['ts'] != row['ts']
                                or proof['available'] not in ('0','1') or not proof['evidence'].strip()):
                            raise ValueError(f'lifecycle: mismatched evidence for record {index}')
                        if proof['available'] == '0':
                            stale.add(order)
    except (ValueError, UnicodeError, csv.Error) as exc:
        issue('ERROR','CSV_OR_EVIDENCE',detail=str(exc))
    if not report['rows']:
        issue('ERROR','NO_EVENTS')
    if set(life) != seen_life:
        issue('ERROR','UNMATCHED_LIFECYCLE')
    if not manifest.get('session_id') or not manifest.get('log_sha256'):
        issue('INFO','SESSION_UNVERIFIABLE')
    report['validation'] = 'ERROR' if report['issue_counts']['ERROR'] else 'PASS'
    if validate_only or report['validation'] == 'ERROR':
        return report
    for driver, pair in timings.items():
        if real_times.get(driver, (None,))[0] != 'driver':
            raise ValueError('timing: driver_row does not reference a driver')
        if not pair['assistant_row']:
            if driver in acoustic:
                raise ValueError('acoustic: measurement references an unpaired command')
            continue
        reply = int(pair['assistant_row'])
        if real_times.get(reply, (None,))[0] != 'assistant' or reply <= driver:
            raise ValueError('timing: assistant_row does not reference a subsequent assistant')
        delta = real_times[reply][1] - real_times[driver][1]
        milliseconds = delta // timedelta(milliseconds=1)
        diagnostic_latency[milliseconds] += 1
        measurement = acoustic.get(driver)
        if measurement:
            if (measurement['assistant_row'] != pair['assistant_row'] or not measurement['evidence'].strip()
                    or not all(re.fullmatch(r'[0-9]+', measurement[field])
                               for field in ('speech_end_ms', 'answer_start_ms'))):
                raise ValueError('acoustic: invalid pair or missing evidence')
            duration = int(measurement['answer_start_ms']) - int(measurement['speech_end_ms'])
            if duration < 0:
                raise ValueError('acoustic: answer precedes speech end')
            latency[duration] += 1
        elif manifest.get('origin') == 'synthetic_fixture':
            latency[milliseconds] += 1
    tp = len(recommendations & useful)
    fp = len(recommendations & (labels.keys() - useful))
    fn = len(useful - recommendations)
    unknown_recs = recommendations - labels.keys()
    label_complete = bool(labels) and manifest.get('labels_complete') is True
    precision = tp/len(recommendations) if label_complete and not unknown_recs and recommendations else None
    recall = tp/len(useful) if label_complete and useful else None
    utility = 20*(precision+recall) if precision is not None and recall is not None else None
    phrase = stat(lengths)
    words = phrase['mean']
    word_penalty = 10 if words is not None and words > 20 else 5 if words is not None and words > 12 else 0
    bad = len((promotions & labels.keys()) - useful)
    unclassified = len(promotions - labels.keys())
    latency_stats = stat(latency)
    base = speed(latency_stats['median']) if latency else None
    speed_missing = []
    missing_acoustic = manifest.get('origin') != 'synthetic_fixture' and any(
        pair['assistant_row'] and driver not in acoustic for driver, pair in timings.items()
    )
    if len(timings) != driver_count or base is None or missing_acoustic:
        speed_missing.append('complete acoustic pairing ledger with at least one valid pair')
    if unclassified or unknown_life:
        speed_missing.append('labels and lifecycle evidence for promoted orders')
    report['criteria'] = {
        'utility': criterion(40, utility, [] if utility is not None else ['complete labels and nonzero denominators'],
                             tp=tp if labels else None, fp=fp if labels else None,
                             fn=fn if label_complete else None, precision=precision, recall=recall,
                             precision_denominator=len(recommendations), recall_denominator=len(useful) if label_complete else None,
                             f1=(2*tp/(2*tp+fp+fn)) if utility is not None else None,
                             formula='20 × precision + 20 × recall', unknown_recommended=len(unknown_recs)),
        'understanding': command_score(commands, transcripts),
        'speed': criterion(20, None if speed_missing else max(0,base-2*len(stale)), speed_missing,
                           **latency_stats, p50=latency_stats['median'], missing_pairs=driver_count-latency.total(),
                           base=base, stale_orders=sorted(stale), stale_penalty=2*len(stale),
                           diagnostic_real_ts=stat(diagnostic_latency),
                           formula='max(0, median bracket − 2 × stale useful orders)'),
        'unobtrusiveness': criterion(20, None if unclassified else max(0,20-bad-word_penalty),
                                    ['labels for promoted orders'] if unclassified else [], **phrase,
                                    above_12=sum(v for k,v in lengths.items() if k>12),
                                    above_20=sum(v for k,v in lengths.items() if k>20),
                                    repeated_recommendations=repeats, bad_orders=None if unclassified else bad,
                                    word_penalty=word_penalty, penalty=None if unclassified else bad+word_penalty,
                                    formula='max(0, 20 − bad orders − word penalty)'),
    }
    scores = [item['score'] for item in report['criteria'].values()]
    observed_scores = [score for score in scores if score is not None]
    report['subtotal'] = sum(observed_scores) if observed_scores else None
    if None not in scores:
        report['total'] = report['subtotal']
    return report


def peak_rss():
    if sys.platform != 'win32':
        import resource
        value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return value if sys.platform == 'darwin' else value*1024
    import ctypes
    from ctypes import wintypes
    class Counters(ctypes.Structure):
        _fields_ = [('cb', wintypes.DWORD), ('faults', wintypes.DWORD)] + [
            (field, ctypes.c_size_t) for field in
            ('peak','current','peak_paged','paged','peak_nonpaged','nonpaged','pagefile','peak_pagefile')]
    counters = Counters()
    counters.cb = ctypes.sizeof(counters)
    kernel = ctypes.WinDLL('kernel32')
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    call = ctypes.WinDLL('psapi').GetProcessMemoryInfo
    call.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    return counters.peak if call(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.cb) else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['validate','evaluate','self-test'])
    for name in ('log','manifest','labels','commands','timing','acoustic','lifecycle'):
        parser.add_argument('--'+name, type=Path)
    parser.add_argument('--run-id')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    if args.mode == 'self-test':
        return not unittest.TextTestRunner(verbosity=2).run(
            unittest.defaultTestLoader.discover(str(root/'tests'))).wasSuccessful()
    if not args.log or not re.fullmatch(r'[a-z0-9][a-z0-9_-]{2,63}', args.run_id or ''):
        parser.error('expected --log and a unique --run-id (3–64 lowercase letters, digits, _ or -)')
    started, cpu = time.perf_counter(), time.process_time()
    manifest = {}
    paths = {name:getattr(args,name) for name in ('labels','commands','timing','acoustic','lifecycle')}
    inputs = {'log':args.log,'manifest':args.manifest,**paths}
    if args.mode == 'validate':
        paths = {}
    try:
        if args.manifest:
            manifest = json.loads(args.manifest.read_text(encoding='utf-8-sig'))
            if (not isinstance(manifest,dict) or manifest.get('origin') not in
                    ('synthetic_fixture','internal','final_trial')):
                raise ValueError('invalid manifest origin')
        result = evaluate(args.log, manifest, paths, args.mode == 'validate')
    except (OSError, ValueError, KeyError, TypeError, csv.Error) as exc:
        result = dict(validation='ERROR', total=None, criteria={}, issues=[dict(severity='ERROR',detail=str(exc))])
    origin = manifest.get('origin','unverified') if isinstance(manifest,dict) else 'unverified'
    if origin not in ('synthetic_fixture','internal','final_trial'):
        origin = 'unverified'
    out = root/'results'/origin/args.run_id
    out.mkdir(parents=True, exist_ok=False)
    result.update(run_id=args.run_id, origin=origin, manifest=manifest, sources={
        key:dict(path=str(path), bytes=path.stat().st_size, sha256=digest(path))
        for key,path in inputs.items() if path and path.is_file()})
    result['resources'] = dict(wall_s=time.perf_counter()-started, cpu_s=time.process_time()-cpu,
                               peak_rss_bytes=peak_rss(), workers=1)
    summary = json.dumps(result, ensure_ascii=False, indent=2)+'\n'
    markdown = [f'# Drivee / {args.run_id}', '', f'Origin: {origin}. Validation: {result["validation"]}.',
                f'Rows: {result.get("rows","unknown")}. Total: {result["total"]}.',
                '', '| Criterion | Score | Maximum | Status | Missing |',
                '|---|---:|---:|---|---|']
    for name,item in result['criteria'].items():
        markdown.append(f'| {name} | {item["score"]} | {item["maximum"]} | {item["status"]} | {", ".join(item["missing"])} |')
    markdown += ['', '## Evidence, metrics and diagnostics', '', '~~~json', summary.rstrip(), '~~~', '']
    (out/'report.json').write_text(summary, encoding='utf-8')
    (out/'report.md').write_text('\n'.join(markdown), encoding='utf-8')
    print(out)
    return result['validation'] == 'ERROR'


if __name__ == '__main__':
    sys.exit(main())
