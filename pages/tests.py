import tempfile
from io import StringIO
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse

from Micu_market.settings import _should_load_dotenv

from .checks import production_environment_checks
from .views import bad_request_view, permission_denied_view, server_error_view

_MANIFEST_STATIC_ROOT = tempfile.mkdtemp(prefix="mm-manifest-static-")


class SettingsLoadingTests(TestCase):
    def test_dotenv_is_disabled_outside_local_and_test_settings(self):
        self.assertFalse(_should_load_dotenv("Micu_market.settings_production"))
        self.assertFalse(_should_load_dotenv("Micu_market.settings_staging"))
        self.assertTrue(_should_load_dotenv("Micu_market.settings"))
        self.assertTrue(_should_load_dotenv("Micu_market.settings_test"))


class ProjectUrlSecurityTests(TestCase):
    def test_admin_url_is_not_default_admin_path(self):
        self.assertNotEqual(reverse('admin:index'), '/admin/')

    def test_healthcheck_returns_ok(self):
        response = self.client.get(reverse('pages:healthcheck'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')
        self.assertEqual(response.json()['database'], 'ok')

    def test_root_healthcheck_returns_ok(self):
        response = self.client.get(reverse('healthcheck'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['status'], 'ok')

    def test_security_headers_are_present(self):
        response = self.client.get(reverse('healthcheck'))
        self.assertEqual(response['Permissions-Policy'], 'geolocation=(), microphone=(), camera=()')
        self.assertEqual(response['X-Permitted-Cross-Domain-Policies'], 'none')
        self.assertEqual(response['Cross-Origin-Resource-Policy'], 'same-site')
        self.assertEqual(response['Cross-Origin-Opener-Policy'], 'same-origin')
        self.assertEqual(response['X-Download-Options'], 'noopen')
        self.assertIn("default-src 'self'", response['Content-Security-Policy-Report-Only'])
        self.assertIn("frame-ancestors 'none'", response['Content-Security-Policy-Report-Only'])

    def test_manifest_endpoint_returns_pwa_metadata(self):
        response = self.client.get(reverse('manifest'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/manifest+json')
        self.assertEqual(response.json()['short_name'], 'Micu Market')

    def test_service_worker_endpoint_is_root_scoped(self):
        response = self.client.get(reverse('service_worker'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('application/javascript', response['Content-Type'])
        self.assertContains(response, 'self.addEventListener("fetch"', status_code=200)
        self.assertContains(response, 'response.ok && response.type === "basic"', status_code=200)

    def test_offline_page_is_noindex(self):
        response = self.client.get(reverse('offline'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<meta name="robots" content="noindex,nofollow">')

    def test_home_links_manifest_and_pwa_registration(self):
        response = self.client.get(reverse('listings:home'))

        self.assertContains(response, '<link rel="manifest" href="/manifest.webmanifest">')
        self.assertContains(response, '/static/js/pwa.js')

    def test_home_includes_cookie_consent(self):
        response = self.client.get(reverse('listings:home'))

        self.assertContains(response, 'id="cookieConsent"')
        self.assertContains(response, reverse('pages:privacy'))
        self.assertContains(response, '/static/js/cookie-consent.js')

    def test_privacy_page_documents_cookie_policy(self):
        response = self.client.get(reverse('pages:privacy'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Politica de confidențialitate')
        self.assertContains(response, 'Cookie-uri')

    @override_settings(DEBUG=False, ALLOWED_HOSTS=['testserver'])
    def test_custom_404_page_is_rendered(self):
        response = self.client.get('/pagina-care-nu-exista/')

        self.assertEqual(response.status_code, 404)
        self.assertContains(response, 'Pagina nu există', status_code=404)
        self.assertContains(response, 'noindex,nofollow', status_code=404)

    def test_custom_error_views_render_noindex_pages(self):
        request = RequestFactory().get('/error-test/')

        response_400 = bad_request_view(request, Exception('bad request'))
        response_403 = permission_denied_view(request, Exception('denied'))
        response_500 = server_error_view(request)

        self.assertEqual(response_400.status_code, 400)
        self.assertContains(response_400, 'Cerere invalidă', status_code=400)
        self.assertContains(response_403, 'Acces restricționat', status_code=403)
        self.assertContains(response_500, 'Eroare server', status_code=500)


@override_settings(
    STATIC_ROOT=_MANIFEST_STATIC_ROOT,
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"},
    },
)
class StaticManifestRenderTests(TestCase):
    """Render the key pages under manifest storage (as in production) to catch
    {% static '...' %} references to nonexistent files — a class of bug that
    otherwise passes tests (settings_test does not use manifest storage) and
    only 500s in production."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        call_command("collectstatic", "--noinput", "--clear", verbosity=0)

    def test_key_pages_render_with_manifest_static(self):
        for name in [
            "listings:home",
            "pages:home",
            "pages:about",
            "pages:terms",
            "pages:privacy",
            "listings:list",
            "account_login",
            "account_signup",
        ]:
            url = reverse(name)
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)


class DoctorCommandTests(TestCase):
    def test_doctor_checks_core_services(self):
        out = StringIO()

        call_command("doctor", stdout=out)

        output = out.getvalue()
        self.assertIn("OK database", output)
        self.assertIn("OK cache", output)
        self.assertIn("OK email", output)
        self.assertIn("OK storage", output)
        self.assertIn("Doctor checks passed.", output)

    @patch("pages.management.commands.doctor.cache.get", return_value="bad")
    def test_doctor_fails_when_cache_roundtrip_fails(self, _cache_get):
        with self.assertRaises(CommandError):
            call_command("doctor", "--skip-email", "--skip-storage", stdout=StringIO(), stderr=StringIO())


class DeploymentCheckTests(TestCase):
    @override_settings(
        DEBUG=False,
        ALLOWED_HOSTS=['market.micutu.com'],
        DEFAULT_FROM_EMAIL='noreply@micutu.com',
        SITE_URL='https://market.micutu.com',
        DATABASES={
            'default': {
                'ENGINE': 'django.db.backends.postgresql',
                'NAME': 'micu_market',
                'USER': 'micu',
                'PASSWORD': 'secret',
                'HOST': '127.0.0.1',
                'PORT': '5432',
            }
        },
    )
    @patch.dict('os.environ', {'DJANGO_ADMIN_URL': 'private-admin-path/'}, clear=True)
    def test_deploy_check_requires_explicit_allowed_hosts_env(self):
        issues = production_environment_checks(None)

        self.assertIn('micu.E005', {issue.id for issue in issues})

    @override_settings(
        DEBUG=False,
        ALLOWED_HOSTS=['market.micutu.com'],
        DEFAULT_FROM_EMAIL='noreply@micutu.com',
        SITE_URL='https://market.micutu.com',
        DATABASES={
            'default': {
                'ENGINE': 'django.db.backends.postgresql',
                'NAME': 'micu_market',
                'USER': 'micu',
                'PASSWORD': 'secret',
                'HOST': '127.0.0.1',
                'PORT': '5432',
            }
        },
    )
    @patch.dict('os.environ', {'DJANGO_ALLOWED_HOSTS': 'market.micutu.com'}, clear=True)
    def test_deploy_check_requires_explicit_admin_url_env(self):
        issues = production_environment_checks(None)

        self.assertIn('micu.E008', {issue.id for issue in issues})

    @override_settings(
        DEBUG=False,
        ALLOWED_HOSTS=['market.micutu.com'],
        DEFAULT_FROM_EMAIL='noreply@micutu.com',
        SITE_URL='http://market.micutu.com',
        DATABASES={
            'default': {
                'ENGINE': 'django.db.backends.postgresql',
                'NAME': 'micu_market',
                'USER': 'micu',
                'PASSWORD': 'secret',
                'HOST': '127.0.0.1',
                'PORT': '5432',
            }
        },
    )
    @patch.dict('os.environ', {'DJANGO_ALLOWED_HOSTS': 'market.micutu.com'})
    def test_deploy_check_requires_https_site_url(self):
        issues = production_environment_checks(None)

        self.assertIn('micu.E006', {issue.id for issue in issues})

    @override_settings(
        DEBUG=False,
        ALLOWED_HOSTS=['market.micutu.com'],
        DEFAULT_FROM_EMAIL='noreply@micutu.com',
        SITE_URL='https://evil.example',
        DATABASES={
            'default': {
                'ENGINE': 'django.db.backends.postgresql',
                'NAME': 'micu_market',
                'USER': 'micu',
                'PASSWORD': 'secret',
                'HOST': '127.0.0.1',
                'PORT': '5432',
            }
        },
    )
    @patch.dict('os.environ', {'DJANGO_ALLOWED_HOSTS': 'market.micutu.com'})
    def test_deploy_check_requires_site_url_host_in_allowed_hosts(self):
        issues = production_environment_checks(None)

        self.assertIn('micu.E007', {issue.id for issue in issues})
