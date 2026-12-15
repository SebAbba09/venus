"""Login security of Venus (15/12/2026).

* Lock: after ``MAX_ECHECS`` failed passwords for a login name, every attempt
  is refused for ``BLOCAGE_SECONDES`` seconds, existing account or not (no
  account enumeration).  The lock is checked before the password.
* Second factor, mandatory for every account: a 6-digit code sent by e-mail,
  valid ``VALIDITE_CODE`` minutes, single use, ``MAX_ESSAIS_CODE`` attempts,
  resent at most every ``DELAI_RENVOI`` seconds.  Only an HMAC of the code is
  kept, in the server-side session.  The user is told by e-mail of every
  completed login (OWASP: notify when a code is used).

Events are logged to ``users.securite`` without passwords or codes.
"""
import hashlib
import hmac
import logging
import math
import secrets
import time
from datetime import datetime, timedelta

from django.conf import settings
from django.core.cache import cache
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from .models import VerrouillageConnexion

logger = logging.getLogger('users.securite')

MAX_ECHECS = 5
BLOCAGE_SECONDES = 30
VALIDITE_CODE = timedelta(minutes=10)
MAX_ESSAIS_CODE = 5
DELAI_RENVOI = timedelta(seconds=60)
MAX_RENVOIS = 3
CLE_SESSION = 'vm_2fa'


def double_auth_active():
    """The e-mailed code is required, except on a development machine where
    M2_DOUBLE_AUTH=0; production ignores that switch."""
    return bool(getattr(settings, 'IS_PRODUCTION', False) or getattr(settings, 'M2_DOUBLE_AUTH', True))


def _cle(identifiant):
    return (identifiant or '').strip().lower()[:150]


# --- Lock ---------------------------------------------------------------------

def secondes_de_blocage(identifiant):
    """Seconds left before the login name may try again (0 when free)."""
    ligne = VerrouillageConnexion.objects.filter(identifiant=_cle(identifiant)).first()
    if ligne is None or ligne.verrouille_jusqua is None:
        return 0
    reste = (ligne.verrouille_jusqua - timezone.now()).total_seconds()
    return max(0, math.ceil(reste))


def enregistrer_echec(identifiant, adresse_ip=''):
    """Count a failure; lock the login name once the limit is reached."""
    maintenant = timezone.now()
    with transaction.atomic():
        ligne, _ = VerrouillageConnexion.objects.select_for_update().get_or_create(
            identifiant=_cle(identifiant))
        ligne.echecs += 1
        ligne.dernier_echec = maintenant
        if ligne.echecs >= MAX_ECHECS:
            ligne.verrouille_jusqua = maintenant + timedelta(seconds=BLOCAGE_SECONDES)
            ligne.echecs = 0
            logger.warning('verrouillage identifiant=%r ip=%s duree=%ss',
                           ligne.identifiant, adresse_ip, BLOCAGE_SECONDES)
        ligne.save()
    logger.info('echec_connexion identifiant=%r ip=%s', _cle(identifiant), adresse_ip)


def effacer_echecs(identifiant):
    VerrouillageConnexion.objects.filter(identifiant=_cle(identifiant)).update(
        echecs=0, verrouille_jusqua=None)


# --- E-mail code ----------------------------------------------------------------

