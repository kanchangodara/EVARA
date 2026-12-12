"""EVARA doctor-visit summary: builds report data from the user's real records (only the sections they pick) and renders a PDF.
Questions and terminology are generated from the actual symptoms, tags, severities and check-ins in the chosen date range."""
import io, datetime as dt
from collections import Counter, defaultdict
from xml.sax.saxutils import escape

DISCLAIMER = 'Personal health summary prepared by the user with EVARA. It is not a diagnosis or medical advice.'
GLOSSARY = {
 'Luteal phase': 'The days between ovulation and the next period, usually about 12 to 14 days. Bloating, headaches, poor sleep and mood changes are commonly reported here.',
 'Follicular phase': 'The part of the cycle from the first day of a period until ovulation.',
 'Ovulation': 'When an ovary releases an egg, often around the middle of a cycle, although timing varies.',
 'Menstruation': 'The monthly bleed. Doctors count cycle days from its first day.',
 'Cycle length': 'The number of days from the first day of one period to the first day of the next.',
 'Dysmenorrhea': 'The medical term for painful periods or period cramps.',
 'Cyclical pain': 'Pain that rises and falls in step with the menstrual cycle rather than happening at random.',
 'Pelvic pain': 'Pain in the lower abdomen or pelvis. Its pattern, timing and relation to the cycle help doctors work out what to check.',
 'Migraine': 'A headache disorder that is often throbbing and may come with light or sound sensitivity or nausea. Only a clinician can tell it from other headaches.',
 'PMS': 'Premenstrual syndrome: physical or emotional symptoms in the days before a period that ease once it starts.',
 'PMDD': 'Premenstrual dysphoric disorder: a more severe form of premenstrual mood symptoms. Only a clinician can assess it.',
 'Ferritin': 'A blood test that shows stored iron. Low iron can go with tiredness, so a doctor may check it.',
 'Thyroid function tests': 'Blood tests that show how the thyroid gland is working. Doctors sometimes check them when tiredness or mood changes persist.',
 'Fatigue': 'Ongoing tiredness that rest does not fully fix. Doctors ask when it happens, how long it lasts and what else changes with it.',
 'Abdominal bloating': 'A feeling of fullness or swelling in the abdomen. Timing around meals and the cycle is useful to share.',
 'Insomnia': 'Difficulty falling or staying asleep. How often and for how long it happens is useful to share.',
 'Brain fog': 'A non-medical phrase for trouble concentrating or thinking clearly. Describe what you notice and when.',
 'Nausea': 'A feeling of needing to vomit. Note timing, triggers and anything that helps.',
 'Anxiety': 'Persistent worry or tension. Share how often it happens and how much it affects your day.'}
BY_SYMPTOM = {'headache': ['Migraine', 'Cyclical pain'], 'cramp': ['Dysmenorrhea', 'Cyclical pain'], 'pelvic': ['Pelvic pain', 'Cyclical pain'],
 'bloat': ['Abdominal bloating'], 'fatigue': ['Fatigue', 'Ferritin', 'Thyroid function tests'], 'energy': ['Fatigue', 'Ferritin', 'Thyroid function tests'],
 'insomnia': ['Insomnia'], 'sleep': ['Insomnia'], 'mood': ['PMS', 'PMDD'], 'anxiety': ['Anxiety'], 'nausea': ['Nausea'], 'fog': ['Brain fog']}
BY_TAG = {'Luteal phase': 'Luteal phase', 'Follicular phase': 'Follicular phase', 'Ovulation': 'Ovulation', 'Period': 'Menstruation'}
Q = {'headache': ['Could my headaches be migraines, and which features should I track to help tell?', 'Which headache symptoms should make me seek care quickly rather than wait?'],
 'cramp': ['What could explain my period cramps, and would an examination or scan help?'],
 'pelvic': ['What could explain my pelvic pain, and would an examination or scan be useful?'],
 'bloat': ['What might be behind my bloating, and could food, stress or my cycle be involved?'],
 'fatigue': ['Would blood tests such as ferritin (iron stores), thyroid function or vitamin levels be useful for me?'],
 'energy': ['Would blood tests such as ferritin (iron stores), thyroid function or vitamin levels be useful for me?'],
 'insomnia': ['What could be affecting my sleep, and which non-medication approaches could I try first?'],
 'mood': ['Could my mood changes be linked to my cycle (for example PMS or PMDD), and what support is available?'],
 'anxiety': ['What support is available for the anxiety I have been noticing?'],
 'nausea': ['What could be causing my nausea, and what should I note about when it happens?'],
 'back': ['Could my back pain be related to my cycle or something else worth checking?'],
 'fog': ['Could my difficulty concentrating be connected to sleep, iron, thyroid or my cycle?']}

