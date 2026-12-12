"""Run: python test_app.py   (uses a throwaway SQLite file; never touches your PostgreSQL data)"""
import os, tempfile, sqlite3
f = os.path.join(tempfile.mkdtemp(), 't.db')
os.environ['DATABASE_URL'] = 'sqlite:///' + f
import app as A

ok = 0
def check(name, cond, detail=''):
    global ok
    print(('PASS ' if cond else 'FAIL ') + name + ('' if cond else '  -> ' + str(detail)))
    assert cond, name
    ok += 1

def client():
    c = A.app.test_client()
    c.csrf = c.get('/api/me').json['csrf']
    return c
def call(c, m, u, j=None, csrf=True):
    h = {'X-CSRF-Token': c.csrf} if csrf else {}
    return getattr(c, m)(u, json=j if j is not None else {}, headers=h)
def signup(c, email, name='Asha Rao'):
    r = call(c, 'post', '/api/register', {'name': name, 'email': email, 'password': 'Sup3rsecret', 'confirm': 'Sup3rsecret'})
    c.csrf = r.json['csrf']; return r
ONB = {'age': 29, 'skip_menstrual': True, 'tracking': 'full'}
E = lambda i, s='Headache': {'id': i, 'symptom': s, 'severity': 4, 'datetime': '2026-11-20T09:30', 'tags': ['Poor sleep'], 'notes': 'n'}

check('health endpoint reports server + database', A.app.test_client().get('/api/health').json == {'ok': True, 'database': 'sqlite'})
a = client()

check('anon /app redirects to /', a.get('/app').status_code == 302)
check('anon API entries -> 401', a.get('/api/entries').status_code == 401)
check('POST without CSRF -> 403', call(a, 'post', '/api/login', {}, csrf=False).status_code == 403)
check('cross-origin Origin -> 403', a.post('/api/login', json={}, headers={'X-CSRF-Token': a.csrf, 'Origin': 'https://evil.example'}).status_code == 403)
check('weak password rejected', call(a, 'post', '/api/register', {'name': 'A', 'email': 'a@x.io', 'password': 'short', 'confirm': 'short'}).status_code == 422)
check('mismatched confirm rejected', call(a, 'post', '/api/register', {'name': 'A', 'email': 'a@x.io', 'password': 'Sup3rsecret', 'confirm': 'nope'}).json['fields'].get('confirm') is not None)
r = signup(a, 'asha@example.com')
check('register ok + HttpOnly/SameSite cookie', r.status_code == 201 and 'HttpOnly' in r.headers['Set-Cookie'] and 'SameSite=Lax' in r.headers['Set-Cookie'])

check('duplicate email -> 409', call(client(), 'post', '/api/register', {'name': 'B', 'email': 'ASHA@example.com', 'password': 'Sup3rsecret', 'confirm': 'Sup3rsecret'}).status_code == 409)
raw = sqlite3.connect(f).execute('select pw_hash from users').fetchone()[0]
check('password stored hashed', 'Sup3rsecret' not in raw and raw.startswith(('scrypt:', 'pbkdf2:', '$argon2')))
check('not onboarded: /app redirects', a.get('/app').status_code == 302)
check('onboarding: age required', call(a, 'post', '/api/onboarding', {'tracking': 'full'}).json['fields'].get('age') is not None)
check('onboarding: DOB/age mismatch', 'dob' in call(a, 'post', '/api/onboarding', {**ONB, 'dob': '1960-01-01'}).json['fields'])
check('onboarding: bad cycle length', 'cycle_len' in call(a, 'post', '/api/onboarding', {'age': 29, 'cycle_len': 5, 'tracking': 'full'}).json['fields'])
check('onboarding: skip menstrual ok', call(a, 'post', '/api/onboarding', ONB).json['user']['onboarded'] is True)
check('profile edit: name + cycle details later', call(a, 'put', '/api/profile', {'name': 'Asha R.', 'age': 29, 'cycle_len': 28, 'tracking': 'symptoms_only'}).json['user']['name'] == 'Asha R.')
check('onboarded: /app served', a.get('/app').status_code == 200)

