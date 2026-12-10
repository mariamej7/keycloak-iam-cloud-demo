"""Applique les réglages Zero Trust à un realm Keycloak existant, via l'API d'administration.

Utile surtout sur Render : Keycloak n'importe le fichier de realm que si le realm
n'existe pas encore. Ce script peut être relancé sans risque (idempotent).

Ce qu'il configure :
  1. Sessions et jetons courts, protection contre la force brute, journal des événements,
     politique de mots de passe.
  2. Un flux de connexion à deux niveaux (step-up) :
       niveau 1 « silver » = mot de passe ; niveau 2 « gold » = mot de passe + code TOTP.
     Les portails demandent « gold » uniquement pour la page Administration.
  3. Des groupes métier (Etudiants, Enseignants, Administration) portant les rôles,
     pour l'arrivée d'un nouveau salarié en une seule action.
  4. L'enrôlement TOTP obligatoire pour admin.universite (s'il n'a pas encore de code).

Utilisation :
  python scripts/zero_trust_setup.py --url https://iam2026-keycloak-....onrender.com --realm universite-demo-123
  (le mot de passe du compte kcadmin est demandé, ou lu dans la variable KC_ADMIN_PASSWORD)
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys

import httpx

FLOW = 'browser-zero-trust'
ACR_MAP = '{"silver":1,"gold":2}'
GROUPS = {'Etudiants': 'ETUDIANT', 'Enseignants': 'PROFESSEUR', 'Administration': 'ADMIN'}
REALM_SETTINGS = {
    'accessTokenLifespan': 300,
    'ssoSessionIdleTimeout': 900,
    'ssoSessionMaxLifespan': 28800,
    'bruteForceProtected': True,
    'permanentLockout': False,
    'failureFactor': 5,
    'waitIncrementSeconds': 60,
    'maxFailureWaitSeconds': 900,
    'eventsEnabled': True,
    'eventsExpiration': 604800,
    'adminEventsEnabled': True,
    'adminEventsDetailsEnabled': True,
    'passwordPolicy': 'length(12) and notUsername and notEmail and passwordHistory(3)',
}


class Admin:
    def __init__(self, url: str, realm: str, user: str, password: str):
        self.url, self.realm = url.rstrip('/'), realm
        r = httpx.post(f'{self.url}/realms/master/protocol/openid-connect/token', timeout=60, data={
            'grant_type': 'password', 'client_id': 'admin-cli', 'username': user, 'password': password})
        if r.status_code != 200:
            sys.exit(f'Connexion administrateur refusée ({r.status_code}). Vérifiez le compte et le mot de passe.')
        self.h = {'Authorization': f"Bearer {r.json()['access_token']}"}

    def req(self, method: str, path: str, **kw):
        r = httpx.request(method, f'{self.url}/admin/realms/{self.realm}{path}', headers=self.h, timeout=60, **kw)
        if r.status_code >= 400:
            sys.exit(f'Erreur {r.status_code} sur {method} {path} : {r.text[:300]}')
        return r.json() if r.content and 'json' in r.headers.get('content-type', '') else None


def setup_realm(a: Admin, password_policy: bool):
    realm = a.req('GET', '')
    settings = dict(REALM_SETTINGS)
    if not password_policy:
        settings.pop('passwordPolicy')
    realm.update(settings)
    realm.setdefault('attributes', {})['acr.loa.map'] = ACR_MAP
    a.req('PUT', '', json=realm)
    print('✓ Realm : sessions courtes, force brute, événements, correspondance ACR silver=1 / gold=2'
          + (', politique de mots de passe' if password_policy else ''))


def executions(a: Admin, alias: str):
    return a.req('GET', f'/authentication/flows/{alias}/executions')


def set_requirement(a: Admin, flow_alias: str, exe: dict, requirement: str):
    exe = dict(exe, requirement=requirement)
    a.req('PUT', f'/authentication/flows/{flow_alias}/executions', json=exe)


def add_loa_condition(a: Admin, parent: str, level: int, max_age: int):
    a.req('POST', f'/authentication/flows/{parent}/executions/execution',
          json={'provider': 'conditional-level-of-authentication'})
    exe = [e for e in executions(a, parent) if e.get('providerId') == 'conditional-level-of-authentication'][-1]
    set_requirement(a, parent, exe, 'REQUIRED')
    a.req('POST', f"/authentication/executions/{exe['id']}/config", json={
        'alias': f'zt-niveau-{level}', 'config': {'loa-condition-level': str(level), 'loa-max-age': str(max_age)}})


def setup_flow(a: Admin, loa2_max_age: int):
    flows = {f['alias'] for f in a.req('GET', '/authentication/flows')}
    if FLOW not in flows:
        a.req('POST', '/authentication/flows', json={
            'alias': FLOW, 'description': 'Connexion à niveaux : mot de passe, puis code TOTP pour les accès sensibles',
            'providerId': 'basic-flow', 'topLevel': True, 'builtIn': False})
        # Cookie SSO (alternative) ou formulaire à niveaux (alternative)
        a.req('POST', f'/authentication/flows/{FLOW}/executions/execution', json={'provider': 'auth-cookie'})
        a.req('POST', f'/authentication/flows/{FLOW}/executions/flow',
              json={'alias': 'zt-authentification', 'type': 'basic-flow', 'description': 'Formulaires'})
        for e in executions(a, FLOW):
            if e.get('level') == 0:
                set_requirement(a, FLOW, e, 'ALTERNATIVE')
        # Niveau 1 : mot de passe
        a.req('POST', '/authentication/flows/zt-authentification/executions/flow',
              json={'alias': 'zt-niveau-1-mot-de-passe', 'type': 'basic-flow', 'description': 'Niveau silver'})
        add_loa_condition(a, 'zt-niveau-1-mot-de-passe', 1, 36000)
        a.req('POST', '/authentication/flows/zt-niveau-1-mot-de-passe/executions/execution',
              json={'provider': 'auth-username-password-form'})
        # Niveau 2 : code TOTP, redemandé si le dernier date de plus de loa2_max_age secondes
        a.req('POST', '/authentication/flows/zt-authentification/executions/flow',
              json={'alias': 'zt-niveau-2-code-totp', 'type': 'basic-flow', 'description': 'Niveau gold'})
        add_loa_condition(a, 'zt-niveau-2-code-totp', 2, loa2_max_age)
        a.req('POST', '/authentication/flows/zt-niveau-2-code-totp/executions/execution',
              json={'provider': 'auth-otp-form'})
        for sub in ('zt-niveau-1-mot-de-passe', 'zt-niveau-2-code-totp'):
            for e in executions(a, sub):
                if e.get('providerId') in ('auth-username-password-form', 'auth-otp-form'):
                    set_requirement(a, sub, e, 'REQUIRED')
        for e in executions(a, 'zt-authentification'):
            if e.get('level') == 0:
                set_requirement(a, 'zt-authentification', e, 'CONDITIONAL')
    realm = a.req('GET', '')
    realm['browserFlow'] = FLOW
    a.req('PUT', '', json=realm)
    print(f'✓ Flux « {FLOW} » actif : mot de passe (silver), puis code TOTP pour les accès sensibles (gold, '
          f'redemandé après {loa2_max_age} s)')


def setup_groups(a: Admin):
    existing = {g['name']: g for g in a.req('GET', '/groups', params={'briefRepresentation': 'true', 'max': 100})}
    for name, role_name in GROUPS.items():
        if name not in existing:
            a.req('POST', '/groups', json={'name': name})
            existing = {g['name']: g for g in a.req('GET', '/groups', params={'briefRepresentation': 'true', 'max': 100})}
        role = a.req('GET', f'/roles/{role_name}')
        a.req('POST', f"/groups/{existing[name]['id']}/role-mappings/realm", json=[role])
    print('✓ Groupes : ' + ', '.join(f'{g} → {r}' for g, r in GROUPS.items()))


def setup_admin_otp(a: Admin):
    users = a.req('GET', '/users', params={'username': 'admin.universite', 'exact': 'true'})
    if not users:
        print('· admin.universite introuvable : étape ignorée')
        return
    user = users[0]
    creds = a.req('GET', f"/users/{user['id']}/credentials")
    if any(c.get('type') == 'otp' for c in creds):
        print('✓ admin.universite a déjà un code TOTP enregistré')
        return
    actions = set(user.get('requiredActions') or []) | {'CONFIGURE_TOTP'}
    a.req('PUT', f"/users/{user['id']}", json={**user, 'requiredActions': sorted(actions)})
    print('✓ admin.universite devra enregistrer un code TOTP à sa prochaine connexion')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--url', default='http://localhost:8080')
    p.add_argument('--realm', default='universite')
    p.add_argument('--admin-user', default='kcadmin')
    p.add_argument('--loa2-max-age', type=int, default=300, help='secondes avant de redemander le code TOTP')
    p.add_argument('--no-password-policy', action='store_true', help='ne pas imposer la politique de mots de passe')
    args = p.parse_args()
    password = os.getenv('KC_ADMIN_PASSWORD') or getpass.getpass(f'Mot de passe de {args.admin_user} : ')
    a = Admin(args.url, args.realm, args.admin_user, password)
    print(f'Realm {args.realm} sur {args.url}')
    setup_realm(a, not args.no_password_policy)
    setup_flow(a, args.loa2_max_age)
    setup_groups(a)
    setup_admin_otp(a)
    print('Terminé. Pensez à définir ADMIN_REQUIRED_ACR=gold sur les deux portails.')


if __name__ == '__main__':
    main()