def d(s): return dt.date.fromisoformat(s[:10])
def avg(a): return sum(a) / len(a) if a else 0

def cycle_info(starts, cycle_len=None, regularity=None, today=None):
    """Average length from recorded period starts when there are 2+ gaps, otherwise the length the user entered."""
    today = today or dt.date.today(); st = sorted({d(s) for s in starts}); gaps = [(b - a).days for a, b in zip(st, st[1:]) if 15 <= (b - a).days <= 90]
    info = {'recorded_starts': [s.isoformat() for s in st], 'gaps': gaps, 'average': None, 'source': None, 'next_start': None, 'fertile': None}
    if len(gaps) >= 2: info['average'], info['source'] = round(avg(gaps)), 'the average gap between your recorded periods'
    elif cycle_len: info['average'], info['source'] = int(cycle_len), 'the cycle length you entered'
    if st and info['average']:
        nx = st[-1] + dt.timedelta(days=info['average'])
        if nx >= today:
            info['next_start'] = nx.isoformat()
            if regularity != 'irregular':       # ovulation is typically ~14 days before the next period; shown only as an estimate
                ov = nx - dt.timedelta(days=14); info['fertile'] = [(ov - dt.timedelta(days=5)).isoformat(), (ov + dt.timedelta(days=1)).isoformat()]
    return info

def symptom_stats(E):
    g = defaultdict(list)
    for e in E: g[e['symptom']].append(e)
    out = []
    for n, L in g.items():
        tags = Counter(t for e in L for t in e['tags']); reg = Counter(e.get('region') for e in L if e.get('region')); dur = [e['duration_min'] for e in L if e.get('duration_min')]
        out.append({'name': n, 'count': len(L), 'avg': round(avg([e['severity'] for e in L]), 1), 'max': max(e['severity'] for e in L),
                    'first': min(e['datetime'] for e in L)[:10], 'last': max(e['datetime'] for e in L)[:10], 'top_tags': [t for t, _ in tags.most_common(3)],
                    'regions': [r for r, _ in reg.most_common(2)], 'avg_duration_min': round(avg(dur)) if dur else None, 'tag_counts': dict(tags)})
    return sorted(out, key=lambda s: (-s['count'], s['name']))

def questions(stats, E, wellness):
    qs, seen = [], set()
    def add(q):
        if q not in seen: seen.add(q); qs.append(q)
    for s in stats[:5]:
        low, cyc = s['name'].lower(), sum(s['tag_counts'].get(t, 0) for t in ('Period', 'Luteal phase'))
        for k, L in Q.items():
            if k in low or (k == 'cramp' and 'period pain' in low):
                for q in L: add(q)
        if s['count'] >= 3 and cyc / s['count'] >= .5: add(f"{cyc} of my {s['count']} {s['name'].lower()} entries fall around my period or luteal phase. Could they be linked to my cycle?")
        if s['max'] >= 4: add(f"My {s['name'].lower()} reached {s['max']} out of 5 at its worst. When should I seek urgent care for it?")
        if s['avg_duration_min']: add(f"My {s['name'].lower()} episodes last about {s['avg_duration_min']} minutes on average. Is that typical?")
    ps = [e for e in E if 'Poor sleep' in e['tags']]
    if len(ps) >= 3: add(f"I logged poor sleep alongside {len(ps)} symptom entries. How much could sleep be contributing, and what could help?")
    st = [e for e in E if 'High stress' in e['tags']]
    if len(st) >= 3: add(f"High stress was tagged on {len(st)} entries. Could stress be making these symptoms worse?")
    if wellness.get('n') and wellness.get('sleep') and wellness['sleep'] <= 2.5: add(f"My average sleep rating in this period was {wellness['sleep']} out of 5. What should we look at first?")
    if E: add(f"I logged {len(E)} symptom entries in this period. What should I keep tracking before our next visit, and when should we follow up?")
    return qs

