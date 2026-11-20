"""
External payment gateway delegation module (PayPal Orders v2 & Subscriptions).
"""
import logging

logger = logging.getLogger(__name__)


class GatewayError(Exception):
    """Raised when an external payment gateway fails or rejects configuration."""


def _paypal_base_url(config) -> str:
    from .paypal import get_paypal_base_url
    return get_paypal_base_url(config)


def _get_paypal_access_token(config) -> str:
    from .paypal import PayPalError, get_paypal_access_token
    try:
        return get_paypal_access_token(config)
    except PayPalError as exc:
        raise GatewayError(str(exc)) from exc


def create_paypal_order(donation, request) -> str:
    """Create a PayPal Orders v2 checkout session and return the donor approval URL."""
    from .paypal import PayPalError, create_paypal_order_v2
    try:
        result = create_paypal_order_v2(donation, request)
    except PayPalError as exc:
        raise GatewayError(str(exc)) from exc
    if not result.get('approve_url'):
        raise GatewayError('PayPal did not return a valid approval URL.')
    return result['approve_url']


def verify_paypal_webhook_signature(config, headers: dict, payload: dict) -> bool:
    """Verify PayPal webhook transmission using PayPal /v1/notifications/verify-webhook-signature API."""
    from .paypal import verify_paypal_webhook_signature as _verify_pp
    return _verify_pp(config, headers, payload)


def process_paypal_webhook(payload: dict, headers: dict, source_ip: str = '', request=None) -> tuple[bool, str]:
    """Process PayPal webhook notifications ONLY after PayPal signature verification passes."""
    from .paypal import process_paypal_webhook as _process_pp
    return _process_pp(
        payload,
        headers,
        source_ip=source_ip,
        request=request,
        verify_fn=verify_paypal_webhook_signature,
    )
