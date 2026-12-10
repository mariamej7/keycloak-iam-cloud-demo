# Vers une architecture Zero Trust : identité centralisée d'une PME avec Keycloak

Ce document décrit comment la démonstration CampusCloud / BiblioCloud applique les
principes Zero Trust, et comment la même approche s'étend à une PME.

## 1. Principe

Le Zero Trust (NIST SP 800-207) part d'une idée simple : **aucune confiance implicite**,
ni pour un utilisateur déjà connecté, ni pour une machine située « à l'intérieur » du réseau.
Chaque accès à une ressource est vérifié explicitement, avec le moins de droits possible,
en supposant qu'une compromission a peut-être déjà eu lieu.

Dans une PME, les applications sont souvent en SaaS ou dans le Cloud et les salariés
travaillent à distance : le pare-feu de l'entreprise n'est plus une frontière utile.
**L'identité devient le nouveau périmètre**, et Keycloak en est le point central.

## 2. Ce qui est en place dans la démonstration

| Principe Zero Trust | Mise en œuvre | Où |
|---|---|---|
| Vérifier explicitement | Authentification OIDC + PKCE S256, ID token signé vérifié (signature, iss, aud, exp, nonce) | Keycloak + `app/main.py` |
| Vérifier en continu | Le portail redemande à Keycloak de confirmer l'identité toutes les `REVALIDATE_SECONDS` (300 s par défaut) | `app/main.py` (`protected`) |
| Sessions courtes | Access token 5 min, session SSO 15 min d'inactivité, 8 h maximum | realm JSON |
| Moindre privilège | RBAC : ETUDIANT / PROFESSEUR / ADMIN, contrôle côté serveur sur chaque route (403) | `app/security.py` |
| MFA pour les comptes à privilèges | `admin.universite` doit enrôler un code TOTP à sa prochaine connexion (`CONFIGURE_TOTP`) | realm JSON |
| Vérification renforcée (step-up) | La page Administration exige le niveau `gold` (mot de passe + code TOTP) ; le reste du portail se contente du mot de passe (`silver`). Le code est redemandé s'il date de plus de 5 min | `scripts/zero_trust_setup.py` + `ADMIN_REQUIRED_ACR` |
| Arrivée et départ en une action | Groupes `Etudiants`, `Enseignants`, `Administration` portant les rôles : ajouter un nouveau salarié au groupe lui donne ses droits dans les deux applications | `scripts/zero_trust_setup.py` |
| Protéger les identifiants | Détection de force brute : blocage temporaire après 5 échecs | realm JSON |
| Politique de mots de passe | 12 caractères minimum, différent de l'identifiant et de l'e-mail, pas de réutilisation des 3 derniers (version locale ; à appliquer dans la console sur Render) | realm JSON local |
| Supposer la compromission | Journal des connexions et des actions d'administration conservé 7 jours | realm JSON |
| Révocation centralisée | Désactiver un compte ou fermer sa session dans Keycloak coupe l'accès aux deux portails au plus tard à la revérification suivante | Keycloak + `app/main.py` |
| Chiffrer tous les flux | HTTPS sur les trois services, Require SSL | Render + realm |

## 3. Appliquer les réglages au Keycloak déjà déployé

Keycloak n'importe le fichier de realm **que si le realm n'existe pas encore**. Sur Render,
le realm `universite-demo-123` existe déjà.

**Méthode recommandée : le script** (rejouable sans risque), depuis l'ordinateur :

```bash
pip install httpx
python scripts/zero_trust_setup.py --url https://iam2026-keycloak-mariam-riad-ufwv.onrender.com --realm universite-demo-123
# le mot de passe de kcadmin est demandé
```

Il applique tout ce qui suit, crée le flux de connexion à niveaux `browser-zero-trust`
(silver = mot de passe, gold = mot de passe + TOTP) et les groupes. Puis, sur les deux services
portails de Render : `ADMIN_REQUIRED_ACR=gold` et `REVALIDATE_SECONDS=60` pour la démonstration.

**Méthode manuelle** dans la console (compte `kcadmin`, realm `universite-demo-123`) :

1. **Realm settings → Sessions** : *SSO Session Idle* = 15 min, *SSO Session Max* = 8 h.
2. **Realm settings → Tokens** : *Access Token Lifespan* = 5 min.
3. **Realm settings → Security defenses → Brute force detection** : *Lockout temporarily*,
   *Max login failures* = 5, *Wait increment* = 1 min, *Max wait* = 15 min.