def terminology(stats, E):
    terms = []
    def add(t):
        if t in GLOSSARY and t not in terms: terms.append(t)
    for s in stats:
        low = s['name'].lower()
        for k, L in BY_SYMPTOM.items():
            if k in low: [add(t) for t in L]
    for e in E:
        for t in e['tags']:
            if t in BY_TAG: add(BY_TAG[t])
    return [{'term': t, 'meaning': GLOSSARY[t]} for t in terms[:12]]

def build(user, entries, checkins, periods, opts, prefs=None):
    """Returns only the sections the user ticked."""
    fr, to = opts['from'], opts['to']; S = opts.get('sections', {})
    E = sorted([e for e in entries if fr <= e['datetime'][:10] <= to], key=lambda e: e['datetime'])
    C = sorted([c for c in checkins if fr <= c['day'] <= to], key=lambda c: c['day'])
    stats = symptom_stats(E)
    w = {'n': len(C)}
    for k in ('mood', 'sleep', 'energy', 'discomfort'):
        v = [c[k] for c in C if c.get(k)]; w[k] = round(avg(v), 1) if v else None
    rep = {'generated': dt.date.today().isoformat(), 'from': fr, 'to': to, 'sections': [k for k, v in S.items() if v], 'disclaimer': DISCLAIMER, 'counts': {'entries': len(E), 'checkins': len(C)}}
    if S.get('profile'): rep['profile'] = {'name': user['name'], 'age': user['age'], 'dob': user['dob']}
    if S.get('symptoms'): rep['symptoms'] = stats
    if S.get('timeline'): rep['timeline'] = [{k: e.get(k) for k in ('datetime', 'symptom', 'severity', 'duration_min', 'region', 'tags')} for e in E]
    if S.get('severity'):
        wk = defaultdict(list)
        for e in E:
            x = d(e['datetime']); wk[(x - dt.timedelta(days=x.weekday())).isoformat()].append(e['severity'])
        obs = []
        for t in ('Period', 'Luteal phase', 'Poor sleep', 'High stress'):
            a = [e['severity'] for e in E if t in e['tags']]; b = [e['severity'] for e in E if t not in e['tags']]
            if len(a) >= 3 and len(b) >= 3: obs.append(f"Average severity was {avg(a):.1f} on entries tagged '{t}' ({len(a)}) and {avg(b):.1f} on the others ({len(b)}).")
        rep['severity'] = {'by_symptom': [{'name': s['name'], 'avg': s['avg'], 'max': s['max'], 'count': s['count']} for s in stats], 'weekly': [{'week': k, 'avg': round(avg(v), 1), 'n': len(v)} for k, v in sorted(wk.items())], 'observations': obs}
    if S.get('wellness'): rep['wellness'] = {**w, 'days': [{k: c.get(k) for k in ('day', 'mood', 'sleep', 'energy', 'discomfort')} for c in C]}
    if S.get('cycle') and user.get('tracking') == 'full':
        starts = [p['start_date'] for p in periods] + ([user['lmp']] if user.get('lmp') else [])
        ci = cycle_info(starts, user.get('cycle_len'), user.get('regularity'))
        rep['cycle'] = {**ci, 'periods': [p for p in periods if fr <= p['start_date'] <= to], 'note': 'Recorded dates were entered by the user. The next-period and fertile-window dates are estimates only.'}
    if S.get('questions'): rep['questions'] = questions(stats, E, w)
    if S.get('terminology'): rep['terminology'] = terminology(stats, E)
    if S.get('notes'): rep['notes'] = [{'datetime': e['datetime'], 'symptom': e['symptom'], 'notes': e['notes']} for e in E if e.get('notes')]
    if S.get('appointment_notes') and opts.get('appointment_notes'): rep['appointment_notes'] = opts['appointment_notes']
    return rep

# ------------------------------------------------------------------ PDF (reportlab)
def _t(s): return escape(str(s if s is not None else '')).encode('cp1252', 'replace').decode('cp1252').replace('\u2019', "'")
def fd(s): return d(s).strftime('%d %b %Y')
def fdt(s): return dt.datetime.strptime(s[:16], '%Y-%m-%dT%H:%M').strftime('%d %b %Y, %H:%M')

