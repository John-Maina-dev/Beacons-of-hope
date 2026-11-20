import logging
import requests

logger = logging.getLogger(__name__)


def send_africastalking_sms(phone_number: str, message: str) -> tuple[bool, str]:
    """
    Send transactional SMS via Africa's Talking REST API when explicitly enabled
    and configured in PaymentIntegrationConfig or environment variables.
    """
    from .models import PaymentIntegrationConfig
    from .mpesa import normalize_kenyan_phone

    config = PaymentIntegrationConfig.get_solo()
    if not config.at_sms_enabled:
        return False, 'Africa\'s Talking SMS is disabled in Integrations settings.'

    username = config.get_at_username()
    api_key = config.get_at_api_key()
    sender_id = config.get_at_sender_id()

    if not username or not api_key:
        return False, 'Africa\'s Talking credentials are incomplete.'

    try:
        normalized = normalize_kenyan_phone(phone_number)
    except ValueError as exc:
        return False, str(exc)

    recipient = f'+{normalized}'
    endpoint = (
        'https://api.sandbox.africastalking.com/version1/messaging'
        if config.at_environment == config.ENV_SANDBOX
        else 'https://api.africastalking.com/version1/messaging'
    )

    payload = {
        'username': username,
        'to': recipient,
        'message': message[:320],
    }
    if sender_id:
        payload['from'] = sender_id

    headers = {
        'apiKey': api_key,
        'Accept': 'application/json',
        'Content-Type': 'application/x-www-form-urlencoded',
    }

    try:
        response = requests.post(endpoint, data=payload, headers=headers, timeout=15)
        if response.status_code in (200, 201):
            data = response.json()
            recipients = data.get('SMSMessageData', {}).get('Recipients', [])
            if recipients and recipients[0].get('statusCode') in (100, 101, 102):
                return True, f"SMS accepted for {recipient}."
            return False, f"Gateway rejected SMS: {data.get('SMSMessageData', {}).get('Message', response.text[:160])}"
        return False, f"HTTP {response.status_code} from Africa's Talking."
    except requests.RequestException as exc:
        logger.warning("Africa's Talking SMS error: %s", exc)
        return False, f"Network error sending SMS: {exc}"

