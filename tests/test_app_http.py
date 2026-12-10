"""Tests HTTP limités à l'application, sans Keycloak lancé.

Ces tests ne remplacent PAS une validation OpenID Connect réelle dans le navigateur.
"""
import base64
import json
import os
import time

import pytest

pytest.importorskip('authlib')

from itsdangerous import TimestampSigner
from fastapi.testclient import TestClient

os.environ['SESSION_SECRET'] = 'only-test-secret-not-for-production'
os.environ['APP_VARIANT'] = 'universite'
from app.main import app  # noqa: E402


def session_cookie(user, fresh=True):
    if fresh and 'verified_at' not in user:
        user = {**user, 'verified_at': int(time.time())}
    payload = json.dumps({'user': user}).encode('utf8')
    signer = TimestampSigner('only-test-secret-not-for-production-universite')
    return signer.sign(base64.b64encode(payload)).decode('utf8')


def test_home_and_health():
    with TestClient(app) as client:
        assert client.get('/').status_code == 200
        assert client.get('/health').json()['status'] == 'ok'


def test_redirect_anonymous_to_login():
    with TestClient(app) as client:
        res = client.get('/espace/admin', follow_redirects=False)
        assert res.status_code == 303
        assert res.headers['location'] == '/login?next=%2Fespace%2Fadmin'


def test_student_admin_is_http_403():
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie({'username': 'etudiant', 'roles': ['ETUDIANT']}))
        assert client.get('/espace/etudiant').status_code == 200
        response = client.get('/espace/admin')
        assert response.status_code == 403
        assert 'Accès refusé' in response.text

def test_complete_logout_redirects_to_keycloak_and_clears_session():
    from urllib.parse import parse_qs, urlsplit

    with TestClient(app, base_url='http://localhost:8000') as client:
        client.cookies.set('session_keycloak_universite', session_cookie({
            'username': 'etudiant', 'roles': ['ETUDIANT']
        }))
        response = client.post('/logout', follow_redirects=False)
        assert response.status_code == 303
        url = urlsplit(response.headers['location'])
        assert url.path.endswith('/realms/universite/protocol/openid-connect/logout')
        query = parse_qs(url.query)
        assert query['client_id'] == ['portail-universite']
        assert query['post_logout_redirect_uri'] == ['http://localhost:8000/auth/callback']
        assert query['state'] == ['logout-complete']
        assert 'session_keycloak_universite' in response.headers.get('set-cookie', '')
        assert client.get('/').status_code == 200


def test_logout_callback_returns_to_public_home():
    with TestClient(app) as client:
        response = client.get('/auth/callback?state=logout-complete', follow_redirects=False)
        assert response.status_code == 303
        assert response.headers['location'] == '/'


def test_home_displays_complete_logout_control_after_authentication():
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie({
            'username': 'etudiant', 'roles': ['ETUDIANT']
        }))
        response = client.get('/')
        assert response.status_code == 200
        assert 'Déconnexion complète' in response.text

def test_login_shows_waiting_page_instead_of_http_500_when_keycloak_is_sleeping(monkeypatch):
    import httpx
    from unittest.mock import AsyncMock
    from app import main as module

    req = httpx.Request('GET', 'https://keycloak.example/realms/test/.well-known/openid-configuration')
    resp = httpx.Response(502, request=req)
    err = httpx.HTTPStatusError('Keycloak temporarily unavailable', request=req, response=resp)
    monkeypatch.setattr(module.oauth.keycloak, 'authorize_redirect', AsyncMock(side_effect=err))
    with TestClient(app) as client:
        response = client.get('/login', follow_redirects=False)
        assert response.status_code == 503
        assert 'Keycloak se prépare' in response.text
        assert 'window.location.assign(\'/login\')' in response.text
        assert 'Réessayer maintenant' in response.text


def test_login_still_redirects_when_keycloak_is_ready(monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi.responses import RedirectResponse
    from app import main as module

    monkeypatch.setattr(
        module.oauth.keycloak, 'authorize_redirect',
        AsyncMock(return_value=RedirectResponse('https://keycloak.example/login', status_code=302))
    )
    with TestClient(app) as client:
        response = client.get('/login', follow_redirects=False)
        assert response.status_code == 302
        assert response.headers['location'] == 'https://keycloak.example/login'

def test_oidc_registration_uses_known_endpoints_without_discovery_before_redirect():
    """Eviter le 502 sur .well-known lorsque Keycloak gratuit est en veille."""
    from app import main as module
    client = module.oauth.keycloak
    assert client._server_metadata_url is None
    assert client.authorize_url.endswith('/realms/universite/protocol/openid-connect/auth')
    assert client.access_token_url.endswith('/realms/universite/protocol/openid-connect/token')
    assert client.server_metadata['jwks_uri'].endswith('/realms/universite/protocol/openid-connect/certs')
    assert client.server_metadata['issuer'].endswith('/realms/universite')


# --- Zero Trust ---------------------------------------------------------------

def test_zero_trust_stale_session_is_revalidated_with_keycloak():
    """Une session plus ancienne que REVALIDATE_SECONDS est oubliee : retour vers Keycloak."""
    from app import main as module
    old = int(time.time()) - module.REVALIDATE_SECONDS - 5
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie(
            {'username': 'etudiant', 'roles': ['ETUDIANT'], 'verified_at': old}))
        res = client.get('/espace/etudiant', follow_redirects=False)
        assert res.status_code == 303
        assert res.headers['location'] == '/login?next=%2Fespace%2Fetudiant'