check('add entry', call(a, 'post', '/api/entries', E('e1')).status_code == 201)
check('invalid entry rejected', call(a, 'post', '/api/entries', {'symptom': 'x', 'severity': 9, 'date': '2026-01-01'}).status_code == 422)
d = a.get('/api/entries').json
check('entry round-trips (datetime + tags + notes)', len(d['entries']) == 1 and d['entries'][0]['tags'] == ['Poor sleep'] and d['entries'][0]['datetime'] == '2026-11-20T09:30')

legacy = [E('old-1'), E('old-2', 'Bloating'), E('e1'), {'symptom': '', 'severity': 3, 'date': 'bad'}]
r = call(a, 'post', '/api/entries/import', {'entries': legacy}).json
check('import: added 2, 1 duplicate, 1 invalid skipped', (r['added'], r['duplicates'], r['skipped']) == (2, 1, 1))
check('import is additive (3 entries)', len(r['entries']) == 3)
old = {'id': 'L1', 'symptom': 'Cramps', 'severity': 3, 'date': '2026-11-01', 'time': '08:15', 'cycle': 'Period', 'context': ['High stress'], 'notes': ''}
r = call(a, 'post', '/api/entries/import', {'entries': [old]}).json
check('older entry shape is converted on import', r['added'] == 1 and r['entries'][-1]['datetime'] == '2026-11-01T08:15' and r['entries'][-1]['tags'] == ['Period', 'High stress'])
r = call(a, 'post', '/api/entries/import', {'entries': legacy}).json
check('re-import adds nothing (idempotent)', r['added'] == 0 and len(r['entries']) == 4)

b = client(); signup(b, 'bea@example.com', 'Bea'); call(b, 'post', '/api/onboarding', ONB)

check("user B sees none of A's entries", b.get('/api/entries').json['entries'] == [])
call(b, 'post', '/api/entries', E('e1', 'Cramps'))
check('same client id is isolated per user', [x['symptom'] for x in b.get('/api/entries').json['entries']] == ['Cramps'])
call(b, 'delete', '/api/entries')
check("B clearing data does not touch A", len(a.get('/api/entries').json['entries']) == 4)
call(a, 'post', '/api/entries/replace', {'entries': [E('s1'), E('s2')]})
check('replace (sample case) works', len(a.get('/api/entries').json['entries']) == 2)
GE = lambda c: {x['id']: x for x in c.get('/api/entries').json['entries']}
call(a, 'post', '/api/entries', {**E('r1'), 'region': 'head'})
check('body region saved', GE(a)['r1']['region'] == 'head')
call(a, 'post', '/api/entries', {**E('r2'), 'region': 'tentacle'})
check('invalid region ignored', GE(a)['r2']['region'] is None)
check('edit own entry', call(a, 'put', '/api/entries/r1', {**E('r1'), 'severity': 2, 'notes': 'edited', 'region': 'neck'}).status_code == 200 and GE(a)['r1']['notes'] == 'edited' and GE(a)['r1']['region'] == 'neck')
check("cannot edit another user's entry", call(b, 'put', '/api/entries/r1', E('r1')).status_code == 404 and GE(a)['r1']['notes'] == 'edited')
check("cannot delete another user's entry", call(b, 'delete', '/api/entries/r1').status_code == 404 and 'r1' in GE(a))
check('delete own entry (then 404)', call(a, 'delete', '/api/entries/r1').status_code == 200 and call(a, 'delete', '/api/entries/r1').status_code == 404)
call(a, 'delete', '/api/entries/r2')
r = call(a, 'post', '/api/periods', {'start_date': '2026-11-02', 'end_date': '2026-11-06'})
check('period saved', r.status_code == 201 and r.json['periods'][0]['end_date'] == '2026-11-06')
check('future period rejected', call(a, 'post', '/api/periods', {'start_date': '2999-01-01'}).status_code == 422)
check('bad period range rejected', call(a, 'post', '/api/periods', {'start_date': '2026-11-10', 'end_date': '2026-11-01'}).status_code == 422)
check("periods are private to each user", b.get('/api/periods').json['periods'] == [])
pid = r.json['periods'][0]['id']
check("cannot delete another user's period", call(b, 'delete', f'/api/periods/{pid}').status_code == 404)
check('delete own period', call(a, 'delete', f'/api/periods/{pid}').status_code == 200 and a.get('/api/periods').json['periods'] == [])

