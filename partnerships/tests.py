from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Profile
from .models import PartnerOrganization, PartnershipProposal


class PartnerOrganizationModelTest(TestCase):
    def test_partner_creation_and_slug(self):
        partner = PartnerOrganization.objects.create(
            name="Kisii Tea Growers Cooperative",
            tier=PartnerOrganization.TIER_COMMUNITY,
            description="Organic fertilizer and micro-drip deployment across 400 members.",
        )
        self.assertEqual(partner.slug, "kisii-tea-growers-cooperative")
        self.assertTrue(partner.is_active)


class PartnershipProposalModelTest(TestCase):
    def test_proposal_creation_and_reference(self):
        prop = PartnershipProposal.objects.create(
            organization_name="Global Tech for Good",
            contact_person="Rachel Adams",
            email="rachel@techforgood.org",
            org_type=PartnershipProposal.ORG_NGO,
            support_type=PartnershipProposal.SUPPORT_EQUIPMENT,
            proposal_details="Donation of 25 laptops.",
        )
        self.assertTrue(prop.reference_no.startswith(("EQP-", "PRT-", "SPN-", "PROP-")))
        self.assertEqual(prop.status, PartnershipProposal.STATUS_NEW)


class PublicPartnershipsFlowTest(TestCase):
    def setUp(self):
        self.client = Client()
        self.partner = PartnerOrganization.objects.create(
            name="Safaricom Telecommunications",
            tier=PartnerOrganization.TIER_TECH,
            description="Providing fiber internet connectivity.",
            is_active=True,
        )

    def test_showcase_and_proposal_form_page(self):
        resp = self.client.get(reverse('partnerships:list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Safaricom Telecommunications")

        # Root alias
        resp_alias = self.client.get(reverse('partners'))
        self.assertEqual(resp_alias.status_code, 200)

    def test_anti_spam_trap(self):
        bot_data = {
            'org_trap': 'bot-content',
            'organization_name': 'Scam Org',
            'contact_person': 'Robot',
            'email': 'bot@scam.org',
            'org_type': 'ngo',
            'support_type': 'grant',
            'proposal_details': 'Crypto proposal',
        }
        resp = self.client.post(reverse('partnerships:list'), bot_data)
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(PartnershipProposal.objects.filter(organization_name='Scam Org').exists())

    def test_valid_proposal_submission_flow(self):
        post_data = {
            'organization_name': 'Western Kenya Hydroponics Foundation',
            'contact_person': 'Eng. Julius Mogusu',
            'email': 'julius@hydroponics.org',
            'phone': '+254 722 999 000',
            'website': 'https://hydroponics.org',
            'org_type': PartnershipProposal.ORG_NGO,
            'support_type': PartnershipProposal.SUPPORT_EQUIPMENT,
            'proposal_details': 'Supplying 10 vertical hydroponics units for Kisii demonstration plots.',
        }
        resp = self.client.post(reverse('partnerships:list'), post_data)
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('partnerships:proposal_success'))

        prop = PartnershipProposal.objects.filter(organization_name='Western Kenya Hydroponics Foundation').first()
        self.assertIsNotNone(prop)

        # Success confirmation page
        success_resp = self.client.get(reverse('partnerships:proposal_success'))
        self.assertEqual(success_resp.status_code, 200)
        self.assertContains(success_resp, prop.reference_no)


class DashboardPartnershipsTest(TestCase):
    def setUp(self):
        self.client = Client()
        # Admin user
        self.admin = User.objects.create_user(
            username='admin_director',
            email='director@test.org',
            password='Password123!',
            is_staff=True,
        )
        profile, _ = Profile.objects.get_or_create(user=self.admin)
        profile.role = Profile.ROLE_ADMIN
        profile.status = Profile.STATUS_APPROVED
        profile.save()

        # Regular user
        self.regular = User.objects.create_user(
            username='user_alice',
            email='alice@test.org',
            password='Password123!',
        )
        reg_prof, _ = Profile.objects.get_or_create(user=self.regular)
        reg_prof.role = Profile.ROLE_USER
        reg_prof.status = Profile.STATUS_APPROVED
        reg_prof.save()

        self.partner = PartnerOrganization.objects.create(
            name="Equity Group Foundation",
            tier=PartnerOrganization.TIER_ANCHOR,
            description="Education scholarships.",
            is_active=True,
        )
        self.proposal = PartnershipProposal.objects.create(
            organization_name="Solaris Energy Labs",
            contact_person="Marcus Vance",
            email="marcus@solaris.org",
            org_type=PartnershipProposal.ORG_CORP,
            support_type=PartnershipProposal.SUPPORT_EQUIPMENT,
            proposal_details="10 Solar inverters.",
        )

    def test_dashboard_access_control(self):
        # Anonymous -> 302
        resp = self.client.get(reverse('dashboard:partnerships'))
        self.assertEqual(resp.status_code, 302)

        # Regular -> 403
        self.client.force_login(self.regular)
        resp = self.client.get(reverse('dashboard:partnerships'))
        self.assertEqual(resp.status_code, 403)

        # Admin -> 200
        self.client.force_login(self.admin)
        resp = self.client.get(reverse('dashboard:partnerships'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Solaris Energy Labs")
        self.assertContains(resp, "Equity Group Foundation")

    def test_proposal_status_update(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:proposal_status_update', kwargs={'proposal_id': self.proposal.id})
        resp = self.client.post(url, {
            'status': 'partner_onboarded',
            'admin_notes': 'MoU signed successfully',
        })
        self.assertEqual(resp.status_code, 302)
        self.proposal.refresh_from_db()
        self.assertEqual(self.proposal.status, 'partner_onboarded')
        self.assertEqual(self.proposal.reviewed_by, self.admin)

    def test_partner_toggle_and_delete(self):
        self.client.force_login(self.admin)
        # Toggle
        toggle_url = reverse('dashboard:partner_toggle', kwargs={'partner_id': self.partner.id})
        self.client.post(toggle_url)
        self.partner.refresh_from_db()
        self.assertFalse(self.partner.is_active)

        # Delete
        delete_url = reverse('dashboard:partner_delete', kwargs={'partner_id': self.partner.id})
        self.client.post(delete_url)
        self.assertFalse(PartnerOrganization.objects.filter(pk=self.partner.id).exists())

    def test_export_partnerships_csv(self):
        self.client.force_login(self.admin)
        url = reverse('dashboard:partnerships_export_csv')
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'text/csv')
        self.assertContains(resp, "Solaris Energy Labs")
        self.assertContains(resp, self.proposal.reference_no)
