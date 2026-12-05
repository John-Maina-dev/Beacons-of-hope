"""
Comprehensive verification suite for Vercel serverless deployment readiness:
- DisallowedHost fix (ALLOWED_HOSTS, CSRF_TRUSTED_ORIGINS, .vercel.app, VERCEL_URL, CUSTOM_DOMAIN)
- DEBUG defaults to False on Vercel/production & no debug traceback pages reachable
- vercel.json, pyproject.toml, wsgi.py (`application` & `app`), WhiteNoise, PostgreSQL DATABASE_URL
- S3 direct browser presigned PUT uploads & form consumption (bypassing 4.5 MB serverless limit)
- vercel_check management command
"""
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.auth.models import User
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from accounts.models import Profile
from beacons_project.settings.base import (
    _env_bool,
    build_allowed_hosts,
    build_csrf_trusted_origins,
)
from donations.models import TransparencyDocument
from gallery.models import Album, MediaItem


class VercelDeploymentSettingsTests(TestCase):
    def test_allowed_hosts_and_csrf_include_vercel_url_wildcard_and_custom_domain(self):
        env_sim = {
            'ALLOWED_HOSTS': ' app.example.org , https://extra.example.org/ ',
            'DJANGO_ALLOWED_HOSTS': 'legacy.example.org',
            'CSRF_TRUSTED_ORIGINS': 'https://app.example.org/',
            'CUSTOM_DOMAIN': 'beaconsofhope.org, www.beaconsofhope.org',
            'VERCEL_URL': 'beacons-of-hope-git-main.vercel.app',
            'VERCEL_BRANCH_URL': 'https://beacons-branch.vercel.app/',
            'SITE_URL': 'https://portal.beaconsofhope.org/',
        }
        hosts = build_allowed_hosts(environ_override=env_sim)
        origins = build_csrf_trusted_origins(environ_override=env_sim)

        self.assertIn('.vercel.app', hosts)
        self.assertIn('beacons-of-hope-git-main.vercel.app', hosts)
        self.assertIn('beacons-branch.vercel.app', hosts)
        self.assertIn('app.example.org', hosts)
        self.assertIn('extra.example.org', hosts)
        self.assertIn('legacy.example.org', hosts)
        self.assertIn('beaconsofhope.org', hosts)
        self.assertIn('www.beaconsofhope.org', hosts)
        self.assertIn('portal.beaconsofhope.org', hosts)

        self.assertIn('https://*.vercel.app', origins)
        self.assertIn('https://beacons-of-hope-git-main.vercel.app', origins)
        self.assertIn('https://beacons-branch.vercel.app', origins)
        self.assertIn('https://beaconsofhope.org', origins)
        self.assertIn('https://www.beaconsofhope.org', origins)
        self.assertIn('https://portal.beaconsofhope.org', origins)

    def test_live_http_host_validation_and_disallowed_host_returns_400_no_debug(self):
        with override_settings(
            DEBUG=False,
            ALLOWED_HOSTS=build_allowed_hosts(
                environ_override={
                    'CUSTOM_DOMAIN': 'beaconsofhope.org',
                    'VERCEL_URL': 'bohn-preview-123.vercel.app',
                }
            ),
        ):
            ok_vercel = self.client.get('/', HTTP_HOST='anything-preview.vercel.app')
            self.assertIn(ok_vercel.status_code, (200, 301, 302))

            ok_custom = self.client.get('/', HTTP_HOST='beaconsofhope.org')
            self.assertIn(ok_custom.status_code, (200, 301, 302))

            bad = self.client.get('/', HTTP_HOST='evil-attacker.invalid')
            self.assertEqual(bad.status_code, 400)
            body = bad.content.decode('utf-8', errors='replace')
            self.assertNotIn('Traceback', body)
            self.assertNotIn('DisallowedHost at /', body)

    def test_no_debug_pages_reachable_when_debug_false(self):
        with override_settings(DEBUG=False):
            res_404 = self.client.get('/definitely-missing-page-987654/')
            self.assertEqual(res_404.status_code, 404)
            body_404 = res_404.content.decode('utf-8', errors='replace')
            self.assertNotIn('Using the URLconf defined in', body_404)
            self.assertNotIn('Django tried these URL patterns', body_404)

            res_dbg = self.client.get('/__debug__/')
            self.assertEqual(res_dbg.status_code, 404)

    def test_vercel_subprocess_defaults_to_prod_debug_false_and_postgres_ssl(self):
        probe_code = (
            "import json, django; django.setup(); "
            "from django.conf import settings; "
            "print(json.dumps({"
            "'debug': settings.DEBUG, "
            "'env': settings.DJANGO_ENV, "
            "'hosts': settings.ALLOWED_HOSTS, "
            "'csrf': settings.CSRF_TRUSTED_ORIGINS, "
            "'db_engine': settings.DATABASES['default']['ENGINE'], "
            "'db_ssl': settings.DATABASES['default'].get('OPTIONS', {}).get('sslmode'), "
            "'conn_age': settings.DATABASES['default'].get('CONN_MAX_AGE'), "
            "'use_s3': settings.USE_S3_MEDIA, "
            "'storage': settings.STORAGES['default']['BACKEND'], "
            "'static_storage': settings.STORAGES['staticfiles']['BACKEND'], "
            "'log_handlers': list(settings.LOGGING['handlers'].keys()), "
            "}))"
        )
        env = os.environ.copy()
        # Strip local dev overrides so we verify genuine Vercel startup defaults
        # Blank (not popped) so a developer's local .env cannot refill them; blank = use Vercel defaults
        for k in (
            'DJANGO_ENV', 'DEBUG', 'DJANGO_DEBUG', 'ALLOWED_HOSTS', 'DJANGO_ALLOWED_HOSTS',
            'CSRF_TRUSTED_ORIGINS', 'SITE_URL', 'DB_CONN_MAX_AGE', 'DB_SSL_REQUIRE',
        ):
            env[k] = ''
        env.update({
            'DJANGO_SETTINGS_MODULE': 'beacons_project.settings',
            'VERCEL': '1',
            'VERCEL_ENV': 'production',
            'VERCEL_URL': 'beacons-hope-test.vercel.app',
            'CUSTOM_DOMAIN': 'beaconsofhope.org',
            'SECRET_KEY': 'v' * 64,
            'FIELD_ENCRYPTION_KEY': 'A' * 43 + '=',
            'DATABASE_URL': 'postgres://bohn:secretpass@ep-cool-pooler.aws.neon.tech:5432/bohn',
            'USE_S3_MEDIA': 'True',
            'AWS_ACCESS_KEY_ID': 'test-key',
            'AWS_SECRET_ACCESS_KEY': 'test-secret',
            'AWS_STORAGE_BUCKET_NAME': 'bohn-media',
            # Intentionally try setting DEBUG=True on Vercel to confirm prod.py still enforces False
            'DEBUG': 'True',
        })
        proc = subprocess.run(
            [sys.executable, '-c', probe_code],
            cwd=str(settings.BASE_DIR),
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertFalse(data['debug'])
        self.assertEqual(data['env'], 'production')
        self.assertIn('.vercel.app', data['hosts'])
        self.assertIn('beacons-hope-test.vercel.app', data['hosts'])
        self.assertIn('beaconsofhope.org', data['hosts'])
        self.assertIn('https://*.vercel.app', data['csrf'])
        self.assertIn('https://beaconsofhope.org', data['csrf'])
        self.assertEqual(data['db_engine'], 'django.db.backends.postgresql')
        self.assertEqual(data['db_ssl'], 'require')
        self.assertEqual(data['conn_age'], 0)
        self.assertTrue(data['use_s3'])
        self.assertEqual(data['storage'], 'storages.backends.s3.S3Storage')
        self.assertEqual(data['static_storage'], 'whitenoise.storage.CompressedManifestStaticFilesStorage')
        self.assertEqual(data['log_handlers'], ['console'])

    def test_vercel_files_wsgi_and_requirements_present(self):
        base = Path(settings.BASE_DIR)
        vj = json.loads((base / 'vercel.json').read_text(encoding='utf-8'))
        self.assertEqual(vj.get('framework'), 'django')
        self.assertIn('beacons_project/wsgi.py', vj.get('functions', {}))

        toml_txt = (base / 'pyproject.toml').read_text(encoding='utf-8')
        self.assertIn('beacons_project.wsgi:application', toml_txt)

        from beacons_project import wsgi
        self.assertTrue(callable(wsgi.application))
        self.assertIs(wsgi.app, wsgi.application)

        req_lines = [l.strip() for l in (base / 'requirements.txt').read_text(encoding='utf-8').splitlines() if l.strip() and not l.strip().startswith('#')]
        joined = '\n'.join(req_lines).lower()
        for pkg in ('whitenoise', 'psycopg2-binary', 'dj-database-url', 'django-storages[s3]', 'boto3'):
            self.assertIn(pkg, joined)

        self.assertIn('whitenoise.middleware.WhiteNoiseMiddleware', settings.MIDDLEWARE)
        self.assertTrue((base / 'DEPLOY_VERCEL.md').exists())


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class VercelDirectS3UploadAndCheckTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username='vercel_admin',
            email='vadmin@beaconsofhope.org',
            password='Password123!',
            is_staff=True,
        )
        self.admin.profile.role = Profile.ROLE_ADMIN
        self.admin.profile.status = Profile.STATUS_APPROVED
        self.admin.profile.save()

        self.member = User.objects.create_user(
            username='vercel_member',
            email='vmember@beaconsofhope.org',
            password='Password123!',
        )
        self.member.profile.role = Profile.ROLE_USER
        self.member.profile.status = Profile.STATUS_APPROVED
        self.member.profile.save()

        self.album = Album.objects.create(title='Vercel S3 Album', slug='vercel-s3-album')

    @override_settings(
        USE_S3_MEDIA=True,
        AWS_ACCESS_KEY_ID='test_key',
        AWS_SECRET_ACCESS_KEY='test_secret',
        AWS_STORAGE_BUCKET_NAME='bohn-test-bucket',
    )
    def test_s3_presign_endpoint_enforces_access_validation_and_size(self):
        url = reverse('dashboard:s3_presign_upload')

        # Anonymous & regular member blocked
        self.assertEqual(self.client.post(url, {}).status_code, 302)
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(url, {}).status_code, 403)

        self.client.force_login(self.admin)

        # Reject dangerous / invalid file extension
        bad_ext = self.client.post(
            url,
            data=json.dumps({'purpose': 'gallery_photo', 'filename': 'shell.exe', 'file_size': 1024}),
            content_type='application/json',
        )
        self.assertEqual(bad_ext.status_code, 400)

        # Reject zero/negative file size
        zero_sz = self.client.post(
            url,
            data=json.dumps({'purpose': 'gallery_photo', 'filename': 'pic.jpg', 'file_size': 0}),
            content_type='application/json',
        )
        self.assertEqual(zero_sz.status_code, 400)

        # Mock boto3 S3 client presigned URL generation (allows large >4.5 MB video directly to S3!)
        mock_s3 = MagicMock()
        mock_s3.generate_presigned_url.return_value = 'https://bohn-test-bucket.s3.amazonaws.com/presigned-put'
        with patch('core.storage_utils.get_s3_boto_client', return_value=mock_s3):
            res = self.client.post(
                url,
                data=json.dumps({
                    'purpose': 'gallery_video',
                    'filename': 'community_documentary.mp4',
                    'content_type': 'video/mp4',
                    'file_size': 85 * 1024 * 1024,  # 85 MB: far above Vercel's 4.5 MB limit!
                }),
                content_type='application/json',
            )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'success')
        self.assertTrue(data['key'].startswith('gallery/videos/'))
        self.assertTrue(data['key'].endswith('.mp4'))
        self.assertEqual(data['upload_url'], 'https://bohn-test-bucket.s3.amazonaws.com/presigned-put')
        mock_s3.generate_presigned_url.assert_called_once()

    @override_settings(
        USE_S3_MEDIA=True,
        AWS_ACCESS_KEY_ID='test_key',
        AWS_SECRET_ACCESS_KEY='test_secret',
        AWS_STORAGE_BUCKET_NAME='bohn-test-bucket',
    )
    def test_gallery_register_direct_and_transparency_form_direct_s3_key(self):
        from django.core.files.storage import default_storage

        self.client.force_login(self.admin)
        reg_url = reverse('dashboard:gallery_register_direct_upload', kwargs={'album_id': self.album.id})

        # 1. Path traversal / wrong prefix blocked cleanly
        bad_key = self.client.post(
            reg_url,
            data=json.dumps({'key': '../secrets.txt', 'media_type': 'video'}),
            content_type='application/json',
        )
        self.assertEqual(bad_key.status_code, 400)

        wrong_prefix = self.client.post(
            reg_url,
            data=json.dumps({'key': 'transparency/audit.pdf', 'media_type': 'photo'}),
            content_type='application/json',
        )
        self.assertEqual(wrong_prefix.status_code, 400)

        # 2. Valid direct S3 video registration (>4.5 MB simulated size, 0 bytes uploaded via Django!)
        with patch.object(default_storage, 'exists', return_value=True), patch.object(default_storage, 'size', return_value=120 * 1024 * 1024):
            ok_vid = self.client.post(
                reg_url,
                data=json.dumps({
                    'key': 'gallery/videos/vid_direct123456.mp4',
                    'media_type': 'video',
                    'file_size': 120 * 1024 * 1024,
                    'caption': 'Annual Summit Highlight',
                }),
                content_type='application/json',
            )
        self.assertEqual(ok_vid.status_code, 200)
        v_payload = ok_vid.json()
        self.assertEqual(v_payload['status'], 'success')
        self.assertEqual(v_payload['media_type'], MediaItem.TYPE_VIDEO)
        item = MediaItem.objects.get(pk=v_payload['id'])
        self.assertEqual(item.video_file.name, 'gallery/videos/vid_direct123456.mp4')
        self.assertEqual(item.file_size, 120 * 1024 * 1024)

        # 3. Transparency PDF direct S3 key upload via standard dashboard form (no binary in request.FILES!)
        with patch.object(default_storage, 'exists', return_value=True), patch.object(default_storage, 'size', return_value=18 * 1024 * 1024):
            res_doc = self.client.post(
                reverse('dashboard:donations'),
                {
                    'action': 'upload_doc',
                    'title': 'Audited Financial Report 2026',
                    'doc_type': 'Audited Financial Statement',
                    'fiscal_year': '2026',
                    'summary': 'Independent external audit uploaded directly to object storage.',
                    'published_date': '2026-12-05',
                    'direct_s3_key__file': 'transparency/audit2026_direct.pdf',
                },
            )
        self.assertEqual(res_doc.status_code, 302)
        doc = TransparencyDocument.objects.get(title='Audited Financial Report 2026')
        self.assertEqual(doc.file.name, 'transparency/audit2026_direct.pdf')

    def test_vercel_check_command_json_reports_status_and_missing_vars(self):
        out = io.StringIO()
        call_command('vercel_check', '--json', stdout=out)
        report = json.loads(out.getvalue())
        self.assertIn('checks', report)
        self.assertIn('env_vars', report)
        self.assertIn('missing_required_for_vercel', report)
        check_names = {c['name']: c for c in report['checks']}
        self.assertEqual(check_names['VERCEL_JSON']['status'], 'PASS')
        self.assertEqual(check_names['WSGI_ENTRYPOINT']['status'], 'PASS')
        self.assertEqual(check_names['WSGI_CALLABLE']['status'], 'PASS')
        self.assertEqual(check_names['ALLOWED_HOSTS']['status'], 'PASS')
        self.assertEqual(check_names['STATIC_WHITENOISE']['status'], 'PASS')
        self.assertEqual(check_names['S3_REQUIREMENTS']['status'], 'PASS')
        env_by_name = {r['name']: r for r in report['env_vars']}
        # In test env, S3 creds & Postgres are not configured for production -> accurately listed as needing config
        self.assertIn('AWS_STORAGE_BUCKET_NAME', report['missing_required_for_vercel'])
        self.assertEqual(env_by_name['USE_S3_MEDIA']['status'], 'DISABLED')

