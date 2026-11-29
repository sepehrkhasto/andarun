from django.contrib.staticfiles.storage import ManifestStaticFilesStorage


class HashedStaticStorage(ManifestStaticFilesStorage):
    # a file missing from the manifest is served under its plain name
    # instead of raising an error (tests and `runserver` before collectstatic)
    manifest_strict = False
    # also rewrite `import ... from "./crypto.js"` inside ES modules
    support_js_module_import_aggregation = True

    def stored_name(self, name):
        try:
            return super().stored_name(name)
        except ValueError:
            # not collected yet (development, tests): use the plain name
            return name
