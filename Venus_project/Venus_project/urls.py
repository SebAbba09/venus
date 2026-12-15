from django.contrib import admin
from django.shortcuts import redirect
from django.urls import include, path, reverse
from django.utils.http import urlencode
from django.views.generic import RedirectView


def connexion_admin(request):
    """The admin has no login of its own: password + e-mail code for everyone."""
    suite = request.GET.get('next') or reverse('admin:index')
    return redirect(f"{reverse('users:login')}?{urlencode({'next': suite})}")


urlpatterns = [
    path('admin/login/', connexion_admin),
    path('admin/', admin.site.urls),
    path('users/', include('users.urls')),
    path('chat/', include('chat.urls')),
    path('knowledge/', include('knowledge.urls')),
    path('informations/', include('direction.urls')),
    path('', RedirectView.as_view(pattern_name='users:login', permanent=False)),
]
