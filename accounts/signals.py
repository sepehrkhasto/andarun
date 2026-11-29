import logging

from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

log = logging.getLogger("andarun.security")


# Security events go to the log (on PythonAnywhere: the error log of the
# web app). Usernames are logged with %r so a crafted name cannot add fake
# lines to the log. IP addresses are not logged.

@receiver(user_login_failed)
def login_failed(sender, credentials, request=None, **kwargs):
    log.warning("login failed for %r", str(credentials.get("username", ""))[:64])


@receiver(user_logged_in)
def logged_in(sender, request, user, **kwargs):
    log.info("login: %r", user.username)


@receiver(user_logged_out)
def logged_out(sender, request, user, **kwargs):
    if user is not None:
        log.info("logout: %r", user.username)
