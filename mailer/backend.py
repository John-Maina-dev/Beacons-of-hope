from django.conf import settings
from django.core.mail.backends.smtp import EmailBackend


class DatabaseConfiguredEmailBackend(EmailBackend):
    """
    Dynamic Django Email Backend that reads SMTP connection parameters from
    the EmailConfiguration model in real time before opening the socket.
    Falls back gracefully to settings.py if inactive or unconfigured.
    """

    def __init__(self, host=None, port=None, username=None, password=None,
                 use_tls=None, fail_silently=False, use_ssl=None, timeout=None,
                 ssl_keyfile=None, ssl_certfile=None, **kwargs):
        super().__init__(
            host=host, port=port, username=username, password=password,
            use_tls=use_tls, fail_silently=fail_silently, use_ssl=use_ssl,
            timeout=timeout, ssl_keyfile=ssl_keyfile, ssl_certfile=ssl_certfile,
            **kwargs
        )
        self.refresh_from_database()

    def refresh_from_database(self):
        try:
            from .models import EmailConfiguration
            config = EmailConfiguration.get_solo()
            if config.is_active and config.host:
                self.host = config.host
                self.port = config.port
                self.username = config.username
                self.password = config.decrypted_password
                self.use_tls = config.use_tls
                self.use_ssl = config.use_ssl
                self.timeout = config.timeout
        except Exception:
            pass

    def open(self):
        self.refresh_from_database()
        return super().open()
