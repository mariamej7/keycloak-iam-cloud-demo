"""Rejoue automatiquement toute la démonstration Zero Trust sur la version LOCALE (localhost).

Prérequis : Keycloak local (compose.yaml), scripts/zero_trust_setup.py appliqué,
portails lancés avec REVALIDATE_SECONDS=20 et ADMIN_REQUIRED_ACR=gold,
pip install pyotp beautifulsoup4. Variable KC_ADMIN_PASSWORD = mot de passe de kcadmin.
"""
import re, sys, time
import httpx, pyotp
from bs4 import BeautifulSoup
import os
KC = os.getenv('KEYCLOAK_URL', 'http://localhost:8080')
def token():
    r = httpx.post(f'{KC}/realms/master/protocol/openid-connect/token', data={'grant_type': 'password', 'client_id': 'admin-cli', 'username': os.getenv('KC_ADMIN_USER', 'kcadmin'), 'password': os.environ['KC_ADMIN_PASSWORD']})
    r.raise_for_status(); return r.json()['access_token']

CAMPUS, BIBLIO = 'http://localhost:8000', 'http://localhost:8001'
PW = {'etudiant': 'Etudiant2026!', 'professeur': 'Professeur2026!', 'admin.universite': 'AdminUniv2026!'}
OK, KO = '✅', '❌'
results = []
otp_secret = {}

def check(label, cond, detail=''):
    results.append((label, cond)); print(f"{OK if cond else KO} {label} {detail}")

def browser():
    # Un vrai navigateur traite localhost comme un contexte sûr et renvoie les cookies Secure ;
    # httpx ne le fait pas en HTTP : on retire le drapeau, uniquement pour ce test local.
    c = httpx.Client(follow_redirects=True, timeout=30)
    def unsecure(resp):
        for ck in c.cookies.jar: ck.secure = False
    def hook(resp):
        resp.read()
        for h in resp.headers.get_list('set-cookie'):
            pass
    c.event_hooks['response'] = [lambda resp: None]
    orig = c.send
    def send(req, **kw):
        r = orig(req, **kw); unsecure(r); return r
    c.send = send
    return c

def form(html, fid=None):
    soup = BeautifulSoup(html, 'html.parser')
    f = soup.find('form', id=fid) if fid else soup.find('form')
    if not f: return None, None
    data = {i.get('name'): i.get('value', '') for i in f.find_all('input') if i.get('name')}
    return f.get('action'), data

def page_kind(r):
    t = r.text
    if 'kc-totp-settings-form' in t or 'totpSecret' in t: return 'otp-setup'
    if 'kc-otp-login-form' in t or 'name="otp"' in t: return 'otp'
    if 'kc-form-login' in t: return 'login'
    return 'app'

def kc_error(r):
    m = re.search(r'(kc-feedback-text|input-error[^"]*")[^>]*>\s*([^<]+)', r.text)
    return m.group(2).strip() if m else ''

def login(b, base, user, pw, path='/login', otp=True):
    r = b.get(base + path)
    if page_kind(r) == 'login':
        action, data = form(r.text, 'kc-form-login'); data.update(username=user, password=pw)
        r = b.post(action, data=data)
    return answer_otp(b, r, user) if otp else r

def fresh_code(user):
    t = pyotp.TOTP(otp_secret[user])
    last = otp_secret.get(user + ':last')
    while t.now() == last: time.sleep(1)
    otp_secret[user + ':last'] = t.now(); return t.now()

def answer_otp(b, r, user):
    for _ in range(3):
        k = page_kind(r)
        if k == 'otp-setup':
            action, data = form(r.text, 'kc-totp-settings-form')
            import base64; otp_secret[user] = base64.b32encode(data['totpSecret'].encode()).decode()
            data.update(totp=fresh_code(user), userLabel='telephone-demo')
            r = b.post(action, data=data)
        elif k == 'otp':
            action, data = form(r.text, 'kc-otp-login-form'); data['otp'] = fresh_code(user)
            r = b.post(action, data=data)
        else: break
    return r

