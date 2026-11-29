from django.utils.cache import add_never_cache_headers


class PrivacyHeadersMiddleware:
    """Headers Django does not set by itself.

    * no caching anywhere: no page of this site should stay in a shared
      cache or in the browser's back/forward history on a shared computer
    * Permissions-Policy: the page may not use camera, microphone, location
    * Cross-Origin-Resource-Policy: other sites may not embed our files
    * X-Robots-Tag: search engines should not list the site
    """

    PERMISSIONS = (
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), "
        "serial=(), hid=(), display-capture=(), browsing-topics=()"
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if "Cache-Control" not in response:
            add_never_cache_headers(response)
        response.setdefault("Permissions-Policy", self.PERMISSIONS)
        response.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.setdefault("X-Robots-Tag", "noindex, nofollow")
        return response