def test_zero_trust_session_without_verification_time_is_not_trusted():
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie(
            {'username': 'etudiant', 'roles': ['ETUDIANT']}, fresh=False))
        assert client.get('/espace/etudiant', follow_redirects=False).status_code == 303


def test_zero_trust_fresh_session_shows_last_verification():
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie({'username': 'etudiant', 'roles': ['ETUDIANT']}))
        res = client.get('/espace/etudiant')
        assert res.status_code == 200
        assert 'identité confirmée par Keycloak' in res.text


def test_next_parameter_rejects_external_redirects():
    from app.main import safe_next
    assert safe_next('/espace/admin') == '/espace/admin'
    assert safe_next('https://evil.example') is None
    assert safe_next('//evil.example') is None
    assert safe_next(None) is None


# --- Vérification renforcée (step-up) ---------------------------------------------

def test_step_up_admin_without_gold_is_sent_back_to_keycloak(monkeypatch):
    from app import main as module
    monkeypatch.setattr(module, 'ADMIN_REQUIRED_ACR', 'gold')
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie(
            {'username': 'admin.universite', 'roles': ['ADMIN'], 'acr': 'silver'}))
        res = client.get('/espace/admin', follow_redirects=False)
        assert res.status_code == 303
        assert res.headers['location'] == '/login?next=%2Fespace%2Fadmin&acr=gold'
        # Les autres espaces restent accessibles au niveau habituel.
        assert client.get('/espace/professeur').status_code == 200


def test_step_up_admin_with_gold_is_allowed(monkeypatch):
    from app import main as module
    monkeypatch.setattr(module, 'ADMIN_REQUIRED_ACR', 'gold')
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie(
            {'username': 'admin.universite', 'roles': ['ADMIN'], 'acr': 'gold'}))
        res = client.get('/espace/admin')
        assert res.status_code == 200
        assert 'Vérification renforcée' in res.text


def test_step_up_does_not_apply_to_students(monkeypatch):
    from app import main as module
    monkeypatch.setattr(module, 'ADMIN_REQUIRED_ACR', 'gold')
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', session_cookie({'username': 'etudiant', 'roles': ['ETUDIANT']}))
        assert client.get('/espace/admin', follow_redirects=False).status_code == 403


def test_login_forwards_acr_values_to_keycloak(monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi.responses import RedirectResponse
    from app import main as module
    mock = AsyncMock(return_value=RedirectResponse('https://keycloak.example/auth', status_code=302))
    monkeypatch.setattr(module.oauth.keycloak, 'authorize_redirect', mock)
    with TestClient(app) as client:
        client.get('/login?next=/espace/admin&acr=gold', follow_redirects=False)
        assert mock.call_args.kwargs.get('acr_values') == 'gold'
        client.get('/login?acr=evil', follow_redirects=False)
        assert 'acr_values' not in mock.call_args.kwargs


def test_step_up_never_loops_when_keycloak_cannot_provide_gold(monkeypatch):
    """Si Keycloak n'est pas configuré pour le niveau gold, refus clair au lieu d'une boucle."""
    import base64, json
    from itsdangerous import TimestampSigner
    from app import main as module
    monkeypatch.setattr(module, 'ADMIN_REQUIRED_ACR', 'gold')
    payload = json.dumps({'user': {'username': 'admin.universite', 'roles': ['ADMIN'], 'acr': '1',
                                   'verified_at': int(time.time())},
                          'step_up_failed': '/espace/admin'}).encode('utf8')
    cookie = TimestampSigner('only-test-secret-not-for-production-universite').sign(base64.b64encode(payload)).decode('utf8')
    with TestClient(app) as client:
        client.cookies.set('session_keycloak_universite', cookie)
        res = client.get('/espace/admin', follow_redirects=False)
        assert res.status_code == 403
        assert 'vérification renforcée' in res.text