H = lambda: {'Authorization': 'Bearer ' + token()}
A = f'{KC}/admin/realms/universite'
def admin_get(p, **kw): return httpx.get(A + p, headers=H(), **kw).json()
uid = lambda u: admin_get('/users', params={'username': u, 'exact': 'true'})[0]['id']

for u in ['etudiant','professeur','admin.universite']:
    httpx.post(f"{A}/users/{uid(u)}/logout", headers=H())
for x in admin_get('/users', params={'username':'nouveau.salarie','exact':'true'}): httpx.delete(f"{A}/users/{x['id']}", headers=H())
# Repartir d'un administrateur sans code TOTP enregistré (enrôlement rejoué)
_aid = uid('admin.universite')
for c in admin_get(f'/users/{_aid}/credentials'):
    if c['type'] == 'otp': httpx.delete(f"{A}/users/{_aid}/credentials/{c['id']}", headers=H())
_u = admin_get(f'/users/{_aid}'); _u['requiredActions'] = ['CONFIGURE_TOTP']; httpx.put(f'{A}/users/{_aid}', headers=H(), json=_u)
print('— Acte 1-3 : IAM')
sara = browser()
r = login(sara, CAMPUS, 'etudiant', PW['etudiant'])
check('Sara connectée à CampusCloud via Keycloak', 'Authentifié via Keycloak' in r.text and str(r.url).startswith(CAMPUS))
check('Espace étudiant = 200', sara.get(CAMPUS + '/espace/etudiant').status_code == 200)
check('Administration = 403', sara.get(CAMPUS + '/espace/admin').status_code == 403)
r = sara.get(BIBLIO + '/login')
check('SSO : BiblioCloud sans formulaire', page_kind(r) == 'app' and 'Authentifié via Keycloak' in r.text and str(r.url).startswith(BIBLIO))
sess = admin_get(f"/users/{uid('etudiant')}/sessions")
clients = set(sess[0]['clients'].values()) if sess else set()
check('Console : 1 session, 2 clients', len(sess) == 1 and clients == {'portail-universite', 'portail-bibliotheque'}, str(clients))

print('— Acte : accès sensible (step-up) et premier enrôlement TOTP')
amine = browser()
r = login(amine, CAMPUS, 'admin.universite', PW['admin.universite'])
check('Admin : enrôlement TOTP imposé puis connecté', 'admin.universite' in otp_secret and str(r.url).startswith(CAMPUS))
check('Admin : espace professeur sans code (niveau silver)', amine.get(CAMPUS + '/espace/professeur').status_code == 200)
r = amine.get(CAMPUS + '/espace/admin')
check('Admin : page Administration → Keycloak demande le code', page_kind(r) == 'otp', str(r.url)[:60])
r = answer_otp(amine, r, 'admin.universite')
check('Admin : code saisi → Administration 200, niveau gold', r.status_code == 200 and 'Vérification renforcée' in r.text and 'gold' in r.text)

print("— Acte : l'attaquant a volé le mot de passe administrateur")
att = browser()
r = login(att, CAMPUS, 'admin.universite', PW['admin.universite'], otp=False)
check('Attaquant : connexion niveau 1 réussie (mot de passe seul)', page_kind(r) == 'app')
r = att.get(CAMPUS + '/espace/admin')
check('Attaquant : Administration exige un code qu\'il n\'a pas', page_kind(r) == 'otp')
action, data = form(r.text, 'kc-otp-login-form'); data['otp'] = '000000'
r = att.post(action, data=data)
check('Attaquant : faux code refusé', page_kind(r) == 'otp', kc_error(r))

print('— Acte : arrivée d\'un nouveau salarié (groupe)')
h = H()
httpx.post(A + '/users', headers=h, json={'username': 'nouveau.salarie', 'firstName': 'Nadia', 'lastName': 'Nouvelle', 'email': 'nouveau.salarie@demo-universite.example', 'enabled': True, 'emailVerified': True,
          'credentials': [{'type': 'password', 'value': 'Bienvenue-PME-2026', 'temporary': False}]})
