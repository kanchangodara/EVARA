"""Symptom-to-Question Prep Companion - Flask backend.
PostgreSQL in production (DATABASE_URL). SQLite (sqlite:///file.db) is supported for local tests only.
Sessions are SERVER-SIDE: the cookie holds a random opaque token; only its SHA-256 is stored in the DB.
"""
import os, re, json, time, hmac, hashlib, secrets, sqlite3, calendar, urllib.request, urllib.error, datetime as dt
from dotenv import load_dotenv
load_dotenv()

from collections import defaultdict, deque
from functools import wraps
from flask import Flask, request, jsonify, g, redirect, send_from_directory, Response, abort
import evara_report as RP
from werkzeug.security import generate_password_hash, check_password_hash
try:                                   # Argon2id when argon2-cffi is installed (see requirements.txt)
    from argon2 import PasswordHasher
    _ph = PasswordHasher()
    hash_pw = _ph.hash
    def check_pw(h, p):
        if h.startswith('$argon2'):
            try: return _ph.verify(h, p)
            except Exception: return False
        return check_password_hash(h, p)      # older scrypt hashes keep working and are upgraded on next login
except ImportError:                    # fallback so the app still runs: scrypt (also a strong, salted KDF)
    _ph, hash_pw, check_pw = None, generate_password_hash, check_password_hash

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_PG = 'postgresql://postgres:postgres@localhost:5432/sqpc'

def pick_database():
    """DATABASE_URL wins. If it is not set, use local PostgreSQL when it is reachable (keeps existing data);
    otherwise fall back to a local SQLite file so beginners can run the app without installing PostgreSQL."""
    url = os.environ.get('DATABASE_URL')
    if url:
        return url, 'DATABASE_URL'
    try:
        import psycopg2
        psycopg2.connect(DEFAULT_PG, connect_timeout=2).close()
        return DEFAULT_PG, 'local PostgreSQL (default settings)'
    except Exception:
        return 'sqlite:///' + os.path.join(BASE, 'evara.db'), 'local SQLite file evara.db (PostgreSQL not found)'

DB_URL, DB_SOURCE = pick_database()
if DB_URL.startswith('postgres://'):
    DB_URL = 'postgresql://' + DB_URL[len('postgres://'):]
PG = DB_URL.startswith('postgresql')
SECURE = os.environ.get('COOKIE_SECURE', '0') == '1'   # set to 1 when served over HTTPS
COOKIE, TTL = 'sqpc_sid', 7 * 86400

app = Flask(__name__, static_folder=None)               # no public static dir: only 2 HTML files are ever served
app.config['MAX_CONTENT_LENGTH'] = 4 * 1024 * 1024

# ---------------------------------------------------------------- database
def db():
    if 'db' not in g:
        if PG:
            import psycopg2
            g.db = psycopg2.connect(DB_URL)
        else:
            g.db = sqlite3.connect(DB_URL.split('sqlite:///', 1)[-1])
            g.db.row_factory = sqlite3.Row
            g.db.execute('PRAGMA foreign_keys=ON')
    return g.db

def sql(q, a=(), f=None):
    c = db()
    if PG:
        import psycopg2.extras
        cur = c.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    else:
        cur = c.cursor()
        q = q.replace('%s', '?')
    cur.execute(q, a)
    if f == 'one':
        r = cur.fetchone()
        return dict(r) if r else None
    if f == 'all':
        return [dict(r) for r in cur.fetchall()]
    return cur.rowcount

@app.teardown_appcontext
def _close(exc):
    c = g.pop('db', None)
    if c is not None:
        try:
            c.rollback() if exc else c.commit()
        finally:
            c.close()

