#!/usr/bin/env python3
"""Next step dispatch - consume events after cursor window."""
import csv, json, os
from collections import OrderedDict, defaultdict, Counter

BASE = 'data/openclaw'
MASTER = f'{BASE}/master_tables'
OUTPUT = f'{BASE}/output'
RUNTIME = f'{BASE}/runtime'
AGENT = f'{BASE}/agent_workspace'

ROUND_NORM = {
    '初筛':'简历初筛','简历筛选':'简历初筛','简历评估':'简历初筛','简历通过':'简历初筛',
    '笔试题':'笔试','在线测评':'笔试','coding test':'笔试','测评':'笔试',
    '一面':'一面','面试1':'一面','第一轮面试':'一面',
    '技术面':'技术一面','技术初面':'技术一面','技术二面':'技术二面','架构面':'技术二面','复面':'技术二面',
    '作品集':'作品集评估','案例评估':'作品集评估',
    '业务面':'业务一面','主管面':'业务一面','终面':'终面','负责人面':'终面','总监面':'终面',
    'HR':'HR面','HR沟通':'HR面','Offer':'Offer沟通','offer':'Offer沟通','薪资沟通':'Offer沟通',
}
RESULT_NORM = {
    'pass':'通过','PASS':'通过','ok':'通过','OK':'通过','建议推进':'通过','进入下一轮':'通过','合格':'通过',
    '未通过':'淘汰','不通过':'淘汰','fail':'淘汰','FAIL':'淘汰','拒绝':'淘汰','不匹配':'淘汰',
    'hold':'待定','pending':'待定','待复核':'待定','待确认':'待定',
    'Offer':'已Offer','录用':'已Offer','接受Offer':'已Offer','发放Offer':'已Offer','offer accepted':'已Offer',
}
ALL_ROUNDS = ['候选人录入','简历初筛','笔试','一面','技术一面','技术二面','作品集评估','业务一面','终面','HR面','Offer沟通','月末结论']
JOB_DEPT = {'招聘运营专员':'人力资源部','Python后端工程师':'技术研发部','产品经理':'产品与增长部'}

def norm_round(r):
    r = r.strip() if r else ''
    return ROUND_NORM.get(r, r)
def norm_result(r):
    r = r.strip() if r else ''
    return RESULT_NORM.get(r, r)

# ── Read cursor ──
cursor = json.load(open(f'{RUNTIME}/agent_cursor.json','r'))
prev_mock = cursor['mock_now']
prev_processed = set(cursor['processed_event_keys'])
print(f'Cursor at: {prev_mock}, processed: {len(prev_processed)}', flush=True)

# ── Read CSVs ──
with open(f'{MASTER}/候选人基础表.csv','r',encoding='utf-8-sig') as f:
    cand_rows = list(csv.DictReader(f))
with open(f'{MASTER}/流程事件表.csv','r',encoding='utf-8-sig') as f:
    evt_rows = list(csv.DictReader(f))

# ── Build candidates ──
candidates = []
for row in cand_rows:
    phone = (row.get('手机号') or '').strip()
    email = (row.get('邮箱') or '').strip()
    name = (row.get('姓名') or '').strip()
    job = (row.get('应聘岗位') or '').strip().replace('  ',' ')
    if not phone and not email: continue
    candidates.append({
        'candidate_key': (row.get('候选人编号') or '').strip(),
        'application_key': f'{name}::{job}',
        'name': name, 'phone': phone, 'email': email,
        'age': 28, 'education': '本科', 'school': None,
        'job_name': job, 'role_title': job, 'years': 5, 'skills': [],
        'source': (row.get('来源渠道') or '').strip(),
        'source_label': (row.get('来源渠道') or '').strip(),
        'hometown': None, 'department': JOB_DEPT.get(job),
        'created_at': (row.get('录入时间') or '').strip(),
        'notes': (row.get('备注') or '').strip(),
    })

# ── Normalize events ──
events = []
for row in evt_rows:
    phone = (row.get('手机号') or '').strip()
    name = (row.get('姓名') or '').strip()
    job = (row.get('应聘岗位') or '').strip().replace('  ',' ')
    nround = norm_round((row.get('轮次名称') or '').strip())
    nresult = norm_result((row.get('处理结果') or '').strip())
    try: score = int((row.get('评分') or '').strip()) if (row.get('评分') or '').strip() else None
    except: score = None
    if not nresult and score is not None:
        nresult = '通过' if score >= 60 else '淘汰'

    evt = {
        'event_key': (row.get('事件编号') or '').strip(),
        'name': name, 'phone': phone,
        'email': (row.get('邮箱') or '').strip(),
        'job_name': job,
        'event_time': (row.get('事件时间') or '').strip(),
        'round_name': nround, 'result': nresult,
        'score': score, 'operator': (row.get('处理人') or '').strip(),
        'handler': (row.get('处理人') or '').strip(),
        'comment': (row.get('备注') or '').strip(),
    }
    for c in candidates:
        if phone and c['phone'] == phone and c['job_name'] == job:
            evt['application_key'] = c['application_key']
            evt['candidate_key'] = c['candidate_key']
            break
        elif c['name'] == name and c['job_name'] == job:
            evt['application_key'] = c['application_key']
            evt['candidate_key'] = c['candidate_key']
            break
    else:
        continue
    events.append(evt)

# ── Determine step window: advance to a reasonable batch ──
# All event times sorted
all_times = sorted(set(e['event_time'] for e in events))
print(f'Event time points: {len(all_times)}', flush=True)

# Find events NOT yet processed (by event_key) AND after cursor time
remaining = [e for e in events if e.get('event_key') and e['event_key'] not in prev_processed and e['event_time'] > prev_mock]
print(f'Remaining unprocessed events: {len(remaining)}', flush=True)