def render_pdf(rep):
    from reportlab.lib.pagesizes import A4
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable, KeepTogether
    WINE, BURG, ROSE, GOLD, IVORY, CREAM = (colors.HexColor(h) for h in ('#3B1728', '#64263D', '#C18A96', '#C5A477', '#F4E9E5', '#F8F3EC'))
    body = ParagraphStyle('b', fontName='Helvetica', fontSize=9.5, leading=13.5, textColor=colors.HexColor('#2B101D'))
    sm = ParagraphStyle('s', parent=body, fontSize=8.5, leading=11.5, textColor=colors.HexColor('#64263D'))
    h2 = ParagraphStyle('h', fontName='Times-Bold', fontSize=15, leading=19, textColor=BURG, spaceBefore=14, spaceAfter=2)
    cell = ParagraphStyle('c', parent=body, fontSize=8.5, leading=11)
    P = lambda t, st=body: Paragraph(_t(t), st)
    story = []
    def head(t): story.extend([P(t, h2), HRFlowable(width='100%', thickness=1, color=GOLD, spaceAfter=6)])
    def table(rows, widths, header=True):
        data = [[Paragraph(_t(c), ParagraphStyle('th', parent=cell, textColor=colors.white, fontName='Helvetica-Bold') if (header and i == 0) else cell) for c in r] for i, r in enumerate(rows)]
        t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1 if header else 0)
        st = [('VALIGN', (0, 0), (-1, -1), 'TOP'), ('GRID', (0, 0), (-1, -1), .3, ROSE), ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3)]
        if header: st += [('BACKGROUND', (0, 0), (-1, 0), WINE)] + [('BACKGROUND', (0, i), (-1, i), IVORY) for i in range(2, len(rows), 2)]
        t.setStyle(TableStyle(st)); story.extend([t, Spacer(1, 4)])
    story.append(P(f"Reporting period: {fd(rep['from'])} to {fd(rep['to'])}   |   Prepared {fd(rep['generated'])}   |   {rep['counts']['entries']} symptom entries, {rep['counts']['checkins']} wellness check-ins", sm))
    story.append(Spacer(1, 6)); story.append(P('This is a personal health summary written by the person named below to help a conversation with a healthcare professional. It is not a diagnosis.', sm))
    if 'profile' in rep:
        p = rep['profile']; head('Profile')
        table([['Name', p['name'] or ''], ['Age', p['age'] or 'Not provided'], ['Date of birth', fd(p['dob']) if p.get('dob') else 'Not provided']], [40, 130], header=False)
    if 'symptoms' in rep:
        head('Symptom history')
        if rep['symptoms']: table([['Symptom', 'Entries', 'Avg severity', 'Highest', 'First / last logged', 'Common context']] + [[s['name'], s['count'], f"{s['avg']} / 5", f"{s['max']} / 5", f"{fd(s['first'])} to {fd(s['last'])}", ', '.join(s['top_tags']) or '-'] for s in rep['symptoms']], [34, 16, 22, 16, 44, 44])
        else: story.append(P('No symptoms were logged in this period.'))
    if 'timeline' in rep:
        head('Symptom timeline')
        if rep['timeline']: table([['Date and time', 'Symptom', 'Severity', 'Duration', 'Notes on context']] + [[fdt(e['datetime']), e['symptom'], f"{e['severity']} / 5", f"{e['duration_min']} min" if e.get('duration_min') else '-', ', '.join(e['tags']) or '-'] for e in rep['timeline']], [38, 38, 20, 20, 62])
        else: story.append(P('No entries in this period.'))
    if 'severity' in rep:
        sv = rep['severity']; head('Severity patterns')
        for s in sv['by_symptom']:
            w = max(2, int(80 * s['avg'] / 5)); bar2 = Table([[P(f"{s['name']} (avg {s['avg']}, highest {s['max']}, {s['count']} entries)", cell), Table([['']], colWidths=[w * mm], rowHeights=[4 * mm], style=[('BACKGROUND', (0, 0), (-1, -1), BURG)])]], colWidths=[85 * mm, 85 * mm]); bar2.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE')])); story.append(bar2)
        if sv['weekly']: story.append(Spacer(1, 6)); table([['Week starting', 'Average severity', 'Entries']] + [[fd(w['week']), f"{w['avg']} / 5", w['n']] for w in sv['weekly']], [50, 40, 30])
        for o in sv['observations']: story.append(P('Observation from the records: ' + o))
        story.append(P('These are descriptions of the logged entries, not medical conclusions.', sm))
    if 'wellness' in rep:
        w = rep['wellness']; head('Wellness observations')
        if w['n']: table([['Check-ins', 'Avg mood', 'Avg sleep quality', 'Avg energy', 'Avg discomfort']] + [[w['n'], *[(f"{w[k]} / 5" if w[k] else 'n/a') for k in ('mood', 'sleep', 'energy', 'discomfort')]]], [28, 28, 40, 30, 36])
        else: story.append(P('No wellness check-ins in this period.'))
    if 'cycle' in rep:
        c = rep['cycle']; head('Menstrual cycle information')
        rows = [['Recorded period starts (entered by the user)', ', '.join(fd(x) for x in c['recorded_starts'][-6:]) or 'None recorded'], ['Average cycle length', f"{c['average']} days (from {c['source']})" if c['average'] else 'Not enough information'],
                ['Estimated next period (estimate)', fd(c['next_start']) if c['next_start'] else 'Not available']]
        if c.get('fertile'): rows.append(['Estimated fertile window (estimate)', f"{fd(c['fertile'][0])} to {fd(c['fertile'][1])}"])
        table(rows, [70, 100], header=False); story.append(P(c['note'], sm))
    if 'questions' in rep:
        head('Questions to ask my doctor')
        for i, q in enumerate(rep['questions'], 1): story.append(P(f'{i}.  {q}'))
        if not rep['questions']: story.append(P('Log some symptoms to generate questions based on your records.'))
    if 'terminology' in rep:
        head('Medical terms worth knowing')
        for t in rep['terminology']: story.append(KeepTogether([P(f"<b>{_t(t['term'])}</b>", body), P(t['meaning'], sm), Spacer(1, 3)]))
    if 'notes' in rep:
        head('Personal notes')
        if rep['notes']: table([['Date', 'Symptom', 'Note']] + [[fdt(n['datetime']), n['symptom'], n['notes']] for n in rep['notes']], [38, 34, 98])
        else: story.append(P('No notes in this period.'))
    if 'appointment_notes' in rep: head('Appointment notes'); story.append(P(rep['appointment_notes']))
    def deco(cv, doc):
        cv.saveState(); w, h = A4
        if doc.page == 1:
            cv.setFillColor(WINE); cv.rect(0, h - 34 * mm, w, 34 * mm, stroke=0, fill=1); cv.setFillColor(GOLD); cv.rect(0, h - 34 * mm, w, 1.2 * mm, stroke=0, fill=1)
            cv.setFillColor(CREAM); cv.setFont('Times-Bold', 26); cv.drawString(18 * mm, h - 17 * mm, 'EVARA'); cv.setFont('Helvetica', 9.5); cv.drawString(18 * mm, h - 24 * mm, "Women's Wellness Companion")
            cv.setFont('Times-Bold', 15); cv.drawRightString(w - 18 * mm, h - 17 * mm, 'Personal Health Summary')
        else: cv.setFillColor(WINE); cv.rect(0, h - 10 * mm, w, 10 * mm, stroke=0, fill=1); cv.setFillColor(CREAM); cv.setFont('Helvetica', 8); cv.drawString(18 * mm, h - 6.5 * mm, 'EVARA  |  Personal Health Summary')
        cv.setFillColor(BURG); cv.setFont('Helvetica', 7.5); cv.drawString(18 * mm, 10 * mm, DISCLAIMER); cv.drawRightString(w - 18 * mm, 10 * mm, f'Page {doc.page}'); cv.restoreState()
    buf = io.BytesIO(); SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=40 * mm, bottomMargin=18 * mm, title='EVARA Personal Health Summary', author='EVARA').build(story, onFirstPage=deco, onLaterPages=deco)
    return buf.getvalue()