def init_db():
    pk = 'SERIAL PRIMARY KEY' if PG else 'INTEGER PRIMARY KEY AUTOINCREMENT'
    sql(f"""CREATE TABLE IF NOT EXISTS users(id {pk}, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE,
        pw_hash TEXT NOT NULL, created BIGINT NOT NULL, onboarded INTEGER NOT NULL DEFAULT 0, age INTEGER,
        dob TEXT, lmp TEXT, cycle_len INTEGER, period_len INTEGER, regularity TEXT, tracking TEXT,
        menstrual_skipped INTEGER NOT NULL DEFAULT 0, custom TEXT NOT NULL DEFAULT '[]')""")
    sql("""CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY,
        user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, csrf TEXT NOT NULL, expires BIGINT NOT NULL)""")
    sql(f"""CREATE TABLE IF NOT EXISTS journal_entries(id {pk}, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        client_id TEXT NOT NULL, symptom TEXT NOT NULL, severity INTEGER NOT NULL, logged_at TEXT NOT NULL,
        tags TEXT NOT NULL DEFAULT '[]', notes TEXT NOT NULL DEFAULT '', created BIGINT NOT NULL,
        UNIQUE(user_id, client_id))""")
    sql('CREATE INDEX IF NOT EXISTS journal_user ON journal_entries(user_id)')
    cols = [r['column_name'] for r in sql("SELECT column_name FROM information_schema.columns WHERE table_name='journal_entries'", (), 'all')] if PG \
        else [r['name'] for r in sql('PRAGMA table_info(journal_entries)', (), 'all')]
    if 'region' not in cols: sql('ALTER TABLE journal_entries ADD COLUMN region TEXT')     # existing data is kept
    sql(f"CREATE TABLE IF NOT EXISTS periods(id {pk}, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, "
        "start_date TEXT NOT NULL, end_date TEXT, UNIQUE(user_id, start_date))")
    sql(f"CREATE TABLE IF NOT EXISTS checkins(id {pk}, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, mood INTEGER, sleep INTEGER, "
        "energy INTEGER, discomfort INTEGER, notes TEXT NOT NULL DEFAULT '', created BIGINT NOT NULL, UNIQUE(user_id, day))")
    sql(f"CREATE TABLE IF NOT EXISTS reminders(id {pk}, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', "
        "kind TEXT NOT NULL, due_at TEXT NOT NULL, repeat_rule TEXT NOT NULL DEFAULT 'none', done INTEGER NOT NULL DEFAULT 0, last_done BIGINT, created BIGINT NOT NULL)")
    sql(f"CREATE TABLE IF NOT EXISTS chat_messages(id {pk}, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, role TEXT NOT NULL, content TEXT NOT NULL, created BIGINT NOT NULL)")
    for t, c, decl in (('users', 'prefs', "TEXT NOT NULL DEFAULT '{}'"), ('journal_entries', 'duration_min', 'INTEGER')):   # added safely; existing data is kept
        have = [r['column_name'] for r in sql("SELECT column_name FROM information_schema.columns WHERE table_name=%s", (t,), 'all')] if PG else [r['name'] for r in sql(f'PRAGMA table_info({t})', (), 'all')]
        if c not in have: sql(f'ALTER TABLE {t} ADD COLUMN {c} {decl}')

# ---------------------------------------------------------------- sessions + CSRF
def hsh(t): return hashlib.sha256(t.encode()).hexdigest()

def load_session():
    if 'sess' not in g:
        t, s = request.cookies.get(COOKIE), None
        if t:
            s = sql('SELECT * FROM sessions WHERE sid=%s AND expires>%s', (hsh(t), int(time.time())), 'one')
        g.sess = s
    return g.sess

def start_session(uid=None):
    old = request.cookies.get(COOKIE)           # rotate on every login/register (prevents session fixation)
    if old:
        sql('DELETE FROM sessions WHERE sid=%s', (hsh(old),))
    t, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
    sql('INSERT INTO sessions(sid,user_id,csrf,expires) VALUES(%s,%s,%s,%s)', (hsh(t), uid, csrf, int(time.time()) + TTL))
    g.new_cookie, g.sess = t, {'sid': hsh(t), 'user_id': uid, 'csrf': csrf}
    g.pop('u', None)
    return g.sess

def user():
    s = load_session()
    if not s or not s['user_id']:
        return None
    if 'u' not in g:
        g.u = sql('SELECT * FROM users WHERE id=%s', (s['user_id'],), 'one')
    return g.u

def jerr(msg, code, fields=None):
    return jsonify(error=msg, fields=fields or {}), code

def body():
    d = request.get_json(silent=True)
    return d if isinstance(d, dict) else {}

@app.before_request
def _csrf():
    if request.method in ('POST', 'PUT', 'DELETE', 'PATCH') and request.path.startswith('/api/'):
        o = request.headers.get('Origin')
        if o and o.split('://', 1)[-1] != request.host:
            return jerr('Blocked cross-site request.', 403)
        s = load_session()
        if not s or not hmac.compare_digest(request.headers.get('X-CSRF-Token', ''), s['csrf']):
            return jerr('Security check failed. Refresh the page and try again.', 403)

