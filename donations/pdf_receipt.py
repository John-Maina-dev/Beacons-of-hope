import logging
from io import BytesIO

import qrcode
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

from core.models import SiteSetting

logger = logging.getLogger(__name__)


def build_receipt_pdf_bytes(donation, verification_url: str = '') -> bytes:
    """
    Generate an official ReportLab PDF donation receipt using live database
    organization metadata, sequential receipt number, and verified payment reference.
    """
    from .models import PaymentIntegrationConfig

    config = PaymentIntegrationConfig.get_solo()
    site_settings = SiteSetting.get_solo()

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4

    org_name = config.organization_legal_name or site_settings.site_name or 'Beacons of Hope Network'
    reg_no = (config.organization_registration_number or '').strip()
    address = (config.organization_physical_address or site_settings.contact_address or '').strip()
    email = (config.receipt_contact_email or site_settings.contact_email or '').strip()
    phone = (site_settings.contact_phone or '').strip()
    signatory = config.receipt_signatory_name or 'Finance Directorate'
    signatory_title = config.receipt_signatory_title or 'Authorised Officer'

    is_paid = donation.status == donation.STATUS_COMPLETED
    is_refunded = donation.status == getattr(donation, 'STATUS_REFUNDED', 'refunded')
    receipt_code = donation.receipt_number or donation.transaction_reference

    pdf.setTitle(f"Donation Receipt {receipt_code} - {org_name}")

    # Top header banner
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.rect(0, height - 38 * mm, width, 38 * mm, stroke=0, fill=1)

    pdf.setFillColor(colors.HexColor('#f59e0b'))
    pdf.rect(0, height - 40 * mm, width, 2 * mm, stroke=0, fill=1)

    text_x = 20 * mm
    try:
        import os
        from reportlab.lib.utils import ImageReader
        logo_field = site_settings.logo_dark if (site_settings and site_settings.logo_dark) else (site_settings.logo_light if site_settings else None)
        if logo_field and getattr(logo_field, 'path', None) and os.path.exists(logo_field.path):
            if not logo_field.path.lower().endswith('.svg'):
                pdf.drawImage(
                    ImageReader(logo_field.path),
                    20 * mm,
                    height - 32 * mm,
                    width=22 * mm,
                    height=22 * mm,
                    preserveAspectRatio=True,
                    mask='auto',
                )
                text_x = 46 * mm
    except Exception:
        text_x = 20 * mm

    pdf.setFillColor(colors.white)
    pdf.setFont('Helvetica-Bold', 18)
    pdf.drawString(text_x, height - 17 * mm, org_name)

    pdf.setFont('Helvetica', 9)
    meta_parts = [p for p in [address, email, phone] if p]
    if meta_parts:
        pdf.drawString(text_x, height - 24 * mm, ' | '.join(meta_parts[:3]))
    if reg_no:
        pdf.drawString(text_x, height - 30 * mm, f"Registration No: {reg_no}")

    # Status badge right side of header
    if is_paid:
        badge_color = colors.HexColor('#10b981')
        badge_text = 'OFFICIAL RECEIPT'
    elif is_refunded:
        badge_color = colors.HexColor('#7c3aed')
        badge_text = 'STATUS: REFUNDED'
    else:
        badge_color = colors.HexColor('#f59e0b')
        badge_text = f'STATUS: {donation.get_status_display().upper()}'
    pdf.setFillColor(badge_color)
    pdf.roundRect(width - 68 * mm, height - 23 * mm, 48 * mm, 9 * mm, 3, stroke=0, fill=1)
    pdf.setFillColor(colors.white)
    pdf.setFont('Helvetica-Bold', 8)
    pdf.drawCentredString(width - 44 * mm, height - 19.5 * mm, badge_text)

    # Document Title & Reference Block
    y = height - 56 * mm
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.setFont('Helvetica-Bold', 15)
    doc_title = (
        'Charitable Contribution Receipt'
        if is_paid
        else ('Refunded Contribution Statement' if is_refunded else 'Pending Contribution Statement')
    )
    pdf.drawString(20 * mm, y, doc_title)

    y -= 8 * mm
    pdf.setFont('Helvetica', 9)
    pdf.setFillColor(colors.HexColor('#475569'))
    if donation.receipt_number:
        pdf.drawString(20 * mm, y, f"Sequential Receipt No: {donation.receipt_number}")
        y -= 5 * mm
    pdf.drawString(20 * mm, y, f"Transaction Reference: {donation.transaction_reference}")
    if donation.mpesa_receipt_number:
        y -= 5 * mm
        pdf.drawString(20 * mm, y, f"M-Pesa Receipt No: {donation.mpesa_receipt_number}")
    if getattr(donation, 'paypal_capture_id', ''):
        y -= 5 * mm
        pdf.drawString(20 * mm, y, f"PayPal Capture ID: {donation.paypal_capture_id}")
    elif getattr(donation, 'paypal_order_id', ''):
        y -= 5 * mm
        pdf.drawString(20 * mm, y, f"PayPal Order ID: {donation.paypal_order_id}")

    timestamp_dt = donation.confirmed_at or donation.created_at
    timestamp_str = timestamp_dt.strftime('%Y-%m-%d %H:%M UTC') if timestamp_dt else ''
    pdf.drawRightString(width - 20 * mm, height - 56 * mm, f"Date: {timestamp_str}")

    # Donor Card
    y -= 10 * mm
    pdf.setFillColor(colors.HexColor('#f8fafc'))
    pdf.setStrokeColor(colors.HexColor('#e2e8f0'))
    pdf.roundRect(20 * mm, y - 24 * mm, width - 40 * mm, 26 * mm, 4, stroke=1, fill=1)

    pdf.setFillColor(colors.HexColor('#64748b'))
    pdf.setFont('Helvetica-Bold', 8)
    pdf.drawString(25 * mm, y - 6 * mm, 'RECEIVED FROM')
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.setFont('Helvetica-Bold', 12)
    pdf.drawString(25 * mm, y - 13 * mm, donation.donor_name)
    pdf.setFont('Helvetica', 9)
    pdf.setFillColor(colors.HexColor('#475569'))
    donor_sub = f"{donation.donor_email}  •  {donation.donor_country}"
    if donation.mpesa_phone:
        donor_sub += f"  •  {donation.mpesa_phone}"
    pdf.drawString(25 * mm, y - 20 * mm, donor_sub)

    # Transaction Breakdown Table
    y -= 36 * mm
    rows = [
        ('Contribution Purpose', donation.dedicated_program.title if donation.dedicated_program else 'General Fund (Where Need Is Greatest)'),
        ('Payment Method', donation.get_payment_method_display()),
        ('Frequency', donation.get_frequency_display()),
        ('Payment Status', donation.get_status_display()),
    ]
    if donation.mpesa_receipt_number:
        rows.append(('Safaricom M-Pesa Receipt', donation.mpesa_receipt_number))
    if getattr(donation, 'paypal_capture_id', ''):
        rows.append(('PayPal Capture ID', donation.paypal_capture_id))
    elif getattr(donation, 'paypal_order_id', ''):
        rows.append(('PayPal Order ID', donation.paypal_order_id))

    pdf.setFont('Helvetica-Bold', 9)
    for idx, (label, val) in enumerate(rows):
        row_y = y - (idx * 9 * mm)
        pdf.setFillColor(colors.HexColor('#f1f5f9') if idx % 2 == 0 else colors.white)
        pdf.rect(20 * mm, row_y - 3 * mm, width - 40 * mm, 8.5 * mm, stroke=0, fill=1)
        pdf.setFillColor(colors.HexColor('#475569'))
        pdf.setFont('Helvetica', 9)
        pdf.drawString(25 * mm, row_y, label)
        pdf.setFillColor(colors.HexColor('#0f172a'))
        pdf.setFont('Helvetica-Bold', 9)
        pdf.drawRightString(width - 25 * mm, row_y, str(val)[:65])

    # Total Amount Highlight Box
    total_y = y - (len(rows) * 9 * mm) - 8 * mm
    pdf.setFillColor(colors.HexColor('#ecfdf5') if is_paid else colors.HexColor('#fffbeb'))
    pdf.setStrokeColor(colors.HexColor('#a7f3d0') if is_paid else colors.HexColor('#fde68a'))
    pdf.roundRect(20 * mm, total_y - 10 * mm, width - 40 * mm, 16 * mm, 4, stroke=1, fill=1)
    pdf.setFillColor(colors.HexColor('#065f46') if is_paid else colors.HexColor('#92400e'))
    pdf.setFont('Helvetica-Bold', 11)
    pdf.drawString(25 * mm, total_y - 3.5 * mm, 'Total Verified Amount' if is_paid else 'Pledged Amount (Unconfirmed)')
    pdf.setFont('Helvetica-Bold', 14)
    pdf.drawRightString(width - 25 * mm, total_y - 4 * mm, f"{donation.currency} {donation.amount:,.2f}")

    # Optional Dedication
    cursor_y = total_y - 22 * mm
    if donation.donor_message:
        pdf.setFillColor(colors.HexColor('#64748b'))
        pdf.setFont('Helvetica-Bold', 8)
        pdf.drawString(20 * mm, cursor_y, 'DONOR MESSAGE / DEDICATION')
        pdf.setFillColor(colors.HexColor('#334155'))
        pdf.setFont('Helvetica-Oblique', 9)
        pdf.drawString(20 * mm, cursor_y - 6 * mm, f'"{donation.donor_message[:120]}"')
        cursor_y -= 16 * mm

    # QR Verification Code
    if verification_url:
        try:
            qr_img = qrcode.make(verification_url)
            qr_buf = BytesIO()
            qr_img.save(qr_buf, format='PNG')
            qr_buf.seek(0)
            pdf.drawImage(ImageReader(qr_buf), width - 52 * mm, 24 * mm, width=30 * mm, height=30 * mm)
            pdf.setFont('Helvetica', 7)
            pdf.setFillColor(colors.HexColor('#64748b'))
            pdf.drawCentredString(width - 37 * mm, 20 * mm, 'Scan to verify receipt')
        except Exception as exc:
            logger.warning("QR generation skipped on PDF receipt: %s", exc)

    # Signature & Footer Notice
    pdf.setStrokeColor(colors.HexColor('#cbd5e1'))
    pdf.line(20 * mm, 36 * mm, 85 * mm, 36 * mm)
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.setFont('Helvetica-Bold', 9)
    pdf.drawString(20 * mm, 31 * mm, signatory)
    pdf.setFont('Helvetica', 8)
    pdf.setFillColor(colors.HexColor('#64748b'))
    pdf.drawString(20 * mm, 26.5 * mm, signatory_title)

    pdf.setFont('Helvetica', 7.5)
    note = (
        f"Issued electronically by {org_name}. "
        + ("This receipt confirms cleared settlement in our audited ledger." if is_paid else "NOTE: Payment has NOT yet cleared; this statement is not proof of payment.")
    )
    pdf.drawString(20 * mm, 14 * mm, note[:110])

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