tok = a.get_cookie('sqpc_sid').value
check('session persists across requests', a.get('/api/me').json['user']['email'] == 'asha@example.com')
call(a, 'post', '/api/logout')
check('after logout: API 401', a.get('/api/entries').status_code == 401)
st = A.app.test_client(); st.set_cookie('sqpc_sid', tok)
check('old session token is dead server-side', st.get('/api/entries').status_code == 401)
check('after logout: /app redirects', a.get('/app').status_code == 302)

a.csrf = a.get('/api/me').json['csrf']
check('wrong password -> 401', call(a, 'post', '/api/login', {'email': 'asha@example.com', 'password': 'Wrong1234'}).status_code == 401)
r = call(a, 'post', '/api/login', {'email': 'asha@example.com', 'password': 'Sup3rsecret'}); a.csrf = r.json['csrf']
check('login ok, session rotated', r.status_code == 200 and a.get_cookie('sqpc_sid').value != tok)
check('data still there after re-login', len(a.get('/api/entries').json['entries']) == 2)

check('logged-in user is redirected from / to /app', a.get('/').status_code == 302)

z = client()
for _ in range(10): call(client(), 'post', '/api/register', {'name': '', 'email': 'bad', 'password': 'x', 'confirm': 'y'})
check('register rate limit -> 429', call(client(), 'post', '/api/register', {}).status_code == 429)
for _ in range(8): call(z, 'post', '/api/login', {'email': 'nobody@x.io', 'password': 'x'})
check('login rate limit -> 429', call(z, 'post', '/api/login', {'email': 'nobody@x.io', 'password': 'x'}).status_code == 429)

# ======================= EVARA full-feature checks =======================
import io, datetime as dt, urllib.error
from pypdf import PdfReader
today = dt.date.today(); D = lambda n: (today - dt.timedelta(days=n)).isoformat()
check('assets: shared audio file served', A.app.test_client().get('/assets/evara-audio.js').status_code == 200 and A.app.test_client().get('/assets/app.py').status_code == 404)

# settings
check('prefs default (light theme, AI data use off)', a.get('/api/prefs').json['prefs'] == {'theme': 'light', 'notify': True, 'ai_use_data': False, 'ai_include_notes': False})
check('prefs saved', call(a, 'put', '/api/prefs', {'theme': 'dark', 'ai_use_data': True}).json['prefs']['theme'] == 'dark')
check('prefs rejects bad values', call(a, 'put', '/api/prefs', {'theme': 'neon'}).status_code == 422 and call(a, 'put', '/api/prefs', {'notify': 'yes'}).status_code == 422)
check("prefs are per-user", b.get('/api/prefs').json['prefs']['theme'] == 'light')

# duration on entries
call(a, 'post', '/api/entries/replace', {'entries': []})
call(a, 'post', '/api/entries', {**E('d1', 'Headache'), 'datetime': D(2) + 'T09:00', 'duration_min': 90, 'region': 'head'})
check('entry duration saved', GE(a)['d1']['duration_min'] == 90)
check('bad duration rejected', call(a, 'post', '/api/entries', {**E('d2'), 'duration_min': 99999}).status_code == 422)

# check-ins
check('check-in saved (skipping questions is fine)', call(a, 'put', f'/api/checkins/{D(1)}', {'mood': 4, 'sleep': None, 'energy': 2, 'notes': 'tired'}).status_code == 200)
check('check-in needs at least one answer', call(a, 'put', f'/api/checkins/{D(0)}', {}).status_code == 422)
check('check-in range validated', call(a, 'put', f'/api/checkins/{D(0)}', {'mood': 9}).status_code == 422)

check('future check-in rejected', call(a, 'put', '/api/checkins/2999-01-01', {'mood': 3}).status_code == 422)