@app.after_request
def _headers(r):
    if g.get('new_cookie'):
        r.set_cookie(COOKIE, g.new_cookie, max_age=TTL, httponly=True, secure=SECURE, samesite='Lax', path='/')
    if g.get('clear_cookie'):
        r.delete_cookie(COOKIE, path='/')
    r.headers['X-Content-Type-Options'] = 'nosniff'
    r.headers['X-Frame-Options'] = 'DENY'
    r.headers['Referrer-Policy'] = 'same-origin'
    r.headers['Cache-Control'] = 'no-store'
    r.headers['Content-Security-Policy'] = ("default-src 'self'; script-src 'self' 'unsafe-inline' https://cdnjs.cloudflare.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
    return r

def authed(f):
    @wraps(f)
    def w(*a, **k):
        u = user()
        return f(u, *a, **k) if u else jerr('Please log in.', 401)
    return w

def pub(u):
    return {k: u[k] for k in ('id', 'name', 'email', 'age', 'dob', 'lmp', 'cycle_len', 'period_len', 'regularity', 'tracking')} | {
        'onboarded': bool(u['onboarded']), 'menstrual_skipped': bool(u['menstrual_skipped'])}

# ---------------------------------------------------------------- pages (protected)
@app.get('/')
def home():
    u = user()
    if u and u['onboarded']:
        return redirect('/app')
    return send_from_directory(BASE, 'welcome.html')

@app.get('/app')
def dashboard():
    u = user()
    if not u or not u['onboarded']:
        return redirect('/')
    return send_from_directory(BASE, 'dashboard.html')

# ---------------------------------------------------------------- auth
EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
HITS, DUMMY = defaultdict(deque), hash_pw('placeholder-for-timing')

@app.get('/api/me')
def me():
    s = load_session() or start_session()
    u = user()
    return jsonify(user=pub(u) if u else None, csrf=s['csrf'], prefs=get_prefs(u) if u else None)

@app.post('/api/register')
def register():
    now, rq = time.time(), HITS['reg|' + (request.remote_addr or '')]
    while rq and now - rq[0] > 600: rq.popleft()
    if len(rq) >= 10: return jerr('Too many sign-up attempts. Wait a few minutes and try again.', 429)
    rq.append(now)
    d = body()
    name = ' '.join(str(d.get('name', '')).split())[:80]
    email, pw, cf = str(d.get('email', '')).strip().lower(), str(d.get('password', '')), str(d.get('confirm', ''))
    errs = {}
    if not name: errs['name'] = 'Enter your name.'
    if not EMAIL.match(email) or len(email) > 254: errs['email'] = 'Enter a valid email address.'
    if not (8 <= len(pw) <= 128 and re.search(r'[A-Za-z]', pw) and re.search(r'\d', pw)):
        errs['password'] = 'Use 8+ characters with at least one letter and one number.'
    if pw != cf: errs['confirm'] = 'Passwords do not match.'
    if errs: return jerr('Please fix the highlighted fields.', 422, errs)
    if sql('SELECT 1 AS x FROM users WHERE email=%s', (email,), 'one'):
        return jerr('Please fix the highlighted fields.', 409, {'email': 'An account with this email already exists. Try logging in.'})
    try:
        row = sql('INSERT INTO users(name,email,pw_hash,created) VALUES(%s,%s,%s,%s) RETURNING id',
                  (name, email, hash_pw(pw), int(time.time())), 'one')
    except Exception:
        db().rollback()
        return jerr('Please fix the highlighted fields.', 409, {'email': 'An account with this email already exists. Try logging in.'})
    s = start_session(row['id'])
    return jsonify(user=pub(user()), csrf=s['csrf']), 201

@app.post('/api/login')
def login():
    d = body()
    email, pw = str(d.get('email', '')).strip().lower(), str(d.get('password', ''))
    key = (request.remote_addr or '') + '|' + email
    now, q = time.time(), HITS[key]
    while q and now - q[0] > 300: q.popleft()
    if len(q) >= 8: return jerr('Too many attempts. Wait a few minutes and try again.', 429)
    u = sql('SELECT * FROM users WHERE email=%s', (email,), 'one')
    ok = check_pw(u['pw_hash'] if u else DUMMY, pw) and u   # always hash-check: no timing hint
    if not ok:
        q.append(now)
        return jerr('Incorrect email or password.', 401)
    HITS.pop(key, None)
    if _ph and not u['pw_hash'].startswith('$argon2'):
        sql('UPDATE users SET pw_hash=%s WHERE id=%s', (hash_pw(pw), u['id']))
    sql('DELETE FROM sessions WHERE expires<%s', (int(now),))
    s = start_session(u['id'])
    return jsonify(user=pub(user()), csrf=s['csrf'])

@app.post('/api/logout')
def logout():
    t = request.cookies.get(COOKIE)
    if t: sql('DELETE FROM sessions WHERE sid=%s', (hsh(t),))
    g.clear_cookie = True
    return jsonify(ok=True)

# ---------------------------------------------------------------- onboarding
@app.route('/api/onboarding', methods=['POST'])
@app.route('/api/profile', methods=['PUT'])      # same validation: lets users edit these details later
@authed
def onboarding(u):
    d, errs, today = body(), {}, dt.date.today()
    name = ' '.join(str(d.get('name') or u['name']).split())[:80]
    if not name: errs['name'] = 'Enter your name.'
    def idate(k):
        v = d.get(k)
        if v in (None, ''): return None
        try: return dt.date.fromisoformat(str(v))
        except ValueError: errs[k] = 'Enter a valid date.'
    def inum(k, lo, hi, msg, req=False):
        v = d.get(k)
        if v in (None, ''):
            if req: errs[k] = msg
            return None
        try: n = int(v)
        except (TypeError, ValueError): errs[k] = msg; return None
        if not lo <= n <= hi: errs[k] = msg; return None
        return n
    age = inum('age', 10, 120, 'Enter an age between 10 and 120.', True)
    dob = idate('dob')
    if dob and (dob > today or dob.year < 1900): errs['dob'] = 'Enter a valid date of birth.'
    if dob and age is not None and 'dob' not in errs:
        calc = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if abs(calc - age) > 1: errs['dob'] = "That date of birth doesn't match the age you entered."
    
    skip = bool(d.get('skip_menstrual'))
    lmp = cl = pl = reg = None
    if not skip:
        lmp = idate('lmp')
        if lmp and (lmp > today or (today - lmp).days > 365): errs['lmp'] = 'Choose a date within the last year.'
        cl = inum('cycle_len', 15, 90, 'Enter a cycle length between 15 and 90 days.')
        pl = inum('period_len', 1, 14, 'Enter a period length between 1 and 14 days.')
        reg = d.get('regularity') or None
        if reg not in (None, 'regular', 'somewhat', 'irregular', 'unsure'): errs['regularity'] = 'Choose one of the options.'
    tracking = d.get('tracking')
    if tracking not in ('full', 'symptoms_only', 'later'): errs['tracking'] = 'Choose how you would like to track.'
    if errs: return jerr('Please fix the highlighted fields.', 422, errs)
    sql('UPDATE users SET onboarded=1,name=%s,age=%s,dob=%s,lmp=%s,cycle_len=%s,period_len=%s,regularity=%s,tracking=%s,menstrual_skipped=%s WHERE id=%s',
        (name, age, dob.isoformat() if dob else None, lmp.isoformat() if lmp else None, cl, pl, reg, tracking, int(skip), u['id']))
    g.pop('u', None)
    return jsonify(user=pub(user()))

# ---------------------------------------------------------------- symptom entries (always scoped to the logged-in user)
# Entry shape used by your dashboard: {id, symptom, severity 1-5, datetime 'YYYY-MM-DDTHH:MM', tags[], notes}
DT = re.compile(r'^\d{4}-\d{2}-\d{2}T([01]\d|2[0-3]):[0-5]\d$')
MAX_ENTRIES = 5000
REGIONS = ('head', 'neck', 'chest', 'abdomen', 'pelvic', 'back', 'arms', 'legs')   # body regions on the 3D map

def clean_entry(e):
    """Validate one entry. Also converts the older shape {date,time,cycle,context} so old browser data can be imported."""
    try:
        if not isinstance(e, dict): return None
        sym, sev, when, tags = str(e.get('symptom', '')).strip()[:60], int(e.get('severity')), e.get('datetime'), e.get('tags')
        if not when and e.get('date'):
            ctx = e.get('context') if isinstance(e.get('context'), list) else []
            when = str(e['date']) + 'T' + str(e.get('time') or '00:00')
            tags = ([e['cycle']] if e.get('cycle') not in (None, '', 'Not sure') else []) + ctx
        when = str(when)[:16]
        dt.datetime.strptime(when, '%Y-%m-%dT%H:%M')
        if not sym or not 1 <= sev <= 5 or not DT.match(when): return None
        tags = [str(x)[:40] for x in (tags if isinstance(tags, list) else [])[:20]]
        dm = e.get('duration_min'); dm = None if dm in (None, '') else int(dm)
        if dm is not None and not 0 <= dm <= 1440: return None
        return {'client_id': (str(e.get('id') or '').strip() or secrets.token_hex(8))[:64], 'symptom': sym, 'severity': sev,
                'logged_at': when, 'tags': json.dumps(tags), 'notes': str(e.get('notes') or '')[:2000],
                'region': e.get('region') if e.get('region') in REGIONS else None, 'duration_min': dm}
    except (ValueError, TypeError):
        return None

def insert_entry(uid, c):
    return sql('INSERT INTO journal_entries(user_id,client_id,symptom,severity,logged_at,tags,notes,region,duration_min,created) '
               'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (user_id,client_id) DO NOTHING',
               (uid, c['client_id'], c['symptom'], c['severity'], c['logged_at'], c['tags'], c['notes'], c['region'], c['duration_min'], int(time.time())))

def out(r):
    return {'id': r['client_id'], 'symptom': r['symptom'], 'severity': r['severity'], 'datetime': r['logged_at'],
            'tags': json.loads(r['tags']), 'notes': r['notes'], 'region': r['region'], 'duration_min': r['duration_min']}

def snapshot(u):
    return [out(r) for r in sql('SELECT * FROM journal_entries WHERE user_id=%s ORDER BY id', (u['id'],), 'all')]

@app.get('/api/entries')
@authed
def entries_get(u):
    return jsonify(entries=snapshot(u))

@app.post('/api/entries')
@authed
def entries_add(u):
    c = clean_entry(body())
    if not c: return jerr('That entry is not valid.', 422)
    if sql('SELECT COUNT(*) AS n FROM journal_entries WHERE user_id=%s', (u['id'],), 'one')['n'] >= MAX_ENTRIES:
        return jerr('Entry limit reached.', 422)
    insert_entry(u['id'], c)
    return jsonify(ok=True), 201

@app.put('/api/entries/<cid>')        # edit one of YOUR entries (another user's id simply returns 404)
@authed
def entries_edit(u, cid):
    c = clean_entry({**body(), 'id': cid})
    if not c: return jerr('That entry is not valid.', 422)
    n = sql('UPDATE journal_entries SET symptom=%s,severity=%s,logged_at=%s,tags=%s,notes=%s,region=%s,duration_min=%s WHERE user_id=%s AND client_id=%s',
            (c['symptom'], c['severity'], c['logged_at'], c['tags'], c['notes'], c['region'], c['duration_min'], u['id'], cid))
    return jsonify(ok=True) if n else jerr('Entry not found.', 404)

@app.delete('/api/entries/<cid>')
@authed
def entries_delete(u, cid):
    n = sql('DELETE FROM journal_entries WHERE user_id=%s AND client_id=%s', (u['id'], cid))
    return jsonify(ok=True) if n else jerr('Entry not found.', 404)

@app.post('/api/entries/import')      # additive + de-duplicated: never deletes or overwrites existing account data
@authed
def entries_import(u):
    d = body()
    if not isinstance(d.get('entries'), list): return jerr('Nothing to import.', 422)
    added = skipped = dup = 0
    for raw in d['entries'][:MAX_ENTRIES]:
        c = clean_entry(raw)
        if not c: skipped += 1
        elif insert_entry(u['id'], c) == 1: added += 1
        else: dup += 1
    return jsonify(entries=snapshot(u), added=added, skipped=skipped, duplicates=dup)

@app.post('/api/entries/replace')     # used by "Load sample" (the dashboard asks for confirmation first)
@authed
def entries_replace(u):
    lst = body().get('entries')
    if not isinstance(lst, list): return jerr('Nothing to save.', 422)
    cleaned = [clean_entry(x) for x in lst[:MAX_ENTRIES]]
    if any(c is None for c in cleaned): return jerr('One or more entries are not valid.', 422)

    sql('DELETE FROM journal_entries WHERE user_id=%s', (u['id'],))
    for c in cleaned: insert_entry(u['id'], c)
    return jsonify(ok=True)

@app.delete('/api/entries')           # "Reset": this account's entries only; browser copies are never touched
@authed
def entries_clear(u):
    sql('DELETE FROM journal_entries WHERE user_id=%s', (u['id'],))
    return jsonify(ok=True)

# ---------------------------------------------------------------- period dates (cycle tracker)
def plist(u):
    return sql('SELECT id,start_date,end_date FROM periods WHERE user_id=%s ORDER BY start_date', (u['id'],), 'all')

@app.get('/api/periods')
@authed
def periods_get(u):
    return jsonify(periods=plist(u))

@app.post('/api/periods')
@authed
def periods_add(u):
    d, today = body(), dt.date.today()
    try:
        s = dt.date.fromisoformat(str(d.get('start_date')))
        e = dt.date.fromisoformat(str(d['end_date'])) if d.get('end_date') else None
    except ValueError:
        return jerr('Enter valid dates.', 422)
    if s > today or s.year < 2000: return jerr('The start date must be today or earlier.', 422)
    if e and (e < s or (e - s).days > 20 or e > today): return jerr('The end date must be on or after the start, within 20 days, and not in the future.', 422)
    if len(plist(u)) >= 200: return jerr('Period limit reached.', 422)
    sql('INSERT INTO periods(user_id,start_date,end_date) VALUES(%s,%s,%s) ON CONFLICT (user_id,start_date) DO UPDATE SET end_date=excluded.end_date',
        (u['id'], s.isoformat(), e.isoformat() if e else None))
    return jsonify(periods=plist(u)), 201

@app.delete('/api/periods/<int:pid>')
@authed
def periods_del(u, pid):
    return jsonify(ok=True) if sql('DELETE FROM periods WHERE id=%s AND user_id=%s', (pid, u['id'])) else jerr('Not found.', 404)


# ---------------------------------------------------------------- shared audio file (served to the welcome page and the dashboard)
@app.get('/assets/<name>')
def assets(name):
    if name != 'evara-audio.js': abort(404)
    return send_from_directory(BASE, name, mimetype='text/javascript')

# ---------------------------------------------------------------- settings / preferences
PREF_DEFAULTS = {'theme': 'light', 'notify': True, 'ai_use_data': False, 'ai_include_notes': False}
def get_prefs(u):
    try: p = json.loads(u.get('prefs') or '{}')
    except ValueError: p = {}
    return {**PREF_DEFAULTS, **{k: p[k] for k in PREF_DEFAULTS if k in p}}

@app.get('/api/prefs')
@authed
def prefs_get(u): return jsonify(prefs=get_prefs(u))

@app.put('/api/prefs')
@authed
def prefs_put(u):
    d, p = body(), get_prefs(u)
    for k, v in d.items():
        if k == 'theme' and v in ('light', 'dark'): p[k] = v
        elif k in ('notify', 'ai_use_data', 'ai_include_notes') and isinstance(v, bool): p[k] = v
        elif k in PREF_DEFAULTS: return jerr('That setting is not valid.', 422)
    sql('UPDATE users SET prefs=%s WHERE id=%s', (json.dumps(p), u['id']))
    return jsonify(prefs=p)

# ---------------------------------------------------------------- daily wellness check-ins
def iso_day(s):
    try: return dt.date.fromisoformat(str(s)).isoformat()
    except ValueError: return None

@app.get('/api/checkins')
@authed
def checkins_get(u):
    fr = iso_day(request.args.get('from')) or '2000-01-01'; to = iso_day(request.args.get('to')) or '2999-12-31'
    return jsonify(checkins=sql('SELECT day,mood,sleep,energy,discomfort,notes FROM checkins WHERE user_id=%s AND day>=%s AND day<=%s ORDER BY day', (u['id'], fr, to), 'all'))

@app.put('/api/checkins/<day>')           # one check-in per day: saving again edits it
@authed
def checkin_put(u, day):
    day, d, errs, vals = iso_day(day), body(), {}, {}
    if not day or day > (dt.date.today() + dt.timedelta(days=1)).isoformat(): return jerr('Choose a valid date that is not in the future.', 422)
    for k in ('mood', 'sleep', 'energy', 'discomfort'):           # every question can be skipped
        v = d.get(k)
        if v in (None, ''): vals[k] = None; continue
        try: n = int(v)
        except (TypeError, ValueError): errs[k] = 'Choose a number from 1 to 5.'; continue
        if 1 <= n <= 5: vals[k] = n
        else: errs[k] = 'Choose a number from 1 to 5.'
    notes = str(d.get('notes') or '').strip()[:500]
    if not errs and not any(vals.values()) and not notes: errs['_'] = 'Answer at least one question or add a note.'
    if errs: return jerr(errs.get('_') or 'Please fix the highlighted answers.', 422, errs)
    sql('INSERT INTO checkins(user_id,day,mood,sleep,energy,discomfort,notes,created) VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (user_id,day) DO UPDATE SET '
        'mood=excluded.mood,sleep=excluded.sleep,energy=excluded.energy,discomfort=excluded.discomfort,notes=excluded.notes',
        (u['id'], day, vals['mood'], vals['sleep'], vals['energy'], vals['discomfort'], notes, int(time.time())))
    return jsonify(ok=True)

@app.delete('/api/checkins/<day>')
@authed
def checkin_del(u, day):
    return jsonify(ok=True) if sql('DELETE FROM checkins WHERE user_id=%s AND day=%s', (u['id'], str(day))) else jerr('Check-in not found.', 404)

# ---------------------------------------------------------------- health reminders
KINDS, REPEATS = ('appointment', 'followup', 'wellness', 'period', 'medication', 'custom'), ('none', 'daily', 'weekly', 'monthly')
def rem_out(r): return {'id': r['id'], 'title': r['title'], 'description': r['description'], 'kind': r['kind'], 'due_at': r['due_at'], 'repeat': r['repeat_rule'], 'done': bool(r['done'])}

def valid_dt(s):
    try: dt.datetime.strptime(str(s), '%Y-%m-%dT%H:%M'); return bool(DT.match(str(s)))
    except ValueError: return False
def advance(due, rule):
    x = dt.datetime.strptime(due, '%Y-%m-%dT%H:%M')
    if rule == 'daily': x += dt.timedelta(days=1)
    elif rule == 'weekly': x += dt.timedelta(days=7)
    else:
        m = x.month; y = x.year + m // 12; m = m % 12 + 1; x = x.replace(year=y, month=m, day=min(x.day, calendar.monthrange(y, m)[1]))
    return x.strftime('%Y-%m-%dT%H:%M')

def clean_rem(d):
    title, errs = ' '.join(str(d.get('title') or '').split())[:120], {}
    if not title: errs['title'] = 'Give the reminder a title.'
    if not valid_dt(d.get('due_at')): errs['due_at'] = 'Choose a date and time.'
    if d.get('kind') not in KINDS: errs['kind'] = 'Choose a reminder type.'
    if (d.get('repeat') or 'none') not in REPEATS: errs['repeat'] = 'Choose how often it repeats.'
    return errs, (title, str(d.get('description') or '').strip()[:500], d.get('kind'), d.get('due_at'), d.get('repeat') or 'none')

@app.get('/api/reminders')
@authed
def rem_list(u): return jsonify(reminders=[rem_out(r) for r in sql('SELECT * FROM reminders WHERE user_id=%s ORDER BY due_at', (u['id'],), 'all')])

@app.post('/api/reminders')
@authed
def rem_add(u):
    errs, v = clean_rem(body())
    if errs: return jerr('Please fix the highlighted fields.', 422, errs)
    if sql('SELECT COUNT(*) AS n FROM reminders WHERE user_id=%s', (u['id'],), 'one')['n'] >= 500: return jerr('Reminder limit reached.', 422)
    r = sql('INSERT INTO reminders(user_id,title,description,kind,due_at,repeat_rule,created) VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id', (u['id'], *v, int(time.time())), 'one')
    return jsonify(reminder=rem_out(sql('SELECT * FROM reminders WHERE id=%s', (r['id'],), 'one'))), 201

@app.put('/api/reminders/<int:rid>')
@authed
def rem_edit(u, rid):
    errs, v = clean_rem(body())
    if errs: return jerr('Please fix the highlighted fields.', 422, errs)
    n = sql('UPDATE reminders SET title=%s,description=%s,kind=%s,due_at=%s,repeat_rule=%s,done=0 WHERE id=%s AND user_id=%s', (*v, rid, u['id']))
    return jsonify(ok=True) if n else jerr('Reminder not found.', 404)

@app.delete('/api/reminders/<int:rid>')
@authed
def rem_del(u, rid): return jsonify(ok=True) if sql('DELETE FROM reminders WHERE id=%s AND user_id=%s', (rid, u['id'])) else jerr('Reminder not found.', 404)

@app.post('/api/reminders/<int:rid>/complete')     # repeating reminders move to their next date instead of closing
@authed
def rem_complete(u, rid):
    r = sql('SELECT * FROM reminders WHERE id=%s AND user_id=%s', (rid, u['id']), 'one')
    if not r: return jerr('Reminder not found.', 404)
    now = body().get('now') if valid_dt(body().get('now')) else dt.datetime.now().strftime('%Y-%m-%dT%H:%M')
    if r['repeat_rule'] == 'none': sql('UPDATE reminders SET done=1,last_done=%s WHERE id=%s', (int(time.time()), rid))
    else:
        nx = advance(r['due_at'], r['repeat_rule'])
        for _ in range(1000):
            if nx > now: break
            nx = advance(nx, r['repeat_rule'])
        sql('UPDATE reminders SET due_at=%s,last_done=%s WHERE id=%s', (nx, int(time.time()), rid))
    return jsonify(reminder=rem_out(sql('SELECT * FROM reminders WHERE id=%s', (rid,), 'one')))

@app.post('/api/reminders/<int:rid>/snooze')
@authed
def rem_snooze(u, rid):
    until = body().get('until')
    if not valid_dt(until): return jerr('Choose a valid snooze time.', 422)
    n = sql('UPDATE reminders SET due_at=%s,done=0 WHERE id=%s AND user_id=%s', (until, rid, u['id']))
    return jsonify(reminder=rem_out(sql('SELECT * FROM reminders WHERE id=%s', (rid,), 'one'))) if n else jerr('Reminder not found.', 404)

# ---------------------------------------------------------------- EVARA AI companion (the API key stays on the server)
import gemini

SYSTEM = ("You are EVARA, a warm, supportive, non-judgmental women's wellness companion. You help people understand symptoms in general terms, medical terminology, "
    "general women's wellness, and what to ask a doctor. You are NOT a doctor: never diagnose, never say the user does or does not have a condition, never recommend medicines or doses. "
    "Encourage talking to a healthcare professional. For possible emergencies (severe sudden pain, soaking a pad every hour, fainting, chest pain, trouble breathing, pregnancy emergencies, "
    "thoughts of self-harm) tell them to contact emergency services or a crisis line right away. Use plain language and keep replies under about 200 words.")

def data_context(u, prefs):
    since = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    E = [e for e in snapshot(u) if e['datetime'][:10] >= since]
    if not E: return 'The user has not logged any symptoms in the last 30 days.'
    st = RP.symptom_stats(E)
    txt = 'The user allowed EVARA to use these saved records (last 30 days): ' + '; '.join(f"{s['name']} x{s['count']} (avg severity {s['avg']}/5, highest {s['max']}/5)" for s in st[:8]) + '.'
    if prefs.get('ai_include_notes'):
        notes = [f"{e['symptom']}: {e['notes'][:120]}" for e in E if e['notes']][-5:]
        if notes: txt += ' Recent notes the user wrote: ' + ' | '.join(notes)
    return txt

@app.get('/api/companion/history')
@authed
def chat_history(u):
    rows = sql('SELECT role,content,created FROM chat_messages WHERE user_id=%s ORDER BY id DESC LIMIT 100', (u['id'],), 'all')
    return jsonify(messages=list(reversed(rows)))

@app.delete('/api/companion/history')
@authed
def chat_clear(u):
    sql('DELETE FROM chat_messages WHERE user_id=%s', (u['id'],)); return jsonify(ok=True)

@app.post('/api/companion')
@authed
def companion(u):
    msg = str(body().get('message') or '').strip()[:1000]
    if not msg: return jerr('Type a message first.', 422)
    now, q = time.time(), HITS['chat|%s' % u['id']]
    while q and now - q[0] > 3600: q.popleft()
    if len(q) >= 40: return jerr('You have reached the hourly chat limit. Please try again later.', 429)

    prefs = get_prefs(u); system = SYSTEM
    if body().get('use_data') and prefs['ai_use_data']: system += ' ' + data_context(u, prefs)
    hist = [{'role': r['role'], 'content': r['content']} for r in reversed(sql('SELECT role,content FROM chat_messages WHERE user_id=%s ORDER BY id DESC LIMIT 12', (u['id'],), 'all'))]
    source = 'ai'
    
    try: 
        reply = gemini.call_ai(system, hist + [{'role': 'user', 'content': msg}])
    except gemini.AINotConfigured:
        term = next((t for t in RP.GLOSSARY if t.lower() in msg.lower()), None) or ('PMDD' if 'pmdd' in msg.lower() else None)
        if not term: return jerr('The AI companion is not set up yet. The person running EVARA needs to add GEMINI_API_KEY (see the setup notes). Until then I can still explain medical terms, such as "What is the luteal phase?".', 503)
        reply, source = f'{term}: {RP.GLOSSARY[term]}\n\n(This is a built-in explanation. Full AI conversations need an API key to be added.)', 'glossary'
    except gemini.AIError as e:
        return jerr(e.msg, e.code)
    
    if not reply: return jerr('I could not come up with a reply. Please try again.', 502)
    q.append(now)
    sql('INSERT INTO chat_messages(user_id,role,content,created) VALUES(%s,%s,%s,%s)', (u['id'], 'user', msg, int(now)))
    sql('INSERT INTO chat_messages(user_id,role,content,created) VALUES(%s,%s,%s,%s)', (u['id'], 'assistant', reply, int(now)))
    sql('DELETE FROM chat_messages WHERE user_id=%s AND id NOT IN (SELECT id FROM chat_messages WHERE user_id=%s ORDER BY id DESC LIMIT 500)', (u['id'], u['id']))
    return jsonify(reply=reply, source=source)

# ---------------------------------------------------------------- doctor visit summary (preview + PDF)
SECTIONS = ('profile', 'symptoms', 'timeline', 'severity', 'wellness', 'cycle', 'questions', 'terminology', 'notes', 'appointment_notes')
def report_for(u):
    d, today = body(), dt.date.today()
    to = iso_day(d.get('to')) or today.isoformat(); fr = iso_day(d.get('from')) or (today - dt.timedelta(days=30)).isoformat()
    if fr > to or (dt.date.fromisoformat(to) - dt.date.fromisoformat(fr)).days > 400: return None, jerr('Choose a date range of up to 400 days.', 422)
    secs = {k: bool((d.get('sections') or {}).get(k)) for k in SECTIONS}
    if not any(secs.values()): return None, jerr('Tick at least one section to include.', 422)
    ck = sql('SELECT day,mood,sleep,energy,discomfort,notes FROM checkins WHERE user_id=%s', (u['id'],), 'all')
    return RP.build(u, snapshot(u), ck, plist(u), {'from': fr, 'to': to, 'sections': secs, 'appointment_notes': str(d.get('appointment_notes') or '')[:2000]}), None

@app.post('/api/report/preview')
@authed
def report_preview(u):
    rep, err = report_for(u); return err or jsonify(report=rep)

@app.post('/api/report/pdf')
@authed
def report_pdf(u):
    rep, err = report_for(u)
    if err: return err
    return Response(RP.render_pdf(rep), mimetype='application/pdf', headers={'Content-Disposition': f'attachment; filename=evara-health-summary-{dt.date.today().isoformat()}.pdf'})


try:
    with app.app_context():
        init_db()
except Exception as exc:       # a clear message instead of a wall of traceback text
    shown = re.sub(r'://([^:/@]+):[^@]+@', r'://\1:***@', DB_URL)
    raise SystemExit(f'\nEVARA could not start: the database is not reachable.\n  Database: {shown}\n  Reason:   {exc}\n\n'
                     'Fix: start PostgreSQL and check DATABASE_URL, or delete the DATABASE_URL setting to use the built-in SQLite file.\n')

@app.get('/api/health')                        # open http://127.0.0.1:5000/api/health to check the server and database
def health():
    return jsonify(ok=True, database='postgresql' if PG else 'sqlite')

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print(f'\nEVARA is running. Database: {DB_SOURCE}.\nOpen  http://127.0.0.1:{port}  in your browser (do not open welcome.html directly).\n')
    app.run(host='127.0.0.1', port=int(os.environ.get('PORT', 5000)), debug=os.environ.get('FLASK_DEBUG') == '1')
