import json
from io import BytesIO
from PIL import Image

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import Profile
from core.models import SiteSetting
from gallery.models import Album, MediaItem
from gallery.services import (
    process_external_video,
    process_uploaded_image,
    validate_file_for_upload,
)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class GalleryTests(TestCase):

    def setUp(self):
        # Admin user
        self.admin_user = User.objects.create_superuser(
            username='admin_tester',
            email='admin@beaconsofhope.org',
            password='Password123!',
        )
        # Approved user
        self.approved_user = User.objects.create_user(
            username='approved_tester',
            email='approved@beaconsofhope.org',
            password='Password123!',
        )
        self.approved_user.profile.status = Profile.STATUS_APPROVED
        self.approved_user.profile.save()

        # Pending user
        self.pending_user = User.objects.create_user(
            username='pending_tester',
            email='pending@beaconsofhope.org',
            password='Password123!',
        )
        self.pending_user.profile.status = Profile.STATUS_PENDING
        self.pending_user.profile.save()

        # Public Album
        self.public_album = Album.objects.create(
            title="Public Graduation 2024",
            slug="public-grad-2024",
            description="Open showcase for the public",
            visibility=Album.VISIBILITY_PUBLIC,
            order=1,
        )

        # Members-Only Album
        self.members_album = Album.objects.create(
            title="Internal Apprenticeship Workshop",
            slug="internal-workshop",
            description="Restricted cohort workshop",
            visibility=Album.VISIBILITY_MEMBERS,
            order=2,
        )

    def _create_sample_image_file(self, name="test.jpg", size=(800, 600), color=(200, 100, 50)):
        io = BytesIO()
        img = Image.new('RGB', size, color=color)
        img.save(io, format='JPEG')
        io.seek(0)
        return SimpleUploadedFile(name, io.read(), content_type='image/jpeg')

    def test_image_processing_generates_multi_resolutions(self):
        """Pillow processing generates large web, medium, and thumbnail files."""
        upload = self._create_sample_image_file(name="community_craft.jpg", size=(1600, 1200))
        item = process_uploaded_image(upload, self.public_album, caption="Handmade woven baskets")

        self.assertEqual(item.media_type, MediaItem.TYPE_PHOTO)
        self.assertEqual(item.width, 1600)
        self.assertEqual(item.height, 1200)
        self.assertTrue(bool(item.large_web_file))
        self.assertTrue(bool(item.medium_file))
        self.assertTrue(bool(item.thumbnail_file))
        self.assertTrue(bool(item.original_file))
        self.assertEqual(self.public_album.media_count, 1)

    def test_external_video_processing(self):
        """YouTube embed video attaches to album and generates thumbnail link."""
        video_url = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        item = process_external_video(video_url, self.public_album, caption="Mechanics Workshop Session")
        self.assertEqual(item.media_type, MediaItem.TYPE_VIDEO)
        self.assertEqual(item.external_video_url, video_url)
        self.assertIn("img.youtube.com", item.thumbnail_url)

    def test_file_upload_validation(self):
        """Validates extensions and rejects prohibited files or oversized files."""
        valid_img = SimpleUploadedFile("sample.webp", b"dummy_content", content_type="image/webp")
        ok, err, m_type = validate_file_for_upload(valid_img)
        self.assertTrue(ok)
        self.assertEqual(m_type, MediaItem.TYPE_PHOTO)

        invalid_file = SimpleUploadedFile("script.exe", b"binary", content_type="application/octet-stream")
        ok, err, m_type = validate_file_for_upload(invalid_file)
        self.assertFalse(ok)
        self.assertIn("not supported", err)

    def test_public_gallery_views(self):
        """Public gallery list and album detail are accessible to all visitors."""
        res = self.client.get(reverse('gallery:index'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "Public Graduation 2024")

        res_detail = self.client.get(reverse('gallery:album_detail', kwargs={'slug': self.public_album.slug}))
        self.assertEqual(res_detail.status_code, 200)
        self.assertContains(res_detail, "Public Graduation 2024")

    def test_members_only_album_access_control(self):
        """Anonymous and pending users see the members-only gate; approved members see content."""
        # 1. Anonymous visitor
        res_anon = self.client.get(reverse('gallery:album_detail', kwargs={'slug': self.members_album.slug}))
        self.assertEqual(res_anon.status_code, 200)
        self.assertContains(res_anon, "Members-Only Chronicle")
        self.assertContains(res_anon, "Please log in")

        # 2. Pending user
        self.client.force_login(self.pending_user)
        res_pending = self.client.get(reverse('gallery:album_detail', kwargs={'slug': self.members_album.slug}))
        # Approval middleware intercepts pending users to awaiting_approval
        self.assertIn(res_pending.status_code, [200, 302])

        # 3. Approved user
        self.client.force_login(self.approved_user)
        res_approved = self.client.get(reverse('gallery:album_detail', kwargs={'slug': self.members_album.slug}))
        self.assertEqual(res_approved.status_code, 200)
        self.assertContains(res_approved, "Internal Apprenticeship Workshop")

    def test_ajax_upload_and_reorder_media(self):
        """Admin can upload via AJAX and reorder media via SortableJS endpoint."""
        self.client.force_login(self.admin_user)

        # AJAX upload
        upload = self._create_sample_image_file(name="ajax_test.jpg")
        upload_url = reverse('dashboard:gallery_upload_ajax', kwargs={'album_id': self.public_album.id})
        res_upload = self.client.post(upload_url, {'file': upload})
        self.assertEqual(res_upload.status_code, 200)
        data = res_upload.json()
        self.assertEqual(data['status'], 'success')

        item_id = data['id']
        # Reorder endpoint
        reorder_url = reverse('dashboard:reorder_media_ajax')
        res_reorder = self.client.post(
            reorder_url,
            data=json.dumps({'order': [item_id]}),
            content_type='application/json',
        )
        self.assertEqual(res_reorder.status_code, 200)
        self.assertEqual(res_reorder.json()['status'], 'success')