4. **Realm settings → Events → User events settings** : *Save events* = On, expiration 7 jours ;
   **Admin events settings** : *Save events* = On, *Include representation* = On.
5. **Authentication → Policies → Password policy** : *Minimum length* 12, *Not username*,
   *Not email*, *Password history* 3. Les mots de passe existants restent valables ;
   la politique s'applique au prochain changement.
6. **Users → admin.universite → Required user actions** : *Configure OTP*.
7. Service Render des deux portails : variable `REVALIDATE_SECONDS` (300, ou 60 pour la démonstration).

## 4. Scénarios de démonstration

Tous ces scénarios ont été vérifiés automatiquement sur Keycloak 26.8.2 en local
(`scripts/demo_e2e_locale.py` : 24 vérifications).

1. **MFA pour l'administrateur** : connexion avec `admin.universite` → Keycloak impose
   l'enrôlement d'une application TOTP (Google Authenticator, FreeOTP…), puis demande
   le code à chaque connexion. Les comptes étudiant et professeur ne sont pas concernés.
1 bis. **Accès sensible** : `admin.universite` navigue avec son seul mot de passe ; dès qu'il ouvre
   *Administration*, Keycloak redemande le code TOTP. Un attaquant qui a volé le mot de passe
   peut entrer dans le portail mais **pas** dans l'administration.
1 ter. **Nouveau salarié** : créer `nouveau.salarie` (mot de passe de 12 caractères minimum),
   l'ajouter au groupe `Enseignants` : il accède aussitôt à l'espace professeur des deux portails.
2. **Révocation centralisée** : l'étudiant est connecté aux deux portails. Dans la console,
   **Sessions → Sign out** (ou désactiver le compte). Au plus tard après `REVALIDATE_SECONDS`,
   l'ouverture d'un espace protégé renvoie vers Keycloak, qui redemande le mot de passe
   (ou refuse la connexion si le compte est désactivé).
3. **Retrait d'un droit** : retirer le rôle ETUDIANT dans *Role mapping* ; à la revérification
   suivante, l'espace étudiant répond 403.
4. **Force brute** : 5 mauvais mots de passe → Keycloak bloque temporairement le compte ;
   l'événement apparaît dans **Events**.
5. **Traçabilité** : **Events → User events** montre les connexions (LOGIN, LOGIN_ERROR,
   CODE_TO_TOKEN, LOGOUT) ; **Admin events** montre les modifications faites dans la console.

## 5. Architecture cible pour une PME

```
 Salariés (bureau, télétravail) · Prestataires · Administrateurs
                     │  HTTPS uniquement
                     ▼
         ┌───────────────────────────┐
         │  Keycloak (IdP, PDP)      │◄── Annuaire AD / LDAP (fédération)
         │  SSO · MFA · rôles ·      │◄── Google / Microsoft (comptes externes)
         │  sessions · journal       │──► SIEM / journalisation centrale
         └─────────────┬─────────────┘
                       │ OIDC / SAML (jetons courts, signés)
        ┌──────────────┼───────────────┬────────────────┐
        ▼              ▼               ▼                ▼
   Intranet        ERP / CRM       Messagerie,      API internes
   (OIDC)          (OIDC/SAML)     fichiers (SaaS)  (access token vérifié
                                                    à chaque appel)
```

Feuille de route conseillée pour une PME :

1. **Inventaire** des applications et des comptes ; un realm pour l'entreprise.
2. **Centraliser** la connexion : SSO OIDC/SAML pour chaque application, fédération de l'annuaire existant.
3. **MFA** d'abord pour les administrateurs et les accès distants, puis pour tous.
4. **Moindre privilège** : rôles et groupes par métier, revue trimestrielle des droits.
5. **Sessions et jetons courts**, révocation centralisée au départ d'un salarié.
6. **Journaliser** les événements Keycloak vers un outil central et surveiller les anomalies.
7. Étapes suivantes : état de l'appareil (poste géré, à jour), accès conditionnel selon le contexte,
   micro-segmentation réseau, haute disponibilité de Keycloak.

## 6. Limites de la démonstration

- L'état de l'appareil (posture) et le contexte réseau ne sont pas évalués.
- Une seule instance Keycloak (offre gratuite) : point unique de défaillance.
- Les comptes de démonstration du Cloud ont un mot de passe volontairement faible.
- La revérification est faite par le portail à intervalle fixe ; une révocation n'est donc pas
  instantanée (délai maximal = `REVALIDATE_SECONDS`). La déconnexion back-channel OIDC permettrait
  une révocation immédiate.
