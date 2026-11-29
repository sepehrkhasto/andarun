import logging

from django import forms
from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth import views as auth_views
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.views.decorators.debug import sensitive_post_parameters

from .forms import SignupForm
from .ratelimit import HOUR, MINUTE, client_ip, hit, reset, too_many

log = logging.getLogger("andarun.security")


def style_login_form(form):
    form.fields["username"].label = "نام کاربری"
    form.fields["username"].widget.attrs.update(dir="ltr", autocapitalize="none", spellcheck="false")
    form.fields["username"].widget.attrs.pop("autofocus", None)   # the page focuses it, and only with a real keyboard
    form.fields["password"].label = "رمز حساب"
    return form


def signup_form(*args):
    form = SignupForm(*args, auto_id="signup_%s")
    for field in form.fields.values():
        field.widget.attrs.pop("autofocus", None)
    return form


# Login and signup are two faces of one card, so both forms are on both pages.
# Their ids get a prefix, otherwise "id_username" would exist twice.
class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    redirect_authenticated_user = True

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["auto_id"] = "login_%s"
        return kwargs

    def get_form(self, form_class=None):
        return style_login_form(super().get_form(form_class))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(login_form=context["form"], signup_form=signup_form(), side="login")
        return context

    def post(self, request, *args, **kwargs):
        ip = client_ip(request)
        username = request.POST.get("username", "").strip().lower()[:64]
        self.pair = f"{username}\n{ip}"
        wait = (
            # one address trying many accounts
            hit("login-ip", ip, 20, 15 * MINUTE)
            # one address guessing one account
            or hit("login-user-ip", self.pair, 5, 15 * MINUTE)
            # many addresses guessing one account
            or hit("login-user", username, 50, HOUR)
        )
        if wait:
            return too_many(request, wait)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        reset("login-user-ip", self.pair)
        return super().form_valid(form)


class PasswordChangeView(auth_views.PasswordChangeView):
    template_name = "accounts/password_change.html"
    success_url = reverse_lazy("accounts:password_change_done")

    def post(self, request, *args, **kwargs):
        wait = hit("password-change", request.user.pk, 5, 15 * MINUTE)
        if wait:
            return too_many(request, wait)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        log.info("password changed: %r", self.request.user.username)
        return super().form_valid(form)


@sensitive_post_parameters("invite_code", "password1", "password2")
def signup(request):
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)

    if request.method == "POST":
        wait = hit("signup-ip", client_ip(request), 10, HOUR)
        if wait:
            return too_many(request, wait)

    form = signup_form(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            user = form.save()
        except forms.ValidationError as error:
            form.add_error(None, error)
        else:
            log.info("signup with invite: %r", user.username)
            login(request, user)
            return redirect(settings.LOGIN_REDIRECT_URL)

    login_form = style_login_form(AuthenticationForm(request, auto_id="login_%s"))
    return render(request, "accounts/signup.html", {"form": form, "login_form": login_form, "signup_form": form, "side": "signup", "next": ""})