nid = uid('nouveau.salarie')
gid = [g for g in admin_get('/groups') if g['name'] == 'Enseignants'][0]['id']
httpx.put(f'{A}/users/{nid}/groups/{gid}', headers=h)
nad = browser()
r = login(nad, CAMPUS, 'nouveau.salarie', 'Bienvenue-PME-2026')
check('Nouveau salarié : connecté', 'Authentifié via Keycloak' in r.text)
r = nad.get(CAMPUS + '/espace/professeur')
check('Nouveau salarié : rôle PROFESSEUR hérité du groupe → 200', r.status_code == 200 and 'PROFESSEUR' in r.text)
check('Nouveau salarié : Administration 403', nad.get(CAMPUS + '/espace/admin').status_code == 403)
r = httpx.put(f'{A}/users/{nid}/reset-password', headers=h, json={'type': 'password', 'value': '123456', 'temporary': False})
check('Politique : mot de passe « 123456 » refusé', r.status_code == 400, r.text[:80])

print('— Acte : compte de Sara compromis → désactivé')
u = admin_get(f"/users/{uid('etudiant')}"); u['enabled'] = False
httpx.put(f"{A}/users/{u['id']}", headers=H(), json=u)
check('Juste après : encore 200 (dans le délai de revérification)', sara.get(CAMPUS + '/espace/etudiant').status_code == 200)
time.sleep(22)
r1 = sara.get(CAMPUS + '/espace/etudiant'); r2 = sara.get(BIBLIO + '/espace/etudiant')
check('Après 20 s : CampusCloud renvoie vers Keycloak', page_kind(r1) == 'login' and r1.status_code != 200 or page_kind(r1) == 'login', f"{r1.status_code} {kc_error(r1)}")
check('Après 20 s : BiblioCloud aussi', page_kind(r2) == 'login', f"{r2.status_code} {kc_error(r2)}")
action, data = form(r1.text, 'kc-form-login'); data.update(username='etudiant', password=PW['etudiant'])
r = sara.post(action, data=data)
check('Sara ne peut plus se reconnecter', page_kind(r) == 'login', kc_error(r))
u['enabled'] = True; httpx.put(f"{A}/users/{u['id']}", headers=H(), json=u)

print('— Acte : force brute sur professeur')
bf = browser()
r = bf.get(CAMPUS + '/login')
for i, wrong in enumerate(['123456', 'password', 'azerty', 'professeur', 'Prof2026']):
    action, data = form(r.text, 'kc-form-login'); data.update(username='professeur', password=wrong); r = bf.post(action, data=data)
action, data = form(r.text, 'kc-form-login'); data.update(username='professeur', password=PW['professeur']); r = bf.post(action, data=data)
check('6e essai avec le BON mot de passe : refusé', page_kind(r) == 'login', kc_error(r))
st = httpx.get(f"{KC}/admin/realms/universite/attack-detection/brute-force/users/{uid('professeur')}", headers=H()).json()
check('Console : compte professeur signalé bloqué', st.get('disabled') is True, str(st))
httpx.delete(f"{KC}/admin/realms/universite/attack-detection/brute-force/users/{uid('professeur')}", headers=H())

print('— Acte : journal')
ev = admin_get('/events', params={'max': 500})
types = {}
for e in ev: types[e['type']] = types.get(e['type'], 0) + 1
check('Événements utilisateurs enregistrés', {'LOGIN', 'LOGIN_ERROR', 'CODE_TO_TOKEN'} <= set(types), str(types))
errs = {e.get('error') for e in ev if e['type'] == 'LOGIN_ERROR'}
print('   erreurs vues :', errs)
ae = admin_get('/admin-events', params={'max': 200})
check('Événements d\'administration enregistrés', len(ae) > 0, f"{len(ae)} actions, ex. {ae[0]['operationType']} {ae[0]['resourcePath'][:40] if ae else ''}")

# nettoyage
httpx.delete(f'{A}/users/{nid}', headers=H())
print(f"\n{sum(c for _, c in results)}/{len(results)} vérifications réussies")
