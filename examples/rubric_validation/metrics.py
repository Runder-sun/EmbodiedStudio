"""SYSTEM_VERIFICATION_ONLY: common scoring statistics for frozen cohorts."""
import argparse
from collections import Counter, defaultdict
import json
import random
from pathlib import Path

BOOTSTRAP_SEED = 20261117
BOOTSTRAP_REPETITIONS = 10000
COHORTS = ('同集诊断', '未见盲测', '真实多本体数采')
COUNTS = ('N', 'labelled', 'valid', 'tp', 'tn', 'fp', 'fn', 'unknown', 'error',
          'unlabelled', 'positive', 'negative')
RATES = ('coverage', 'accuracy', 'fpr', 'fnr', 'balancedAccuracy', 'correctOverN', 'LBC')


def ratio(a, b):
    return a / b if b else None


def counts(rows):
    result = dict.fromkeys(COUNTS, 0)
    for row in rows:
        truth = row['truth']
        prediction = row.get('prediction')
        status = row.get('scoreStatus', row.get('status'))
        result['N'] += 1
        if truth is not None and type(truth) is not bool:
            raise ValueError('truth must be independently labelled boolean or null')
        if status != 'scored':
            result['error'] += 1
        elif prediction is None:
            result['unknown'] += 1
        elif type(prediction) is not bool:
            raise ValueError('scored prediction must be boolean or null')
        if truth is None:
            result['unlabelled'] += 1
            continue
        result['labelled'] += 1
        result['positive' if truth else 'negative'] += 1
        if status == 'scored' and type(prediction) is bool:
            result['valid'] += 1
            result[('tp' if prediction else 'fn') if truth else ('fp' if prediction else 'tn')] += 1
    return result


def rates(c):
    tp, tn, fp, fn = (c[k] for k in ('tp', 'tn', 'fp', 'fn'))
    fpr, fnr = ratio(fp, fp + tn), ratio(fn, fn + tp)
    return dict(coverage=ratio(c['valid'], c['N']),
                accuracy=ratio(tp + tn, c['valid']), fpr=fpr, fnr=fnr,
                balancedAccuracy=1 - (fpr + fnr) / 2 if fpr is not None and fnr is not None else None,
                correctOverN=ratio(tp + tn, c['N']))


def layout_rate(c):
    if c['positive'] and c['negative']:
        return .5 * (c['tp'] / c['positive'] + c['tn'] / c['negative'])
    return None


def mean_defined(values):
    return sum(values) / len(values) if values and all(v is not None for v in values) else None


def group_counts(rows):
    tasks = defaultdict(list)
    for row in rows:
        tasks[row['taskId']].append(row)
    return {tid: counts(tasks[tid]) for tid in sorted(tasks)}


def aggregate(groups):
    total = {key: sum(group[key] for group in groups) for key in COUNTS}
    return {**total, **rates(total), 'LBC': mean_defined([layout_rate(c) for c in groups])}


def percentile(values, p):
    ordered = sorted(values)
    if not ordered:
        return None
    index = (len(ordered) - 1) * p
    lower = int(index)
    upper = min(lower + 1, len(ordered) - 1)
    return ordered[lower] + (index - lower) * (ordered[upper] - ordered[lower])


def bootstrap(groups, paired=None):
    """Sample whole tasks, including all their dependent cases and layouts."""
    rng = random.Random(BOOTSTRAP_SEED)
    samples = {key: [] for key in RATES}
    for _ in range(BOOTSTRAP_REPETITIONS if groups else 0):
        indices = [rng.randrange(len(groups)) for _ in groups]
        sample = aggregate([groups[i] for i in indices])
        if paired is not None:
            other = aggregate([paired[i] for i in indices])
            sample = {key: other[key] - sample[key]
                      if other[key] is not None and sample[key] is not None else None for key in RATES}
        for key in RATES:
            if sample[key] is not None:
                samples[key].append(sample[key])
    return {key: {'interval': [percentile(values, .025), percentile(values, .975)],
                  'definedReplicates': len(values)}
            for key, values in samples.items()}


def metrics(rows, *, confidence=True):
    groups = group_counts(rows)
    result = aggregate(list(groups.values()))
    result.update(taskCount=len(groups),
                  statusCounts=dict(Counter(row.get('scoreStatus',row.get('status')) for row in rows)),
                  perTask={tid: {**c, **rates(c), 'LBC': layout_rate(c)}
                                                for tid, c in groups.items()})
    if confidence:
        result.update(bootstrapSeed=BOOTSTRAP_SEED, bootstrapRepetitions=BOOTSTRAP_REPETITIONS,
                      taskBootstrap95CI=bootstrap(list(groups.values())))
    return result


def paired_metrics(before, after):
    def keys(rows):
        result = {(r['taskId'], r['caseId']): (r['truth'], r.get('factsSha256')) for r in rows}
        if len(result) != len(rows):
            raise ValueError('duplicate case identity')
        return result
    if keys(before) != keys(after):
        raise ValueError('paired comparison requires identical case identities, truth and facts digests')
    left, right = group_counts(before), group_counts(after)
    return bootstrap(list(left.values()), list(right.values()))


def comparison_markdown(cohorts):
    """Each cohort must contain its own before/after results; absent cells stay blank."""
    if set(cohorts) - set(COHORTS):
        raise ValueError('unknown evaluation cohort')
    lines = ['<!-- SYSTEM_VERIFICATION_ONLY -->', '| 指标 | ' +
             ' | '.join(f'{cohort}·{version}' for cohort in COHORTS for version in ('修改前', '修改后')) + ' |',
             '|---|' + '---:|' * 6]
    fields = [('Valid/N', None), ('TP', 'tp'), ('TN', 'tn'), ('FP', 'fp'), ('FN', 'fn'),
              ('Unknown', 'unknown'), ('Error', 'error'), ('Acc.（条件）', 'accuracy'),
              ('FPR（条件）', 'fpr'), ('FNR（条件）', 'fnr'), ('BA（条件）', 'balancedAccuracy'),
              ('全分母判对率', 'correctOverN'), ('LBC（任务等权）', 'LBC')]
    for label, key in fields:
        cells = []
        for cohort in COHORTS:
            for version in ('before', 'after'):
                value = cohorts.get(cohort, {}).get(version)
                if value is None:
                    cells.append('—')
                elif key is None:
                    cells.append(f"{value['valid']}/{value['N']}")
                elif value[key] is None:
                    cells.append('—')
                elif key in RATES:
                    cells.append(f'{value[key]:.2%}')
                else:
                    cells.append(str(value[key]))
        lines.append('| ' + ' | '.join([label, *cells]) + ' |')
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path)
    parser.add_argument('--markdown', action='store_true', help='input is a cohort-to-before/after metrics mapping')
    args = parser.parse_args()
    data = json.loads(args.input.read_text())
    print(comparison_markdown(data) if args.markdown else
          json.dumps(metrics(data['rows'] if isinstance(data, dict) else data), indent=2, allow_nan=False))
