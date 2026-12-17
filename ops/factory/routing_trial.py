"""Shadow evaluation only. Never dispatch work or tune on the held-out repeat."""
from collections import defaultdict


def evaluate(rows, features):
    """Learn a nearest-neighbour policy from first attempts on *other* tasks.

    Features are measured before inference. Compare verified delivery first,
    then elapsed active time. Never use a peer from a different portfolio.
    """
    pairs = defaultdict(dict)
    for name,row in rows.items():
        cohort,_,trial = name.partition('/')
        if cohort not in ('control78','control79'):
            continue
        case,_,suffix = trial.rpartition('-r')
        repeat,_,arm = suffix.partition('-')
        if case in features and repeat in ('0','1') and arm in ('factory','solo'):
            pairs[cohort,case,repeat][arm] = row
    report = {}
    for (cohort,case,repeat),pair in pairs.items():
        if repeat!='1' or not eligible(pair):
            continue
        training = []
        for (pool,other,r),example in pairs.items():
            if pool!=cohort or other==case or r!='0' or not eligible(example):
                continue
            if example['factory']['source']!=pair['factory']['source']:
                continue
            if not any(row['status']=='verified' for row in example.values()):
                continue
            distance = sum(abs(a-b) for a,b in zip(features[case],features[other],strict=True))
            winner = min(example,key=lambda arm:(example[arm]['status']!='verified',
                                                 example[arm]['active_seconds'],arm!='solo'))
            training.append((distance,other,winner))
        if training:
            _,neighbor,choice=min(training)
            report[f'{cohort}/{case}']=dict(neighbor=neighbor,choice=choice,
                outcomes={arm:{k:row[k] for k in ('status','active_seconds','tokens')}
                          for arm,row in pair.items()})
    return report


def eligible(pair):
    return (set(pair)=={'solo','factory'} and
            all(row.get('status') in ('verified','failed') and row.get('interventions')==0
                and row.get('source') and not row.get('missing')
                and isinstance(row.get('active_seconds'),(int,float)) and row['active_seconds']>0
                for row in pair.values()))


def shadow(rows):
    import math
    import portfolio
    import stress_trial

    cases = portfolio.CASES | stress_trial.cases(portfolio.task)
    features = {key:(math.log1p(len(case['request'].split())),
                     math.log1p(len(case['files'])),
                     math.log1p(sum(len(v) for v in case['files'].values())))
                for key,case in cases.items()}
    return evaluate(rows,features)
