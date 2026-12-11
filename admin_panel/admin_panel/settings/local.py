from .base import *

DEBUG = False
SECRET_KEY = "insecure"

# Only allow connections from local IPs
ALLOWED_CIDR_NETS = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]

CSRF_TRUSTED_ORIGINS = ["https://github.dev", "https://*.app.github.dev"]
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