def build_annual_statement_pdf_bytes(user, donations_list, year: int) -> bytes:
    """
    Generate an official ReportLab PDF Annual Donation Statement for an authenticated donor.
    Includes organization branding, donor details, itemized table of verified paid gifts
    for the requested year, and currency totals.
    """
    from decimal import Decimal
    from .models import PaymentIntegrationConfig

    config = PaymentIntegrationConfig.get_solo()
    site_settings = SiteSetting.get_solo()

    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4)
    width, height = A4

    org_name = config.organization_legal_name or (site_settings.site_name if site_settings else '') or 'Beacons of Hope Network'
    reg_no = (config.organization_registration_number or '').strip()
    address = (config.organization_physical_address or (site_settings.contact_address if site_settings else '') or '').strip()
    email = (config.receipt_contact_email or (site_settings.contact_email if site_settings else '') or '').strip()
    signatory = config.receipt_signatory_name or 'Finance Directorate'
    signatory_title = config.receipt_signatory_title or 'Authorised Signatory'

    donor_display_name = user.get_full_name() or user.username
    pdf.setTitle(f"Annual Donation Statement {year} - {donor_display_name} - {org_name}")

    # Header Banner
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.rect(0, height - 38 * mm, width, 38 * mm, stroke=0, fill=1)
    pdf.setFillColor(colors.HexColor('#10b981'))
    pdf.rect(0, height - 40 * mm, width, 2 * mm, stroke=0, fill=1)

    text_x = 20 * mm
    try:
        import os
        logo_field = site_settings.logo_dark if (site_settings and site_settings.logo_dark) else (site_settings.logo_light if site_settings else None)
        if logo_field and getattr(logo_field, 'path', None) and os.path.exists(logo_field.path) and not logo_field.path.lower().endswith('.svg'):
            pdf.drawImage(
                ImageReader(logo_field.path),
                20 * mm,
                height - 32 * mm,
                width=22 * mm,
                height=22 * mm,
                preserveAspectRatio=True,
                mask='auto',
            )
            text_x = 46 * mm
    except Exception:
        text_x = 20 * mm

    pdf.setFillColor(colors.white)
    pdf.setFont('Helvetica-Bold', 17)
    pdf.drawString(text_x, height - 17 * mm, org_name)
    pdf.setFont('Helvetica', 9)
    meta_parts = [p for p in [address, email] if p]
    if meta_parts:
        pdf.drawString(text_x, height - 24 * mm, ' | '.join(meta_parts))
    if reg_no:
        pdf.drawString(text_x, height - 30 * mm, f"Registration No: {reg_no}")

    # Title
    y = height - 54 * mm
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.setFont('Helvetica-Bold', 15)
    pdf.drawString(20 * mm, y, f"Annual Charitable Giving Statement — {year}")
    pdf.setFont('Helvetica', 9)
    pdf.setFillColor(colors.HexColor('#475569'))
    pdf.drawString(20 * mm, y - 6 * mm, f"Donor: {donor_display_name} ({user.email or user.username})")
    pdf.drawRightString(width - 20 * mm, y - 6 * mm, f"Verified Gifts: {len(donations_list)}")

    # Table Header
    y -= 18 * mm
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.rect(20 * mm, y - 2 * mm, width - 40 * mm, 8 * mm, stroke=0, fill=1)
    pdf.setFillColor(colors.white)
    pdf.setFont('Helvetica-Bold', 8)
    pdf.drawString(23 * mm, y + 0.5 * mm, 'DATE')
    pdf.drawString(48 * mm, y + 0.5 * mm, 'RECEIPT NO')
    pdf.drawString(82 * mm, y + 0.5 * mm, 'CAMPAIGN / PROGRAM')
    pdf.drawString(135 * mm, y + 0.5 * mm, 'METHOD / REF')
    pdf.drawRightString(width - 23 * mm, y + 0.5 * mm, 'AMOUNT')

    y -= 8 * mm
    totals_by_currency: dict[str, Decimal] = {}

    if not donations_list:
        pdf.setFillColor(colors.HexColor('#64748b'))
        pdf.setFont('Helvetica-Oblique', 9)
        pdf.drawString(23 * mm, y - 4 * mm, f"No confirmed paid donations recorded for {year}.")
        y -= 14 * mm
    else:
        for idx, d in enumerate(donations_list):
            if y < 55 * mm:
                pdf.showPage()
                y = height - 25 * mm
            pdf.setFillColor(colors.HexColor('#f8fafc') if idx % 2 == 0 else colors.white)
            pdf.rect(20 * mm, y - 2.5 * mm, width - 40 * mm, 7.5 * mm, stroke=0, fill=1)

            dt = (d.confirmed_at or d.created_at).strftime('%Y-%m-%d') if (d.confirmed_at or d.created_at) else ''
            rcpt = (d.receipt_number or d.transaction_reference)[:18]
            prog_title = (d.dedicated_program.title if d.dedicated_program else 'General Fund')[:26]
            method_ref = d.get_payment_method_display()[:12]
            if d.mpesa_receipt_number:
                method_ref = f"M-Pesa ({d.mpesa_receipt_number[:12]})"
            elif getattr(d, 'paypal_capture_id', ''):
                method_ref = f"PayPal ({d.paypal_capture_id[:12]})"
            amt_str = f"{d.currency} {d.amount:,.2f}"

            totals_by_currency[d.currency] = totals_by_currency.get(d.currency, Decimal('0.00')) + d.amount

            pdf.setFillColor(colors.HexColor('#0f172a'))
            pdf.setFont('Helvetica', 8)
            pdf.drawString(23 * mm, y, dt)
            pdf.drawString(48 * mm, y, rcpt)
            pdf.drawString(82 * mm, y, prog_title)
            pdf.drawString(135 * mm, y, method_ref)
            pdf.setFont('Helvetica-Bold', 8)
            pdf.drawRightString(width - 23 * mm, y, amt_str)
            y -= 7.5 * mm

    # Summary Totals
    y -= 6 * mm
    pdf.setFillColor(colors.HexColor('#ecfdf5'))
    pdf.setStrokeColor(colors.HexColor('#a7f3d0'))
    pdf.roundRect(20 * mm, y - 12 * mm, width - 40 * mm, 16 * mm, 3, stroke=1, fill=1)
    pdf.setFillColor(colors.HexColor('#065f46'))
    pdf.setFont('Helvetica-Bold', 10)
    pdf.drawString(25 * mm, y - 5.5 * mm, f"Total Verified Contributions ({year})")
    totals_str = '   |   '.join(f"{curr} {val:,.2f}" for curr, val in totals_by_currency.items()) or 'KES 0.00'
    pdf.drawRightString(width - 25 * mm, y - 5.5 * mm, totals_str)

    # Signature & Footer
    pdf.setStrokeColor(colors.HexColor('#cbd5e1'))
    pdf.line(20 * mm, 34 * mm, 85 * mm, 34 * mm)
    pdf.setFillColor(colors.HexColor('#0f172a'))
    pdf.setFont('Helvetica-Bold', 9)
    pdf.drawString(20 * mm, 29 * mm, signatory)
    pdf.setFont('Helvetica', 8)
    pdf.setFillColor(colors.HexColor('#64748b'))
    pdf.drawString(20 * mm, 24.5 * mm, signatory_title)
    pdf.setFont('Helvetica', 7.5)
    pdf.drawString(20 * mm, 14 * mm, f"Official annual giving statement issued electronically by {org_name}.")

    pdf.showPage()
    pdf.save()
    return buffer.getvalue()


