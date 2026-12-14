from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render

from .forms import InscriptionForm, LoginForm


def login_view(request):
    if request.method == "POST":
        form = LoginForm(request, data=request.POST)
        if form.is_valid():
            login(request, form.get_user())
            return redirect("chat:conversation")
    else:
        form = LoginForm(request)
    return render(request, "users/login.html", {"form": form})


def inscription_view(request):
    """Create an inactive account without role; an administrator activates it."""
    if request.user.is_authenticated:
        return redirect("chat:conversation")
    if request.method == "POST":
        form = InscriptionForm(request.POST)
        if form.is_valid():
            form.save()
            return render(request, "users/register.html", {"inscription_enregistree": True})
    else:
        form = InscriptionForm()
    return render(request, "users/register.html", {"form": form})


@login_required
def logout_view(request):
    if request.method == "POST":
        logout(request)
    return redirect("users:login")