call(a, 'put', f'/api/checkins/{D(1)}', {'mood': 5, 'sleep': 3})
L = a.get('/api/checkins').json['checkins']
check('editing a check-in updates it (still one per day)', len(L) == 1 and L[0]['mood'] == 5 and L[0]['sleep'] == 3 and L[0]['energy'] is None)
check("check-ins are private", b.get('/api/checkins').json['checkins'] == [] and call(b, 'delete', f'/api/checkins/{D(1)}').status_code == 404)

# reminders
R0 = {'title': 'Follow-up with Dr Rao', 'description': 'Bring summary', 'kind': 'appointment', 'due_at': D(-3) + 'T10:00', 'repeat': 'none'}
r = call(a, 'post', '/api/reminders', R0); rid = r.json['reminder']['id']

check('reminder created', r.status_code == 201 and r.json['reminder']['title'] == R0['title'])
check('reminder validated', call(a, 'post', '/api/reminders', {**R0, 'title': ''}).status_code == 422 and call(a, 'post', '/api/reminders', {**R0, 'kind': 'x'}).status_code == 422 and call(a, 'post', '/api/reminders', {**R0, 'due_at': 'soon'}).status_code == 422)
check('reminder edit', call(a, 'put', f'/api/reminders/{rid}', {**R0, 'title': 'Edited'}).status_code == 200 and a.get('/api/reminders').json['reminders'][0]['title'] == 'Edited')
check('snooze moves the time', call(a, 'post', f'/api/reminders/{rid}/snooze', {'until': D(-4) + 'T18:30'}).json['reminder']['due_at'] == D(-4) + 'T18:30')
check('complete closes a one-off reminder', call(a, 'post', f'/api/reminders/{rid}/complete').json['reminder']['done'] is True)
wk = call(a, 'post', '/api/reminders', {**R0, 'title': 'Weekly check', 'kind': 'wellness', 'due_at': D(10) + 'T08:00', 'repeat': 'weekly'}).json['reminder']['id']
nx = call(a, 'post', f'/api/reminders/{wk}/complete', {'now': D(0) + 'T12:00'}).json['reminder']
check('completing a repeating reminder moves it to the next future date', not nx['done'] and nx['due_at'] > D(0) + 'T12:00' and nx['due_at'][:10] <= D(-7))

check("reminders are private", b.get('/api/reminders').json['reminders'] == [] and call(b, 'post', f'/api/reminders/{rid}/complete').status_code == 404 and call(b, 'delete', f'/api/reminders/{rid}').status_code == 404 and call(b, 'put', f'/api/reminders/{rid}', R0).status_code == 404)
check('reminder delete', call(a, 'delete', f'/api/reminders/{rid}').status_code == 200)

# AI companion
import os; os.environ.pop('GEMINI_API_KEY', None)
check('no key: clear 503 for general questions', call(a, 'post', '/api/companion', {'message': 'Why am I tired?'}).status_code == 503)
r = call(a, 'post', '/api/companion', {'message': 'What is the luteal phase?'})
check('no key: medical terms still explained (built-in glossary)', r.status_code == 200 and r.json['source'] == 'glossary' and 'ovulation' in r.json['reply'].lower())
check('chat history saved + private', len(a.get('/api/companion/history').json['messages']) == 2 and b.get('/api/companion/history').json['messages'] == [])
seen = {}

# Intercept calls going to the new gemini integration module
def fake(system, messages): 
    seen['system'] = system
    seen['n'] = len(messages)
    return 'Here is a supportive answer.'
A.gemini.call_ai = fake
r = call(a, 'post', '/api/companion', {'message': 'Explain my headaches', 'use_data': True})
check('AI reply returned and stored (mocked service)', r.json['reply'] == 'Here is a supportive answer.' and r.json['source'] == 'ai' and len(a.get('/api/companion/history').json['messages']) == 4)

check('saved records shared only with consent (on)', 'Headache' in seen['system'] and 'not a doctor' in seen['system'].lower())
call(a, 'put', '/api/prefs', {'ai_use_data': False}); call(a, 'post', '/api/companion', {'message': 'again', 'use_data': True})
check('saved records NOT shared when consent is off', 'Headache' not in seen['system'])