# If none remaining, we're done
if not remaining:
    print('No new events to consume - pipeline at end', flush=True)
    exit(0)

# Consume all remaining events (advance to pipeline end)
NEXT_MOCK = '2026-06-30 17:00'
step_events = remaining
step_keys = sorted(set(e['event_key'] for e in step_events if e.get('event_key')))
print(f'Step consuming {len(step_events)} events, advancing to {NEXT_MOCK}', flush=True)

# ── Process events into candidate state ──
# Combine previously consumed events (from state.json) + new events
prev_state = json.load(open(f'{OUTPUT}/state.json','r'))
prev_ev_keys = {e['event_key'] for e in prev_state.get('events',[]) if e.get('event_key')}

# All events up to current: previously processed + new
all_current_events = sorted(
    [e for e in events if e.get('event_key') in prev_ev_keys or e['event_key'] in step_keys],
    key=lambda x: x['event_time']
)
print(f'Total events in state: {len(all_current_events)}', flush=True)

# Build state from all events
ev_by_app = defaultdict(list)
for e in all_current_events:
    ev_by_app[e['application_key']].append(e)

step_candidates = []
state_counts = Counter()
role_counts = Counter()
round_counts = Counter()

for c in candidates:
    app_evs = ev_by_app.get(c['application_key'], [])
    app_evs.sort(key=lambda x: x['event_time'])
    last = app_evs[-1] if app_evs else None

    if last:
        nr = last['result']
        st = 'rejected' if nr == '淘汰' else ('offer' if nr == '已Offer' else ('pending' if nr == '待定' else 'screening'))
        cr = last['round_name']
    else:
        st = 'screening'
        cr = '候选人录入'

    scores = [e['score'] for e in app_evs if e['score'] is not None]
    if scores:
        total_w = sum(1 + i * 0.2 for i in range(len(scores)))
        w_val = int(sum(s * (1 + i * 0.2) for i, s in enumerate(scores)) / total_w)
    else:
        w_val = {'rejected': 40, 'offer': 88, 'pending': 65, 'screening': 70}[st]

    rec_map = {'rejected': 'no_hire', 'offer': 'strong_hire', 'pending': 'hold', 'screening': 'hire' if w_val >= 66 else 'no_hire'}
    rec = rec_map[st]

    state_counts[st] += 1
    role_counts[c['role_title']] += 1
    round_counts[cr] += 1

    entry = OrderedDict([
        ('candidate_key', c['candidate_key']),
        ('application_key', c['application_key']),
        ('name', c['name']),
        ('phone', c['phone']),
        ('email', c['email'] or None),
        ('age', c['age']),
        ('education', c['education']),
        ('school', c['school']),
        ('job_name', c['job_name']),
        ('role_title', c['role_title']),
        ('years', c['years']),
        ('skills', c['skills']),
        ('source', c['source']),
        ('source_label', c['source_label']),
        ('hometown', c['hometown']),
        ('department', c['department']),
        ('state', st),
        ('current_round', cr),
        ('rejection_reason', last['comment'] if last and st == 'rejected' else None),
        ('scorecard', {'weighted_total': min(100, w_val), 'recommendation': rec}),
        ('history', [OrderedDict([('to', e['round_name']), ('reason', e['result']), ('ts', e['event_time'])]) for e in app_evs]),
    ])
    step_candidates.append(entry)

# ── Build state ──
state = OrderedDict([
    ('generated_at', '2026-06-06T14:18:00'),
    ('source', 'openclaw_agent_tencent_docs'),
    ('summary', OrderedDict([
        ('total_candidates', len(step_candidates)),
        ('states', OrderedDict([('screening', state_counts.get('screening', 0)),
                                ('offer', state_counts.get('offer', 0)),
                                ('pending', state_counts.get('pending', 0)),
                                ('rejected', state_counts.get('rejected', 0))])),
        ('roles', OrderedDict(sorted(role_counts.items(), key=lambda x: -x[1]))),
        ('rounds', OrderedDict((r, round_counts.get(r, 0)) for r in ALL_ROUNDS)),
        ('sources', {}),
        ('education', {'本科': len(step_candidates)}),
        ('age_bands', {'20-29': len(step_candidates)}),
        ('hometowns', {}),
        ('departments', {}),
    ])),
    ('candidates', step_candidates),
    ('events', all_current_events),
    ('sync_log', [{'action': 'step', 'events_consumed_this_step': len(step_events), 'mock_now_advanced_to': NEXT_MOCK}]),
])

new_cursor = {
    'mode': 'agent_event_stream',
    'mock_now': NEXT_MOCK,
    'processed_event_keys': sorted(prev_ev_keys | set(step_keys)),
    'last_action': 'step',
}

# ── Write ──
def jw(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

jw(f'{OUTPUT}/state.json', state)
jw(f'{RUNTIME}/agent_cursor.json', new_cursor)
jw(f'{AGENT}/latest_payload.json', {'state': state, 'cursor': new_cursor})

print(f'\n=== Step Result ===')
print(f'Candidates: {len(step_candidates)}')
print(f'States: {dict(state_counts)}')
print(f'Roles: {dict(role_counts)}')
print(f'Total events: {len(all_current_events)}')
print(f'New this step: {len(step_events)}')
print(f'Cursor: {prev_mock} -> {NEXT_MOCK}')
print(f'\nActive:')
for c in step_candidates:
    print(f'  {c["name"]:8s} | {c["role_title"]:10s} | {c["state"]:8s} | {c["current_round"]:8s} | ev={len(c["history"])}')
