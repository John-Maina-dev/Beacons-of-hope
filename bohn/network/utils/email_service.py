import logging
from django.core.mail import EmailMultiAlternatives, get_connection
from django.core.mail.backends.smtp import EmailBackend
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)


def build_branded_html(subject, body_html, cta_text=None, cta_url=None, site_name='Beacons of Hope Network'):
    cta_block = ''
    if cta_text and cta_url:
        cta_block = f"""
        <div style="text-align: center; margin: 32px 0;">
            <a href="{cta_url}" style="background-color: #065f46; color: #ffffff; padding: 14px 32px; font-size: 15px; font-weight: 700; text-decoration: none; border-radius: 9999px; display: inline-block; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.1);">
                {cta_text} &rarr;
            </a>
        </div>
        """

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{subject}</title>
</head>
<body style="margin: 0; padding: 0; background-color: #f8fafc; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; color: #334155;">
<table border="0" cellpadding="0" cellspacing="0" width="100%" style="background-color: #f8fafc; padding: 40px 10px;">
    <tr>
        <td align="center">
            <table border="0" cellpadding="0" cellspacing="0" width="600" style="background-color: #ffffff; border-radius: 20px; overflow: hidden; box-shadow: 0 10px 25px -5px rgba(0,0,0,0.05); border: 1px solid #e2e8f0;">
                <!-- Header -->
                <tr>
                    <td style="background: linear-gradient(135deg, #064e3b 0%, #065f46 100%); padding: 36px 32px; text-align: left;">
                        <table border="0" cellpadding="0" cellspacing="0" width="100%">
                            <tr>
                                <td>
                                    <span style="display: inline-block; background-color: #f59e0b; color: #0f172a; font-size: 11px; font-weight: 800; letter-spacing: 1px; text-transform: uppercase; padding: 4px 10px; border-radius: 9999px; margin-bottom: 8px;">Official Communication</span>
                                    <h1 style="margin: 0; color: #ffffff; font-size: 22px; font-weight: 800; letter-spacing: -0.5px;">{site_name}</h1>
                                    <p style="margin: 4px 0 0; color: #a7f3d0; font-size: 13px;">Kisii County, Kenya &bull; Youth Skills & Climate-Smart Agriculture</p>
                                </td>
                            </tr>
                        </table>
                    </td>
                </tr>

                <!-- Content -->
                <tr>
                    <td style="padding: 36px 32px;">
                        <h2 style="margin: 0 0 20px; color: #0f172a; font-size: 20px; font-weight: 700;">{subject}</h2>
                        <div style="font-size: 15px; line-height: 1.7; color: #475569;">
                            {body_html}
                        </div>
                        {cta_block}
                    </td>
                </tr>

                <!-- Footer -->
                <tr>
                    <td style="background-color: #0f172a; padding: 28px 32px; text-align: center; border-top: 1px solid #1e293b;">
                        <p style="margin: 0 0 8px; color: #f8fafc; font-size: 13px; font-weight: 700;">{site_name}</p>
                        <p style="margin: 0 0 12px; color: #94a3b8; font-size: 12px; line-height: 1.5;">
                            Registered Community-Based Organisation &bull; Kisii County, Kenya<br>
                            Registration No: CBO/KSI/2021/0147 &bull; info@beaconsofhopenetwork.org
                        </p>
                        <p style="margin: 0; color: #64748b; font-size: 11px;">
                            You are receiving this communication regarding your registration, donation, or partnership with BoHN.
                        </p>
                    </td>
                </tr>
            </table>
        </td>
    </tr>
</table>
</body>
</html>
"""


def get_dynamic_email_backend(site_settings=None):
    from network.models import SiteSettings

    if site_settings is None:
        site_settings = SiteSettings.get_solo()

    if site_settings.smtp_host and site_settings.smtp_username and site_settings.smtp_password:
        return EmailBackend(
            host=site_settings.smtp_host.strip(),
            port=site_settings.smtp_port or 587,
            username=site_settings.smtp_username.strip(),
            password=site_settings.smtp_password.strip(),
            use_tls=site_settings.smtp_use_tls,
            use_ssl=site_settings.smtp_use_ssl,
            timeout=10,
        )
    return get_connection()


def send_bohn_email(recipient_list, subject, html_message, triggered_by=None, cta_text=None, cta_url=None):
    from network.models import EmailLog, SiteSettings

    if isinstance(recipient_list, str):
        recipient_list = [recipient_list]

    site_settings = SiteSettings.get_solo()
    from_email = site_settings.default_from_email or f"{site_settings.site_name} <{site_settings.contact_email}>"
    full_html = build_branded_html(
        subject=subject,
        body_html=html_message,
        cta_text=cta_text,
        cta_url=cta_url,
        site_name=site_settings.site_name,
    )
    plain_text = strip_tags(html_message)

    backend = get_dynamic_email_backend(site_settings)
    success_count = 0
    fail_count = 0

    for email in recipient_list:
        email = email.strip()
        if not email:
            continue
        try:
            msg = EmailMultiAlternatives(
                subject=subject,
                body=plain_text,
                from_email=from_email,
                to=[email],
                connection=backend,
            )
            msg.attach_alternative(full_html, "text/html")
            msg.send(fail_silently=False)

            EmailLog.objects.create(
                recipient_email=email,
                subject=subject,
                body_html=full_html,
                sent_by=triggered_by,
                status=EmailLog.STATUS_SENT,
                error_message="",
            )
            success_count += 1
        except Exception as e:
            logger.exception("Failed to send email to %s", email)
            fail_count += 1
            EmailLog.objects.create(
                recipient_email=email,
                subject=subject,
                body_html=full_html,
                sent_by=triggered_by,
                status=EmailLog.STATUS_FAILED,
                error_message=str(e),
            )

    return success_count, fail_count