def _empreinte(code, user_id):
    message = f'{user_id}:{code}'.encode()
    return hmac.new(settings.SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()


def masquer_email(adresse):
    nom, _, domaine = adresse.partition('@')
    return f'{nom[:1]}{"•" * max(2, len(nom) - 1)}@{domaine}'


def _envoyer_code(user, code):
    send_mail(
        subject='Votre code de connexion Venus',
        message=(
            f'Bonjour {user.get_full_name() or user.get_username()},\n\n'
            f'Votre code de connexion à Venus M2 est : {code}\n\n'
            f'Il est valable {int(VALIDITE_CODE.total_seconds() // 60)} minutes et ne sert qu’une fois.\n'
            'Si vous n’êtes pas à l’origine de cette demande, ne communiquez ce code à personne '
            'et prévenez l’administration de l’ESTM : quelqu’un connaît votre mot de passe.\n'
        ),
        from_email=None,
        recipient_list=[user.email],
    )


def _envoyer_code_sans_planter(user, code):
    """Send the code; on an SMTP or network failure, log it and return False.

    The login must not end in a server error when Gmail refuses the message
    (wrong app password, network down): the page says so and offers a resend.
    """
    try:
        _envoyer_code(user, code)
    except Exception as exc:  # SMTPException, OSError, timeout...
        logger.error('envoi_code_echoue user_id=%s erreur=%s', user.pk, exc.__class__.__name__)
        return False
    return True


def _marquer_envoi(en_cours, envoye, maintenant):
    """Remember whether the e-mail left; a failed send may be retried at once."""
    en_cours['envoi_echoue'] = not envoye
    if not envoye:
        en_cours['envoye'] = (maintenant - DELAI_RENVOI).isoformat()


def etat_verification(en_cours):
    """What the code page shows: seconds left, resend delay, resends left."""
    maintenant = timezone.now()
    restant = (datetime.fromisoformat(en_cours['expire']) - maintenant).total_seconds()
    prochain = datetime.fromisoformat(en_cours['envoye']) + DELAI_RENVOI
    return {
        'secondes_restantes': max(int(restant), 0),
        'renvoi_dans': max(int((prochain - maintenant).total_seconds()) + 1, 0) if maintenant < prochain else 0,
        'renvois_restants': max(MAX_RENVOIS - en_cours['renvois'], 0),
        'envoi_echoue': bool(en_cours.get('envoi_echoue')),
    }


def demarrer_verification(request, user, prochaine_page):
    """After a correct password: send a code and remember the pending login."""
    code = f'{secrets.randbelow(10 ** 6):06d}'
    maintenant = timezone.now()
    # New session key before anything is stored (session fixation).
    request.session.cycle_key()
    request.session[CLE_SESSION] = {
        'user_id': user.pk,
        'backend': user.backend,
        'empreinte': _empreinte(code, user.pk),
        'expire': (maintenant + VALIDITE_CODE).isoformat(),
        'envoye': maintenant.isoformat(),
        'essais': 0,
        'renvois': 0,
        'suite': prochaine_page,
    }
    envoye = _envoyer_code_sans_planter(user, code)
    en_cours = request.session[CLE_SESSION]
    _marquer_envoi(en_cours, envoye, maintenant)
    request.session[CLE_SESSION] = en_cours
    if envoye:
        logger.info('code_envoye user_id=%s', user.pk)


def verification_en_cours(request):
    return request.session.get(CLE_SESSION)


def renvoyer_code(request, user):
    """Send a new code; returns the seconds to wait when it is too early."""
    en_cours = request.session[CLE_SESSION]
    maintenant = timezone.now()
    prochain = datetime.fromisoformat(en_cours['envoye']) + DELAI_RENVOI
    if maintenant < prochain:
        return int((prochain - maintenant).total_seconds()) + 1
    if en_cours['renvois'] >= MAX_RENVOIS:
        return -1
    code = f'{secrets.randbelow(10 ** 6):06d}'
    en_cours.update({
        'empreinte': _empreinte(code, user.pk),
        'expire': (maintenant + VALIDITE_CODE).isoformat(),
        'envoye': maintenant.isoformat(),
        'essais': 0,
        'renvois': en_cours['renvois'] + 1,
    })
    envoye = _envoyer_code_sans_planter(user, code)
    _marquer_envoi(en_cours, envoye, maintenant)
    request.session[CLE_SESSION] = en_cours
    if envoye:
        logger.info('code_renvoye user_id=%s', user.pk)
    return 0


def controler_code(request, code):
    """Check a typed code: 'ok', 'faux', 'expire' or 'epuise' (too many tries)."""
    en_cours = request.session[CLE_SESSION]
    if timezone.now() > datetime.fromisoformat(en_cours['expire']):
        return 'expire'
    attendu = en_cours['empreinte']
    recu = _empreinte((code or '').strip(), en_cours['user_id'])
    if hmac.compare_digest(attendu, recu):
        return 'ok'
    en_cours['essais'] += 1
    request.session[CLE_SESSION] = en_cours
    logger.info('code_faux user_id=%s essai=%s', en_cours['user_id'], en_cours['essais'])
    return 'epuise' if en_cours['essais'] >= MAX_ESSAIS_CODE else 'faux'


def abandonner_verification(request):
    request.session.pop(CLE_SESSION, None)


def notifier_connexion(user, adresse_ip):
    """Tell the user that their account was just opened (code used)."""
    moment = timezone.localtime().strftime('%d/%m/%Y à %H:%M')
    send_mail(
        subject='Nouvelle connexion à votre compte Venus',
        message=(
            f'Bonjour {user.get_full_name() or user.get_username()},\n\n'
            f'Votre compte Venus M2 vient d’être ouvert le {moment}'
            f'{f" depuis l’adresse {adresse_ip}" if adresse_ip else ""}.\n'
            'Si ce n’est pas vous, prévenez immédiatement l’administration de l’ESTM.\n'
        ),
        from_email=None,
        recipient_list=[user.email],
        fail_silently=True,
    )


# --- Sign-up rate limit ----------------------------------------------------------
# Attempts (POST) per minute, per address and for the whole site.  This slows
# down automated sign-ups; volumetric attacks are absorbed upstream (Cloudflare).
MAX_INSCRIPTIONS_PAR_IP = 5
MAX_INSCRIPTIONS_GLOBAL = 30


def _compter(cle, maximum, duree=60):
    """Fixed window of `duree` seconds; True while the count stays within the maximum."""
    fenetre = int(time.time() // duree)
    cle = f'vm_limite:{cle}:{duree}:{fenetre}'
    cache.add(cle, 0, timeout=duree * 2)
    try:
        total = cache.incr(cle)
    except ValueError:  # expired between add and incr
        cache.set(cle, 1, timeout=duree * 2)
        total = 1
    return total <= maximum


def inscription_autorisee(adresse_ip):
    par_ip = _compter(f'inscription:ip:{adresse_ip}', MAX_INSCRIPTIONS_PAR_IP)
    global_ = _compter('inscription:global', MAX_INSCRIPTIONS_GLOBAL)
    if not (par_ip and global_):
        logger.warning('inscriptions_limitees ip=%s', adresse_ip)
        return False
    return True


# --- Forgotten password (15/12/2026) ----------------------------------------------
# Requests per minute from one address; e-mails per quarter of an hour to one
# mailbox (beyond it the request is silently ignored, so nothing is revealed).
MAX_REINITIALISATIONS_PAR_IP = 5
MAX_REINITIALISATIONS_PAR_EMAIL = 3
DUREE_LIMITE_EMAIL = 15 * 60


def reinitialisation_autorisee(adresse_ip):
    if not _compter(f'mdp:ip:{adresse_ip}', MAX_REINITIALISATIONS_PAR_IP):
        logger.warning('reinitialisations_limitees ip=%s', adresse_ip)
        return False
    return True


def reinitialisation_par_email_autorisee(email):
    empreinte = hashlib.sha256((email or '').strip().lower().encode()).hexdigest()[:24]
    return _compter(f'mdp:email:{empreinte}', MAX_REINITIALISATIONS_PAR_EMAIL, DUREE_LIMITE_EMAIL)


def notifier_mot_de_passe_modifie(user, adresse_ip):
    """Tell the user that their password was just changed by the e-mailed link."""
    moment = timezone.localtime().strftime('%d/%m/%Y à %H:%M')
    send_mail(
        subject='Votre mot de passe Venus a été modifié',
        message=(
            f'Bonjour {user.get_full_name() or user.get_username()},\n\n'
            f'Le mot de passe de votre compte Venus M2 a été modifié le {moment}'
            f'{f" depuis l’adresse {adresse_ip}" if adresse_ip else ""}.\n'
            'Si ce n’est pas vous, prévenez immédiatement l’administration de l’ESTM.\n'
        ),
        from_email=None,
        recipient_list=[user.email],
        fail_silently=True,
    )
