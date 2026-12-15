"""Security middlewares of Venus (15/12/2026).

* ``EntetesSecuriteMiddleware``: Content-Security-Policy (only resources of
  the site itself, no inline script, no framing), Permissions-Policy (no
  camera, microphone, geolocation...) and Cross-Origin-Resource-Policy.
  The Django admin keeps inline styles (its templates use them).
* ``DureeSessionMiddleware``: absolute session lifetime.  The idle timeout is
  SESSION_COOKIE_AGE (renewed on every request); this one cannot be renewed.
"""
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.utils import timezone

_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
_CSP_ADMIN = _CSP.replace("style-src 'self'", "style-src 'self' 'unsafe-inline'")
_PERMISSIONS = (
    'camera=(), microphone=(), geolocation=(), payment=(), usb=(), '
    'interest-cohort=(), browsing-topics=()'
)


class EntetesSecuriteMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        politique = _CSP_ADMIN if request.path.startswith('/admin/') else _CSP
        response.headers.setdefault('Content-Security-Policy', politique)
        response.headers.setdefault('Permissions-Policy', _PERMISSIONS)
        response.headers.setdefault('Cross-Origin-Resource-Policy', 'same-origin')
        return response


class DureeSessionMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            debut = request.session.get('vm_connecte_le')
            limite = timedelta(hours=getattr(settings, 'M2_DUREE_MAX_SESSION_HEURES', 8))
            if debut:
                try:
                    ouverte_le = datetime.fromisoformat(debut)
                except ValueError:
                    ouverte_le = None
                if ouverte_le is None or timezone.now() - ouverte_le > limite:
                    logout(request)
                    return redirect(settings.LOGIN_URL)
            else:
                # Session opened before this rule: start counting now.
                request.session['vm_connecte_le'] = timezone.now().isoformat()
        return self.get_response(request)
