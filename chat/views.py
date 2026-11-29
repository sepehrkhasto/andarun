from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.csp import csp_override

# The room page holds the decrypted messages and the key, so it gets the
# strictest policy: on top of the site policy, Trusted Types make the
# browser refuse any innerHTML-style write, the classic XSS doorway.
# The one policy allowed is "andarun-sw": it can only produce the address of
# our own service worker, so it cannot be used to write HTML or run code.
ROOM_CSP = {
    **settings.SECURE_CSP,
    "require-trusted-types-for": ["'script'"],
    "trusted-types": ["andarun-sw"],
}


@login_required
@csp_override(ROOM_CSP)
def room(request):
    return render(request, "chat/room.html")