def boom(system, messages): 
    raise A.gemini.AIError("I couldn't reach the AI service. Check your internet connection and try again.", 502)
A.gemini.call_ai = boom
n = len(a.get('/api/companion/history').json['messages'])
check('AI outage -> friendly 502, nothing stored', call(a, 'post', '/api/companion', {'message': 'hello'}).status_code == 502 and len(a.get('/api/companion/history').json['messages']) == n)

def make_err(code, msg): 
    def f(system, messages): 
        raise A.gemini.AIError(msg, code)
    return f

for code, word in ((401, 'rejected'), (404, 'model name'), (429, 'rate limit')):
    msg = {
        401: 'The AI key was rejected. Check that GEMINI_API_KEY is copied correctly.',
        404: 'The AI model name was not found. Set EVARA_AI_MODEL to a model your account can use.',
        429: 'The AI service is busy, or the rate limit was reached. Please try again shortly.'
    }[code]
    A.gemini.call_ai = make_err(code, msg)
    r = call(a, 'post', '/api/companion', {'message': 'hi'})
    check(f'AI error {code} explained in plain words', r.status_code == code and word in r.json['error'], r.json)

check('clear conversation', call(a, 'delete', '/api/companion/history').status_code == 200 and a.get('/api/companion/history').json['messages'] == [])

# doctor visit summary: personalised and only the chosen sections
call(a, 'post', '/api/entries/replace', {'entries': [{**E('p1', 'Insomnia'), 'datetime': D(3) + 'T23:00', 'tags': ['High stress']}, {**E('p2', 'Insomnia'), 'datetime': D(2) + 'T23:30', 'tags': ['High stress']}]})
P = lambda **s: {'from': D(30), 'to': D(0), 'sections': s}
rep = call(a, 'post', '/api/report/preview', P(questions=True, terminology=True)).json['report']
qs = ' '.join(rep['questions']).lower()
check('questions follow the real symptoms (insomnia -> sleep questions, no migraine)', 'sleep' in qs and 'migraine' not in qs, qs[:120])
call(a, 'post', '/api/entries/replace', {'entries': [{**E('p3', 'Headache'), 'datetime': D(3) + 'T09:00', 'tags': ['Luteal phase']}] * 1 + [{**E('p%d' % i, 'Headache'), 'datetime': D(i) + 'T09:00', 'tags': ['Luteal phase']} for i in (4, 5, 6)]})
rep = call(a, 'post', '/api/report/preview', P(questions=True, terminology=True)).json['report']
check('different symptoms -> different questions (headache -> migraine + cycle link)', 'migraine' in ' '.join(rep['questions']).lower() and 'cycle' in ' '.join(rep['questions']).lower())
check('preview contains only chosen sections', set(rep) >= {'questions', 'terminology'} and 'symptoms' not in rep and 'timeline' not in rep and 'profile' not in rep)
check('no sections / bad range rejected', call(a, 'post', '/api/report/preview', P()).status_code == 422 and call(a, 'post', '/api/report/preview', {'from': D(0), 'to': D(5), 'sections': {'profile': True}}).status_code == 422)

r = call(a, 'post', '/api/report/pdf', P(profile=True, symptoms=True, appointment_notes=True) | {'appointment_notes': 'Visit on Friday'})
txt = '\n'.join(pg.extract_text() for pg in PdfReader(io.BytesIO(r.data)).pages)
check('PDF generated and downloadable', r.status_code == 200 and r.data[:5] == b'%PDF-' and 'attachment' in r.headers['Content-Disposition'])
check('PDF contains selected sections only', 'Symptom history' in txt and 'Profile' in txt and 'Visit on Friday' in txt and 'Questions to ask' not in txt and 'Symptom timeline' not in txt and 'not a diagnosis' in txt.lower())
tb = b.get('/api/entries').json['entries']; rb = call(b, 'post', '/api/report/preview', P(symptoms=True)).json['report']
check("a user's report never includes another user's records", rb['symptoms'] == [] and 'Headache' not in str(rb))

print(f'\n{ok} checks passed')
